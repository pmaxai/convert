import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).parent.parent
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="plainconvert-test-"))
os.environ.setdefault("API_KEYS", "alice:" + "a" * 32 + ",bob:" + "b" * 32)
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/15")


def tool(*cmd):
    return subprocess.run([str(c) for c in cmd], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def convert(tmp_path):
    """Run a conversion the way the worker does and return the produced files."""

    from plainconvert.registry import BY_ID, extension

    def run(converter, output, *files, fails=None, **options):
        files = [Path(f) for f in files]
        box = Path(tempfile.mkdtemp(dir=tmp_path))
        inputs = []
        for i, f in enumerate(files):
            stored = box / f"{i}.{extension(f.name)}"
            stored.write_bytes(f.read_bytes())
            inputs.append((str(stored), f.name))
        for d in ("out", "tmp"):
            (box / d).mkdir()
        opts = BY_ID[converter].validate([extension(f.name) for f in files], output, options)
        task = {"converter": converter, "output": output, "options": opts, "inputs": inputs,
                "out_dir": str(box / "out"), "tmp": str(box / "tmp")}  # fmt: skip
        p = subprocess.run([sys.executable, "-m", "plainconvert.runner"], input=json.dumps(task), text=True,
                           capture_output=True, cwd=BACKEND, timeout=300, env={**os.environ, "DEBUG": "1"})  # fmt: skip
        last = json.loads(p.stdout.strip().splitlines()[-1])
        if fails is not None:
            assert "error" in last, "should have failed"
            assert fails.lower() in last["error"].lower(), last["error"]
            return []
        assert "results" in last, f"{last}\n{p.stderr[-3000:]}"
        paths = []
        for stored, name in last["results"]:
            final = box / "out" / name
            (box / "out" / stored).rename(final)
            paths.append(final)
        return paths

    return run


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    """Real files in many formats, generated with other tools than the ones under test where possible."""
    import pikepdf
    import pillow_heif
    from PIL import Image, ImageDraw, ImageFont

    pillow_heif.register_heif_opener()
    d = tmp_path_factory.mktemp("samples")
    noise = Image.effect_noise((900, 600), 60).convert("RGB")
    photo = Image.blend(Image.linear_gradient("L").resize((900, 600)).convert("RGB"), noise, 0.3)
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    exif[0x0112] = 6  # rotated by 90 degrees
    photo.save(d / "photo.jpg", quality=95, exif=exif)
    for ext in ("png", "webp", "avif", "tiff", "bmp"):
        photo.save(d / f"photo.{ext}")
    photo.save(d / "photo.heic")
    photo.convert("CMYK").save(d / "cmyk.jpg")
    clear = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
    ImageDraw.Draw(clear).ellipse((100, 50, 300, 250), fill=(200, 30, 30, 255))
    clear.save(d / "clear.png")
    clear.save(d / "icon.ico", sizes=[(64, 64)])
    Image.new("I;16", (100, 80), 40000).save(d / "deep.png")
    frames = [Image.new("RGB", (120, 80), (i * 40, 90, 160)) for i in range(5)]
    frames[0].save(d / "anim.gif", save_all=True, append_images=frames[1:], duration=80, loop=0)
    (d / "drawing.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="100" height="50">'
        '<image xlink:href="file:///etc/passwd" width="9" height="9"/><rect width="100" height="50" fill="#0a7"/></svg>'
    )

    tool("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=4", "-f", "lavfi", "-i",
         "sine=440:d=4", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-metadata", "title=SecretTitle", d / "clip.mp4")  # fmt: skip
    tool("ffmpeg", "-v", "error", "-i", d / "clip.mp4", "-c", "copy", d / "clip.mkv")
    tool("ffmpeg", "-v", "error", "-i", d / "clip.mp4", "-an", "-c:v", "copy", d / "silent.mov")
    tool("ffmpeg", "-v", "error", "-i", d / "clip.mp4", "-vn", "-metadata", "title=SecretTitle", d / "tone.mp3")
    tool("ffmpeg", "-v", "error", "-i", d / "clip.mp4", "-vn", d / "tone.wav")
    tool("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1440x2560:r=5:d=1", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", d / "tall.mp4")  # fmt: skip

    clear.resize((40, 30)).save(d / "dot.png")
    (d / "text.md").write_text(
        "# Grüße\n\nHello **world**, line<br>break.\n\n![dot](dot.png)\n\n## Second\n\n| a | b |\n|---|---|\n| 1 | 2 |\n",
        "utf-8",
    )
    for ext in ("docx", "odt", "epub"):
        tool("pandoc", d / "text.md", "--resource-path", d, "-M", "title=Sample", "-o", d / f"text.{ext}")
    tool("pandoc", d / "text.docx", "-s", "-o", d / "text.rtf")
    (d / "page.html").write_text(
        "<meta charset=utf-8><h1 style='color:red'>Grüße</h1><p>Hello world<img src='file:///etc/passwd'></p>", "utf-8"
    )
    (d / "plain.txt").write_bytes("Grüße, *not* Markdown\nsecond line\n\n# neither".encode("cp1252"))
    lo = ("soffice", "--headless", f"-env:UserInstallation={(d / 'lo').as_uri()}")
    tool("pandoc", d / "text.md", "--resource-path", d, "-o", d / "slides.pptx")
    tool(*lo, "--convert-to", "ppt", "--outdir", d, d / "slides.pptx")
    tool(*lo, "--convert-to", "odp", "--outdir", d, d / "slides.pptx")
    tool(*lo, "--convert-to", "doc", "--outdir", d, d / "text.docx")

    font = ImageFont.truetype(tool("fc-match", "-f", "%{file}", "DejaVu Sans"), 60)
    scan = Image.new("L", (1240, 1754), 255)
    ImageDraw.Draw(scan).text((120, 200), "Quarterly report\nof the library", font=font, fill=0)
    scan.save(d / "scan.png", dpi=(150, 150))
    scan.save(d / "scan.pdf", resolution=150)
    pages = [Image.new("RGB", (595, 842), (250, 250, 250)) for _ in range(5)]
    for i, p in enumerate(pages):
        ImageDraw.Draw(p).text((200, 300), str(i + 1), font=font, fill=0)
    pages[0].save(d / "five.pdf", save_all=True, append_images=pages[1:])
    photo.resize((3000, 2000)).save(d / "heavy.pdf", resolution=300, quality=95)
    with pikepdf.open(d / "five.pdf") as pdf:
        pdf.save(d / "locked.pdf", encryption=pikepdf.Encryption(owner="x", user="y"))
    tool("pandoc", d / "text.md", "-t", "html", "-o", d / "t.html")
    import weasyprint

    weasyprint.HTML(
        string="<h1>Annual meeting</h1><p>The members met in Vienna to talk about the budget.</p>"
    ).write_pdf(d / "text.pdf")

    (d / "fake.jpg").write_bytes(b"this is not an image")
    (d / "fake.pdf").write_bytes(b"%PDF-1.7 nonsense")
    (d / "fake.docx").write_bytes(b"PK\x03\x04 nonsense")
    (d / "fake.mp4").write_bytes(os.urandom(5000))
    (d / "png-in-disguise.jpg").write_bytes((d / "clear.png").read_bytes())
    return d
