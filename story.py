"""Story mode: one narration audio -> scene times, caption times, exact question pause.

The narration is one recording of all the script lines. We cut it at the silences,
listen to every piece with a small offline speech model (Whisper small through
sherpa-onnx, free) and match the pieces, in order, to the known script lines.
If a line cannot be matched the job fails on purpose. We never guess the timing.
"""
import difflib
import os
import re
import subprocess
import wave
from multiprocessing import Pool

import numpy as np

SR = 44100               # working sample rate for the narration
FRAME = 0.02             # loudness is measured in steps this long (seconds)
MIN_GAP = 0.20           # a silence this long can separate two pieces
MIN_LINE_MATCH = 0.45    # every line must match at least this well
MIN_MEAN_MATCH = 0.60    # and all lines together at least this well
PAUSE_BONUS = 15         # letters of match that one second of silence is worth between lines
QUESTION_PAUSE = 1.0     # silence between a question and its answer
EDGE = 0.05              # natural room kept on both sides of the inserted pause
LEAD_IN = 0.3            # picture before the first word
TAIL = 2.4               # picture and music after the last word (outro)
MIN_AUDIO, MAX_AUDIO = 20.0, 75.0
CAPTION_CHARS = 24       # short sentences are joined up to this length
MODEL_DIR = os.environ.get("WHISPER_DIR", "models/sherpa-onnx-whisper-small")


class StoryError(Exception):
    pass


def norm(text):
    """Only the Hindi letters, without the marks the speech model mixes up."""
    text = re.sub(r"[^\u0900-\u097F]", "", text)
    text = re.sub("[\u0901\u0902\u093c\u0964\u0965]", "", text)
    return re.sub(r"(.{1,8}?)\1{2,}", r"\1", text)      # "गगगगग", "आँदआँदआँद": the model stutters


def load_audio(path, rate):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(rate),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def save_wav(path, audio, rate=SR):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


# ---------------------------------------------------------------- silences ---

def find_silences(audio, rate):
    """[(start, end)] of the silences between words, plus where speech starts and ends."""
    step = int(FRAME * rate)
    n = len(audio) // step
    power = (audio[:n * step].reshape(n, step) ** 2).mean(axis=1)
    db = 20 * np.log10(np.sqrt(power) + 1e-9)
    quiet = db < np.percentile(db, 95) - 28
    loud = np.flatnonzero(~quiet)
    if not len(loud):
        raise StoryError("The narration is silent.")
    first, last = loud[0], loud[-1]
    gaps, i = [], first
    while i <= last:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while quiet[j]:
            j += 1
        if (j - i) * FRAME >= MIN_GAP:
            gaps.append((i * FRAME, j * FRAME))
        i = j
    return gaps, first * FRAME, (last + 1) * FRAME


# ---------------------------------------------------------------- listening ---

_model = None


def _load_model():
    global _model
    import sherpa_onnx
    p = lambda name: os.path.join(MODEL_DIR, name)
    _model = sherpa_onnx.OfflineRecognizer.from_whisper(
        encoder=p("small-encoder.int8.onnx"), decoder=p("small-decoder.int8.onnx"),
        tokens=p("small-tokens.txt"), language="hi", task="transcribe", num_threads=1)


def _listen(piece):
    stream = _model.create_stream()
    stream.set_option("max_tokens_per_second", "25")
    stream.set_option("max_context_tokens", "440")
    stream.accept_waveform(16000, piece)
    _model.decode_stream(stream)
    return stream.result.text


def listen(pieces):
    if not os.path.exists(os.path.join(MODEL_DIR, "small-tokens.txt")):
        raise StoryError(f"Speech model not found in {MODEL_DIR}")
    with Pool(min(4, os.cpu_count() or 1), _load_model) as pool:
        return pool.map(_listen, pieces, chunksize=1)


# ----------------------------------------------------------------- matching ---

def match_lines(heard, lines, pauses):
    """Give every line a run of neighbouring pieces, in order, so the total match is best.

    The storyteller pauses longer between lines than inside a line, so a long pause
    (pauses[i] = seconds of silence after piece i) counts a little too. That decides
    the cut when a piece was heard badly.
    Returns [(first_piece, after_last_piece, score)] per line.
    """
    heard = [norm(t) for t in heard]
    want = [norm(l) for l in lines]
    n, k = len(heard), len(want)
    if n < k:
        raise StoryError(f"Only {n} spoken pieces for {k} lines: pauses between lines are missing.")

    def score(i, j, l):
        return difflib.SequenceMatcher(None, "".join(heard[i:j]), want[l], autojunk=False).ratio()

    def pause(j):
        return PAUSE_BONUS * min(1.0, pauses[j - 1]) if j < n else 0.0

    best = {(0, 0): (0.0, None)}
    for l in range(k):
        for j in range(l + 1, n + 1):
            options = [(best[(l, i)][0] + score(i, j, l) * len(want[l]) + pause(j), i)
                       for i in range(l, j) if (l, i) in best]
            if options:
                best[(l + 1, j)] = max(options)
    runs, j = [], n
    for l in range(k, 0, -1):
        i = best[(l, j)][1]
        runs.append((i, j, score(i, j, l - 1)))
        j = i
    runs.reverse()

    scores = [r[2] for r in runs]
    for l, s in enumerate(scores):
        if s < MIN_LINE_MATCH:
            raise StoryError(f"Line {l + 1} was not heard clearly (match {s:.2f}): {lines[l]}")
    if sum(scores) / k < MIN_MEAN_MATCH:
        raise StoryError(f"The narration does not match the script (mean match {sum(scores) / k:.2f}).")
    return runs


