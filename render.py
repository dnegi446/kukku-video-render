#!/usr/bin/env python3
"""KUKKU TUNES video renderer.

Takes one job (JSON) and makes a vertical 1080x1920 kids-rhyme video:
  - each lyric line that is sung gets its scene image, switched exactly when
    that line starts (timing comes from Kie/Suno timestamped lyrics)
  - slow zoom on every image, soft cross-fade between scenes
  - the sung Hindi line as a caption in a kids font (Baloo 2)
  - song trimmed to max_seconds with a gentle fade-out (never a hard cut)

Job JSON keys:
  job_id         text, used for file names
  audio_url      the song (mp3)
  lines          the lyric lines in order (one per scene image)
  images         scene image URLs, same order and count as lines
  aligned_words  Kie get-timestamped-lyrics data.alignedWords
  max_seconds    longest allowed video (default 40)
  callback_url   optional, told when the video is ready (done by the workflow)

Story mode ("mode": "story") uses a spoken narration instead of a song:
  audio_url      one recording of all the lines (no aligned_words needed)
  lines          the story lines; a line ending in "?" gets an exact 1 s pause
  bgm            optional music file in the repo (default assets/bgm/soft_lullaby.mp3)
  See story.py.

No timing data -> the job fails on purpose. We never guess the timing.
"""
import difflib
import json
import os
import re
import subprocess
import sys
import urllib.request

W, H, FPS = 1080, 1920, 25
XFADE = 0.35          # cross-fade between scenes (seconds)
FADE_OUT = 2.0        # song fade-out at the end (seconds)
STORY_MAX = 80.0      # longest allowed story video (seconds)
STORY_BGM = "assets/bgm/soft_lullaby.mp3"
FONT_NAME = os.environ.get("KIDS_FONT", "Baloo 2")


def log(msg):
    print(msg, flush=True)


def fail(msg):
    print(f"::error::{msg}", flush=True)
    sys.exit(1)


