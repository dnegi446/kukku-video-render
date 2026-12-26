"""Makes the cover (thumbnail) for a video: one scene picture plus a few big Hindi words.

The words come from the job ("cover_text", with "\\n" or "|" for a new line). The picture is
"cover_image" when given, otherwise the first scene. YouTube asks for 9:16 for Shorts.
"""
import io
import re
import sys
import urllib.request

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

SIZE = (1080, 1920)
FONT = "fonts/Baloo2.ttf"
COLOURS = ["#FFFFFF", "#FFE100"]
OUTLINE = "#5A1490"


def load_picture(src):
    if re.match(r"https?://", src):
        req = urllib.request.Request(src, headers={"User-Agent": "video-render"})
        src = io.BytesIO(urllib.request.urlopen(req, timeout=60).read())
    return ImageOps.exif_transpose(Image.open(src)).convert("RGB")


def split_lines(text):
    """At most two lines. Without a marker, the words are split where the halves are most even.
    A marker at the end ("words|") keeps everything on one line."""
    parts = [p.strip() for p in re.split(r"\n|\|", text) if p.strip()]
    if len(parts) > 2:
        parts = [parts[0], " ".join(parts[1:])]
    if len(parts) == 1 and not re.search(r"\n|\|", text) and len(parts[0].split()) > 1:
        words = parts[0].split()
        cuts = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
        parts = list(min(cuts, key=lambda c: abs(len(c[0]) - len(c[1]))))
    return parts


def fitted_font(text, width, biggest):
    for size in range(biggest, 80, -6):
        font = ImageFont.truetype(FONT, size, layout_engine=ImageFont.Layout.RAQM)
        font.set_variation_by_axes([800])
        box = font.getbbox(text, language="hi", stroke_width=size // 10)
        if box[2] - box[0] <= width:
            return font, size
    raise ValueError(f"cover text is too long: {text}")


def make_cover(picture, text, out):
    w, h = SIZE
    img = load_picture(picture)
    img = ImageOps.fit(img, SIZE, Image.LANCZOS)

    lines = split_lines(text)
    if not lines:
        raise ValueError("cover text is empty")
    layer = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    # Words stay in the top third, so they never cover a face lower down
    y = 60
    biggest = 260 if len(lines) == 2 else 330
    for i, line in enumerate(lines):
        font, size = fitted_font(line, w - 90, biggest)
        stroke = size // 10
        box = font.getbbox(line, language="hi", stroke_width=stroke)
        x = (w - (box[2] - box[0])) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=font, language="hi", fill=COLOURS[i % 2],
                  stroke_width=stroke, stroke_fill=OUTLINE)
        y += box[3] - box[1] - 6

    shadow = Image.new("RGBA", SIZE, (0, 0, 0, 0))
    shadow.putalpha(layer.getchannel("A").filter(ImageFilter.GaussianBlur(14)).point(lambda a: a * 6 // 10))
    base = img.convert("RGBA")
    base.alpha_composite(shadow, (0, 12))
    base.alpha_composite(layer)
    base.convert("RGB").save(out, quality=92)
    return out


if __name__ == "__main__":
    make_cover(sys.argv[1], sys.argv[2], sys.argv[3])