# ----------------------------------------------------------------- captions ---

def caption_parts(line):
    """Split a line into short captions at sentence ends; join tiny sentences."""
    sentences = [s.strip() for s in re.findall(r"[^।!?]+[।!?]*", line) if s.strip()]
    parts = []
    for s in sentences:
        if parts and len(parts[-1]) + 1 + len(s) <= CAPTION_CHARS:
            parts[-1] += " " + s
        else:
            parts.append(s)
    return parts


def caption_times(parts, start, end, gaps):
    """When each caption starts: by letter count, moved to the nearest real silence."""
    sizes = [max(1, len(norm(p))) for p in parts]
    quiet = sum(b - a for a, b in gaps)
    talk = (end - start) - quiet
    times, spoken, used = [start], 0, -1
    for k in range(1, len(parts)):
        spoken += sizes[k - 1]
        need = talk * spoken / sum(sizes)       # seconds of speech before this caption
        # the silence that has the closest amount of speech before it
        options, before = [], 0.0
        for g, (a, b) in enumerate(gaps):
            before = (a - start) - sum(y - x for x, y in gaps[:g])
            if g > used:
                options.append((abs(before - need), g, b))
        if options and min(options)[0] < 0.7:
            _, used, t = min(options)
        else:
            t = start + need + sum(y - x for x, y in gaps if x < start + need)
        times.append(max(t, times[-1] + 0.3))
    return times


# --------------------------------------------------------------------- main ---

def prepare(narration, lines, out_wav, log=print):
    """Returns (scenes, total_seconds) and writes the narration with exact pauses to out_wav."""
    ear = load_audio(narration, 16000)
    length = len(ear) / 16000
    if not MIN_AUDIO <= length <= MAX_AUDIO:
        raise StoryError(f"The narration is {length:.1f}s long, expected {MIN_AUDIO:.0f}-{MAX_AUDIO:.0f}s.")
    gaps, first, last = find_silences(ear, 16000)
    edges = [0.0] + [(a + b) / 2 for a, b in gaps] + [length]
    heard = listen([ear[int(a * 16000):int(b * 16000)] for a, b in zip(edges, edges[1:])])
    runs = match_lines(heard, lines, [b - a for a, b in gaps])

    # pieces of the finished narration; every question gets its exact pause
    voice = load_audio(narration, SR)
    chunks, cursor = [np.zeros(int(LEAD_IN * SR), np.float32)], max(0.0, first - EDGE)
    shift = LEAD_IN - cursor
    scenes = []
    for l, (i, j, score) in enumerate(runs):
        start = first if i == 0 else gaps[i - 1][1]
        end = last if j == len(heard) else gaps[j - 1][0]
        parts = caption_parts(lines[l])
        times = caption_times(parts, start, end, gaps[i:j - 1])
        question = lines[l].rstrip().endswith("?") and l + 1 < len(lines)
        log(f"  line {l + 1} {start + shift:6.2f}-{end + shift:6.2f}s (match {score:.2f}) "
            f"{'QUESTION ' if question else ''}{' / '.join(heard[i:j])}")
        scenes.append({"image": l, "caption": lines[l].strip(), "match": round(score, 2),
                       "speech_start": start + shift, "speech_end": end + shift, "question": question,
                       "captions": [[t + shift, p] for t, p in zip(times, parts)]})
        if question:
            a, b = gaps[j - 1]
            chunks.append(voice[int(cursor * SR):int((a + EDGE) * SR)])
            chunks.append(np.zeros(int((QUESTION_PAUSE - 2 * EDGE) * SR), np.float32))
            cursor = b - EDGE
            shift += QUESTION_PAUSE - (b - a)
    chunks.append(voice[int(cursor * SR):int((last + EDGE) * SR)])
    chunks.append(np.zeros(int((TAIL - EDGE) * SR), np.float32))
    audio = np.concatenate(chunks)
    save_wav(out_wav, audio)
    total = len(audio) / SR

    # the picture changes in the middle of a silence, but after a question it
    # stays until the answer starts, so the next image never gives it away
    cuts = [0.0]
    for s, nxt in zip(scenes, scenes[1:]):
        cuts.append(nxt["speech_start"] - 0.05 if s["question"] else (s["speech_end"] + nxt["speech_start"]) / 2)
    cuts.append(total)
    for k, s in enumerate(scenes):
        s["start"], s["end"] = round(cuts[k], 3), round(cuts[k + 1], 3)
        s["dur"] = round(s["end"] - s["start"], 3)
    return scenes, round(total, 3)