def download(url, path):
    req = urllib.request.Request(url, headers={"User-Agent": "kukku-render/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
        f.write(r.read())


def probe_duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True, check=True).stdout.strip()
    return float(out)


# ---------------------------------------------------------------- timing ---

TAG_RE = re.compile(r"\[[^\]]*\]")


def clean(text):
    text = TAG_RE.sub(" ", text)
    text = re.sub(r"[^\w\s\u0900-\u097F]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def word_start(w):
    for k in ("startS", "start_s", "start"):
        if k in w and w[k] is not None:
            return float(w[k])
    return None


def word_end(w):
    for k in ("endS", "end_s", "end"):
        if k in w and w[k] is not None:
            return float(w[k])
    return None


def group_sung_lines(aligned):
    """Split Suno's word list into the lines actually sung.

    Suno marks a new line with a newline inside the word text
    (e.g. "[Verse]\\nWaggin'"). Returns [{text, start, end}].
    """
    # Kie/Suno tokens are often syllables ("हा", "थ ") with a space after a
    # finished word, and a newline either before the first word of a line
    # ("[Verse]\nWaggin'") or after the last one ("है\n"). Join tokens as-is
    # and close a line at every newline.
    groups = []
    cur = {"raw": "", "start": None, "end": None}

    def close():
        if clean(cur["raw"]) and cur["start"] is not None:
            groups.append({"text": clean(cur["raw"]), "start": cur["start"], "end": cur["end"]})
        cur.update(raw="", start=None, end=None)

    for w in aligned:
        raw = w.get("word", "")
        s, e = word_start(w), word_end(w)
        if s is None:
            continue
        pieces = raw.split("\n")
        for i, piece in enumerate(pieces):
            if i > 0:
                close()
            if clean(piece):
                if cur["start"] is None:
                    cur["start"] = s
                cur["raw"] += piece
                cur["end"] = e if e is not None else s
    close()
    return groups


def best_line(text, lines_clean):
    scores = [difflib.SequenceMatcher(None, text, l).ratio() for l in lines_clean]
    i = max(range(len(scores)), key=lambda k: scores[k])
    return i, scores[i]


def build_scenes(job, audio_len):
    lines = job["lines"]
    aligned = job.get("aligned_words") or []
    if not aligned:
        fail("No timestamped lyrics (aligned_words) in the job. Refusing to guess timing.")

    end = min(audio_len, float(job.get("max_seconds", 40)))
    sung = [g for g in group_sung_lines(aligned) if g["start"] < end - 0.8]
    if not sung:
        fail("Timestamped lyrics had no usable lines.")

    lines_clean = [clean(l) for l in lines]
    scenes = []
    for g in sung:
        idx, score = best_line(g["text"], lines_clean)
        log(f"  sung {g['start']:6.2f}s  line {idx + 1} (match {score:.2f})  {g['text']}")
        if score < 0.35:
            fail(f"Sung line does not match any lyric line: {g['text']!r}")
        scenes.append({"image": idx, "caption": lines[idx].strip(),
                       "start": g["start"], "sung_end": g["end"]})

    # the first image covers any intro before the first sung word
    scenes[0]["start"] = 0.0
    # merge neighbours that show the same image and the same line
    merged = []
    for s in scenes:
        if merged and merged[-1]["image"] == s["image"]:
            continue
        merged.append(s)
    for i, s in enumerate(merged):
        s["end"] = merged[i + 1]["start"] if i + 1 < len(merged) else end
        s["dur"] = round(s["end"] - s["start"], 3)
    merged = [s for s in merged if s["dur"] > 0.6]
    return merged, end


def add_recap(scenes):
    """A long last scene (the song's recap line) becomes a quick replay of every earlier image."""
    last = scenes[-1]
    if len(scenes) < 4 or last["dur"] < 7:
        return scenes
    prev = []
    for s in scenes[:-1]:
        if s["image"] not in prev:
            prev.append(s["image"])
    hold, outro = 2.0, 2.6
    step = (last["dur"] - hold - outro) / len(prev)
    if step < 0.9:
        return scenes
    cap_end = last["end"]
    t = last["start"] + hold
    last["end"], last["dur"], last["caption_end"] = round(t, 3), hold, cap_end
    for img in prev:
        scenes.append({"image": img, "caption": "", "start": round(t, 3),
                       "end": round(t + step, 3), "dur": round(step, 3), "recap": True})
        t += step
    scenes.append({"image": last["image"], "caption": "", "start": round(t, 3), "end": cap_end,
                   "dur": round(cap_end - t, 3), "recap": True, "nopop": True})
    return scenes


# -------------------------------------------------------------- captions ---

def ass_time(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def pop_times(scenes, intro):
    """When each scene's big number pops (first one waits for the intro title)."""
    return [max(s["start"], intro) + 0.05 for s in scenes]


def write_ass(scenes, path, screen_texts=None, title="", end=None):
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Kids,{FONT_NAME},124,&H00FFFFFF,&H00FFFFFF,&H006A1B9A,&H64000000,-1,0,0,0,100,100,0,0,1,10,5,8,60,60,230,1
Style: Story,{FONT_NAME},112,&H00FFFFFF,&H00FFFFFF,&H006A1B9A,&H64000000,-1,0,0,0,100,100,0,0,1,10,5,8,60,60,200,1
Style: Big,{FONT_NAME},300,&H0000E1FF,&H0000E1FF,&H00B4176A,&H80000000,-1,0,0,0,100,100,0,0,1,16,8,5,40,40,40,1
Style: Title,{FONT_NAME},150,&H00FFFFFF,&H00FFFFFF,&H00D0602A,&H80000000,-1,0,0,0,100,100,0,0,1,12,6,5,60,60,40,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for s in scenes:
        if not s["caption"]:
            continue
        # pop-in: grow a little, settle back; fade at both ends
        fx = r"{\fad(180,150)\fscx80\fscy80\t(0,220,\fscx108\fscy108)\t(220,380,\fscx100\fscy100)}"
        if s.get("captions"):   # story: short captions, each shown while it is spoken
            starts = [t for t, _ in s["captions"]] + [s["end"]]
            for (t, part), stop in zip(s["captions"], starts[1:]):
                part = part.replace("{", "(").replace("}", ")")
                rows.append(f"Dialogue: 0,{ass_time(t - 0.05)},{ass_time(stop - 0.08)},Story,,0,0,0,,{fx}{part}")
            continue
        text = s["caption"].replace("\n", " ").replace("{", "(").replace("}", ")")
        rows.append(f"Dialogue: 0,{ass_time(s['start'] + 0.05)},{ass_time(s.get('caption_end', s['end']) - 0.1)},Kids,,0,0,0,,{fx}{text}")
    intro = 1.3 if title else 0.0
    if title:
        t = title.replace("{", "(").replace("}", ")")
        rows.append(r"Dialogue: 1,0:00:00.00," + ass_time(intro) + r",Title,,0,0,0,,{\fad(0,200)\pos(540,1480)\fscx40\fscy40\t(0,350,\fscx110\fscy110)\t(350,500,\fscx100\fscy100)}" + t)
    dings = []
    if screen_texts:
        for s, t0 in zip(scenes, pop_times(scenes, intro)):
            if s.get("nopop"):
                continue
            idx = s["image"]
            if s.get("question"):
                # the child's turn: a big "?" during the pause, never the answer
                t0 = s["speech_end"]
                dings.append(t0)
                rows.append(f"Dialogue: 2,{ass_time(t0)},{ass_time(s['end'])},Big,,0,0,0,,"
                            r"{\fad(80,80)\pos(540,1500)\fscx20\fscy20\t(0,220,\fscx170\fscy170)\t(220,360,\fscx150\fscy150)}?")
                continue
            txt = str(screen_texts[idx]).strip() if idx < len(screen_texts) else ""
            if not txt:
                continue
            txt = txt.replace("{", "(").replace("}", ")")
            dings.append(t0)
            if s.get("recap"):
                # quick replay: pop low on the screen and stay put
                fx = (r"{\fad(80,80)\pos(540,1600)\fscx10\fscy10"
                      r"\t(0,200,\fscx110\fscy110)\t(200,320,\fscx100\fscy100)}")
            elif s.get("captions"):
                # story: settle just under the caption, clear of the characters
                fx = (r"{\fad(120,150)\move(540,1500,540,440,900,1300)\fscx10\fscy10"
                      r"\t(0,260,\fscx125\fscy125)\t(260,420,\fscx100\fscy100)\t(900,1300,\fscx45\fscy45)}")
            else:
                fx = (r"{\fad(120,150)\move(540,1600,860,560,900,1300)\fscx10\fscy10"
                      r"\t(0,260,\fscx125\fscy125)\t(260,420,\fscx100\fscy100)\t(900,1300,\fscx45\fscy45)}")
            rows.append(f"Dialogue: 2,{ass_time(t0)},{ass_time(s['end'] - 0.1)},Big,,0,0,0,,{fx}{txt}")
    if end and end > 6:
        o0 = end - 2.6
        rows.append(f"Dialogue: 3,{ass_time(o0)},{ass_time(end)},Title,,0,0,0,," + r"{\fad(200,300)\pos(540,1500)\fscx40\fscy40\t(0,300,\fscx115\fscy115)\t(300,450,\fscx100\fscy100)}शाबाश!\N{\fs80}सब्सक्राइब करो")
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + "\n".join(rows) + "\n")
    return dings


# ----------------------------------------------------------------- video ---

def render(job, workdir, out_path):
    os.makedirs(workdir, exist_ok=True)
    story_mode = job.get("mode") == "story"
    audio = os.path.join(workdir, "song.mp3")
    log("Downloading narration..." if story_mode else "Downloading song...")
    download(job["audio_url"], audio)
    audio_len = probe_duration(audio)
    log(f"Audio length {audio_len:.2f}s")

    images = []
    for i, url in enumerate(job["images"]):
        p = os.path.join(workdir, f"img{i}.jpg")
        download(url, p)
        images.append(p)
    if len(images) != len(job["lines"]):
        fail(f"{len(images)} images but {len(job['lines'])} lyric lines")

    if story_mode:
        import story
        log("Matching scenes to the spoken lines...")
        spoken = os.path.join(workdir, "narration.wav")
        try:
            scenes, end = story.prepare(audio, job["lines"], spoken, log)
        except story.StoryError as e:
            fail(str(e))
        audio = spoken
        bgm = job.get("bgm") or STORY_BGM
        if not os.path.exists(bgm):
            fail(f"Background music not found: {bgm}")
    else:
        log("Matching scenes to the sung lines...")
        scenes, end = build_scenes(job, audio_len)
        scenes = add_recap(scenes)
    for s in scenes:
        log(f"  scene {s['start']:6.2f}-{s['end']:6.2f}s  image {s['image'] + 1}  {s['caption']}")

    ass = os.path.join(workdir, "captions.ass")
    title = str(job.get("title") or "").split("|")[0].strip()
    screen_texts = job.get("screen_texts") or []
    if isinstance(screen_texts, str):
        screen_texts = [x.strip() for x in screen_texts.split(",")]
    dings = write_ass(scenes, ass, screen_texts, title, end)

    # one input per scene (same image may appear twice when a line repeats)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-stats"]
    for s in scenes:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", images[s["image"]]]
    cmd += ["-i", audio]
    if story_mode:
        cmd += ["-stream_loop", "-1", "-i", bgm]

    parts = []
    n = len(scenes)
    for k, s in enumerate(scenes):
        length = s["dur"] + (XFADE if k < n - 1 else 0)
        frames = max(2, int(round(length * FPS)))
        zin = k % 2 == 0  # alternate zoom in / zoom out
        z = "min(1.0+0.07*on/{f},1.07)".format(f=frames) if zin else "max(1.07-0.07*on/{f},1.0)".format(f=frames)
        parts.append(
            f"[{k}:v]scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W * 2}:{H * 2},"
            f"zoompan=z='{z}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={W}x{H}:fps={FPS},"
            f"trim=duration={length:.3f},setpts=PTS-STARTPTS,"
            f"eq=saturation=1.12:contrast=1.04,unsharp=5:5:0.7:5:5:0.0,format=yuv420p,setsar=1[c{k}]")

    last = "c0"
    t = 0.0
    for k in range(1, n):
        t += scenes[k - 1]["dur"]
        out = f"x{k}"
        parts.append(f"[{last}][c{k}]xfade=transition=fade:duration={XFADE}:offset={t:.3f}[{out}]")
        last = out
    ass_esc = ass.replace("\\", "/").replace(":", "\\:")
    parts.append(f"[{last}]ass='{ass_esc}':fontsdir=fonts:shaping=complex[v]")
    fade_start = max(0.0, end - FADE_OUT)
    music = "[a]" if not dings else "[m]"
    if story_mode:
        # clear voice in front; the soft music dips while someone is speaking
        parts.append(f"[{n}:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100,aformat=channel_layouts=stereo,asplit[voice][key]")
        parts.append(f"[{n + 1}:a]atrim=0:{end:.3f},asetpts=PTS-STARTPTS,aresample=44100,"
                     f"aformat=channel_layouts=stereo,loudnorm=I=-31:TP=-9,aresample=44100[bed]")
        parts.append("[bed][key]sidechaincompress=threshold=0.03:ratio=3:attack=80:release=500[soft]")
        parts.append(f"[voice][soft]amix=inputs=2:duration=first:normalize=0,"
                     f"afade=t=out:st={fade_start:.3f}:d={FADE_OUT}{music}")
    else:
        parts.append(f"[{n}:a]atrim=0:{end:.3f},afade=t=out:st={fade_start:.3f}:d={FADE_OUT},asetpts=PTS-STARTPTS{music}")
    if dings:
        labels = []
        for i, t0 in enumerate(dings):
            ms = int(t0 * 1000)
            parts.append(f"sine=frequency=1568:duration=0.22:sample_rate=44100,"
                         f"afade=t=out:st=0.03:d=0.19,volume={0.25 if story_mode else 0.45},adelay={ms}|{ms},aformat=channel_layouts=stereo[d{i}]")
            labels.append(f"[d{i}]")
        parts.append(f"[m]{''.join(labels)}amix=inputs={len(labels) + 1}:duration=first:normalize=0[a]")

    cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
            "-t", f"{end:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
            out_path]
    log("Rendering...")
    subprocess.run(cmd, check=True)
    return scenes, end


def contact_sheet(video, scenes, path):
    """One picture with a frame from the middle of every scene, for a quick check."""
    tmp = []
    for i, s in enumerate(scenes):
        t = (s["start"] + s["end"]) / 2
        p = f"{path}.{i}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", video,
                        "-frames:v", "1", "-vf", "scale=270:480", p], check=True)
        tmp.append(p)
    cols = 4
    rows = (len(tmp) + cols - 1) // cols
    inputs = []
    for p in tmp:
        inputs += ["-i", p]
    layout = "|".join(f"{(i % cols) * 270}_{(i // cols) * 480}" for i in range(len(tmp)))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex",
                    f"xstack=inputs={len(tmp)}:layout={layout}:fill=black", path]
                   if len(tmp) > 1 else ["cp", tmp[0], path], check=True)
    for p in tmp:
        os.remove(p)


def normalise_job(job):
    """Accept the shape Make sends: lyrics as one text, Kie's raw reply as text."""
    if not job.get("lines") and job.get("lyrics"):
        job["lines"] = [l.strip() for l in str(job["lyrics"]).splitlines() if l.strip()]
    if not job.get("aligned_words") and job.get("kie_timestamps"):
        raw = job["kie_timestamps"]
        data = json.loads(raw) if isinstance(raw, str) else raw
        inner = data.get("data", data)
        job["aligned_words"] = inner.get("alignedWords") or inner.get("aligned_words") or []
    if isinstance(job.get("images"), str):
        job["images"] = [u.strip() for u in job["images"].split(",") if u.strip()]
    if job.get("mode") == "story":
        job["max_seconds"] = STORY_MAX
    job["max_seconds"] = float(job.get("max_seconds") or 38)
    return job


def main():
    job_path = sys.argv[1] if len(sys.argv) > 1 else "job.json"
    with open(job_path, encoding="utf-8") as f:
        job = normalise_job(json.load(f))
    job_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(job.get("job_id", "test")))[:60]
    os.makedirs("out", exist_ok=True)
    video = f"out/{job_id}.mp4"
    scenes, end = render(job, "work", video)

    real = probe_duration(video)
    sheet = f"out/{job_id}_check.jpg"
    contact_sheet(video, scenes, sheet)

    cover = None
    if job.get("cover_text"):
        try:
            import cover as cover_maker
            cover = cover_maker.make_cover(job.get("cover_image") or job["images"][0],
                                           str(job["cover_text"]), f"out/{job_id}_cover.jpg")
        except Exception as e:  # a missing cover must not cost us the finished video
            log(f"cover not made: {e}")

    report = {
        "job_id": job_id,
        "video": video,
        "check_image": sheet,
        "cover": cover,
        "duration": round(real, 2),
        "scenes": [{"start": s["start"], "end": s["end"], "image": s["image"] + 1,
                    "caption": s["caption"]} for s in scenes],
        "checks": {
            "duration_ok": 30 <= real <= float(job.get("max_seconds", 40)) + 0.5,
            "all_images_used": sorted({s["image"] for s in scenes}) == list(range(len(job["images"]))),
            "scene_count": len(scenes),
        },
    }
    with open("out/report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    log(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
