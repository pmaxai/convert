"""Converts real files and looks at what comes out."""

import json
import re
import zipfile

import pikepdf
import pytest
from conftest import tool
from PIL import Image

from plainconvert.registry import BY_ID


def probe(path):
    info = json.loads(tool("ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", path))
    streams = {s["codec_type"]: s for s in info["streams"]}
    return streams, float(info["format"].get("duration", 0)), json.dumps(info)


def pdf_text(path):
    return tool("pdftotext", path, "-")


# --- images


@pytest.mark.parametrize("output", BY_ID["image"].outputs)
@pytest.mark.parametrize("source", ["photo.heic", "clear.png", "cmyk.jpg"])
def test_image_formats(convert, samples, source, output):
    [out] = convert("image", output, samples / source)
    im = Image.open(out)
    im.load()
    assert im.format == {"jpg": "JPEG", "tiff": "TIFF"}.get(output, output.upper())
    assert out.stem == source.split(".")[0]


@pytest.mark.parametrize(
    "source",
    [
        "photo.webp",
        "photo.avif",
        "photo.tiff",
        "photo.bmp",
        "icon.ico",
        "anim.gif",
        "drawing.svg",
        "png-in-disguise.jpg",
    ],
)
def test_image_sources(convert, samples, source):
    [out] = convert("image", "png", samples / source)
    Image.open(out).load()


def test_image_orientation_and_metadata(convert, samples):
    [clean] = convert("image", "jpg", samples / "photo.jpg")
    assert Image.open(clean).size == (600, 900)
    assert b"SecretCam" not in clean.read_bytes()
    [kept] = convert("image", "jpg", samples / "photo.jpg", strip=False)
    assert b"SecretCam" in kept.read_bytes()
    assert Image.open(kept).getexif().get(0x0112, 1) == 1


@pytest.mark.parametrize(
    "options, size",
    [
        ({"resize": "percent", "percent": 50}, (450, 300)),
        ({"resize": "pixels", "width": 300}, (300, 200)),
        ({"resize": "pixels", "width": 300, "height": 300}, (300, 200)),
        ({"resize": "pixels", "width": 300, "height": 300, "fit": "crop"}, (300, 300)),
        ({"resize": "pixels", "width": 300, "height": 300, "fit": "stretch"}, (300, 300)),
        ({"rotate": "90", "resize": "pixels", "height": 450}, (300, 450)),
    ],
)
def test_image_dimensions(convert, samples, options, size):
    [out] = convert("image", "webp", samples / "photo.png", **options)
    assert Image.open(out).size == size


@pytest.mark.parametrize("output", ["jpg", "webp", "avif", "png"])
@pytest.mark.parametrize("kb", [100, 15])
def test_image_target_size(convert, samples, output, kb):
    [out] = convert("image", output, samples / "photo.png", compression="target", target_kb=kb)
    assert kb * 1000 * 0.3 < out.stat().st_size <= kb * 1000


def test_image_details(convert, samples):
    [out] = convert("image", "jpg", samples / "clear.png", background="#00ff00", quality=95)
    r, g, b = Image.open(out).getpixel((5, 5))
    assert g > 240 and r < 20 and b < 20
    [out] = convert("image", "webp", samples / "anim.gif")
    assert Image.open(out).n_frames == 5
    [out] = convert("image", "ico", samples / "photo.png", icon_size="64")
    assert max(Image.open(out).ico.sizes()) == (64, 64)
    [out] = convert("image", "jpg", samples / "deep.png")
    assert abs(Image.open(out).convert("L").getpixel((5, 5)) - 156) < 3
    [out] = convert("image", "png", samples / "drawing.svg", resize="pixels", width=800)
    assert Image.open(out).size == (800, 400)


def test_images_to_pdf(convert, samples):
    files = [samples / n for n in ("photo.jpg", "clear.png", "drawing.svg", "photo.heic")]
    [out] = convert("images-to-pdf", "pdf", *files)
    with pikepdf.open(out) as pdf:
        boxes = [[round(float(v)) for v in p.mediabox[2:]] for p in pdf.pages]
        assert boxes == [[595, 842], [842, 595], [842, 595], [842, 595]]
    [out] = convert("images-to-pdf", "pdf", samples / "photo.png", page_size="letter", orientation="portrait")
    with pikepdf.open(out) as pdf:
        assert [round(float(v)) for v in pdf.pages[0].mediabox[2:]] == [612, 792]


# --- audio and video


@pytest.mark.parametrize(
    "output, codec",
    [
        ("mp3", "mp3"),
        ("m4a", "aac"),
        ("aac", "aac"),
        ("ogg", "vorbis"),
        ("opus", "opus"),
        ("flac", "flac"),
        ("wav", "pcm_s16le"),
    ],
)
def test_audio_formats(convert, samples, output, codec):
    for source in ("tone.wav", "clip.mkv"):
        [out] = convert("audio", output, samples / source)
        streams, duration, _ = probe(out)
        assert list(streams) == ["audio"] and streams["audio"]["codec_name"] == codec
        assert abs(duration - 4) < 0.4


def test_audio_options(convert, samples):
    [out] = convert(
        "audio",
        "mp3",
        samples / "tone.wav",
        start="1",
        end="0:03",
        channels="2",
        sample_rate="44100",
        bitrate="128",
        normalize=True,
    )
    streams, duration, _ = probe(out)
    assert abs(duration - 2) < 0.15
    assert (streams["audio"]["channels"], streams["audio"]["sample_rate"]) == (2, "44100")
    assert abs(int(streams["audio"]["bit_rate"]) - 128000) < 2000
    assert "SecretTitle" in probe(convert("audio", "ogg", samples / "tone.mp3")[0])[2]
    assert "SecretTitle" not in probe(convert("audio", "ogg", samples / "tone.mp3", strip=True)[0])[2]
    for rate in ("16000", "44100"):
        for output in BY_ID["audio"].outputs:
            convert("audio", output, samples / "tone.mp3", sample_rate=rate, bitrate="320", channels="1")
    convert("audio", "mp3", samples / "silent.mov", fails="no sound")
    convert("audio", "mp3", samples / "tone.mp3", start="9", fails="after the end")
    convert("audio", "mp3", samples / "tone.mp3", start="3", end="2", fails="after the start")


@pytest.mark.parametrize(
    "output, codecs",
    [("mp4", ("h264", "aac")), ("mov", ("h264", "aac")), ("mkv", ("h264", "aac")), ("webm", ("vp9", "opus"))],
)
def test_video_formats(convert, samples, output, codecs):
    [out] = convert("video", output, samples / "clip.mp4", resolution="360", fps="15", quality="small")
    streams, duration, _ = probe(out)
    assert (streams["video"]["codec_name"], streams["audio"]["codec_name"]) == codecs
    assert streams["video"]["r_frame_rate"] == "15/1"
    assert abs(duration - 4) < 0.3


@pytest.mark.parametrize("output", ["mp4", "webm"])
def test_video_target_size(convert, samples, output):
    [out] = convert("video", output, samples / "clip.mp4", mode="target", target_mb=0.5)
    assert 150_000 < out.stat().st_size <= 500_000


def test_video_options(convert, samples):
    [out] = convert("video", "mp4", samples / "clip.mkv", mode="copy", mute=True)
    streams, duration, _ = probe(out)
    assert list(streams) == ["video"] and abs(duration - 4) < 0.2
    convert("video", "webm", samples / "clip.mp4", mode="copy", fails="cannot hold H264")
    # Portrait: the short side is limited to 1080.
    [out] = convert("video", "mp4", samples / "tall.mp4")
    v = probe(out)[0]["video"]
    assert (v["width"], v["height"]) == (1080, 1920)
    [out] = convert("video", "mp4", samples / "anim.gif")
    assert probe(out)[0]["video"]["codec_name"] == "h264"
    [out] = convert("video", "gif", samples / "clip.mp4", gif_width=200, gif_fps=10, start="1", end="2")
    im = Image.open(out)
    assert im.width == 200 and 9 <= im.n_frames <= 11
    convert("video", "mp4", samples / "fake.mp4", fails="could not be converted")


def test_playlists_cannot_open_other_files(convert, tmp_path, samples):
    for name, text in (
        ("list.mp4", f"ffconcat version 1.0\nfile '{samples / 'clip.mp4'}'\n"),
        ("list.ts", f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\n{samples / 'clip.mp4'}\n#EXT-X-ENDLIST\n"),
    ):
        (tmp_path / name).write_text(text)
        convert("video", "mkv", tmp_path / name, fails="could not be converted")


# --- documents

DOCS = {"docx": "text.docx", "doc": "text.doc", "odt": "text.odt", "rtf": "text.rtf", "html": "page.html",
        "md": "text.md", "txt": "plain.txt", "epub": "text.epub"}  # fmt: skip


def words(path):
    kind = path.suffix[1:]
    if kind == "pdf":
        return pdf_text(path)
    if kind in ("txt", "md", "html"):
        return path.read_text("utf-8")
    return tool("pandoc", path, "-t", "plain")


@pytest.mark.parametrize("output", BY_ID["document"].outputs)
@pytest.mark.parametrize("source", DOCS)
def test_document_formats(convert, samples, source, output):
    if source == output:
        return
    [out] = convert("document", output, samples / DOCS[source])
    text = words(out)
    assert "Grüße" in text
    assert "root:" not in text


@pytest.mark.parametrize("source", ["docx", "doc", "odt", "rtf", "epub"])
def test_document_pictures_survive(convert, samples, source):
    [out] = convert("document", "html", samples / DOCS[source])
    assert "data:image/png;base64," in out.read_text("utf-8")
    if source != "epub":
        [out] = convert("document", "epub", samples / DOCS[source])
        assert any(n.endswith(".png") for n in zipfile.ZipFile(out).namelist())


def test_document_options(convert, samples):
    [out] = convert("document", "pdf", samples / "text.md", page_size="a5", toc=True, margin=10, font_size=14)
    with pikepdf.open(out) as pdf:
        assert [round(float(v)) for v in pdf.pages[0].mediabox[2:]] == [420, 595]
        assert len(pdf.pages) == 2  # contents and text
    [out] = convert("document", "html", samples / "plain.txt")
    assert "*not* Markdown<br" in out.read_text("utf-8") and "# neither" in out.read_text("utf-8")


def test_documents_cannot_read_server_files(convert, tmp_path):
    secret = tmp_path / "secret.png"
    Image.new("RGB", (31, 17), "red").save(secret)
    (tmp_path / "secret.css").write_text("/*TOPSECRET*/")
    (tmp_path / "evil.md").write_text(
        f"---\ntitle: x\ncss: {tmp_path}/secret.css\ncover-image: {secret}\ninclude-before: '![y]({secret})'\n---\n"
        f"Text ![a]({secret}) ![b](file://{secret}) ![c](../../secret.png)\n\n<img src='{secret}'>\n"
    )
    (tmp_path / "evil.html").write_text(
        f"<link rel=stylesheet href='file://{tmp_path}/secret.css'><p>Text<img src='{secret}'>"
        f"<object data='file://{secret}'></object><iframe src='file:///etc/passwd'></iframe>"
    )
    for name in ("evil.md", "evil.html"):
        for output in ("docx", "epub", "odt", "html", "pdf"):
            if name.endswith(output):
                continue
            [out] = convert("document", output, tmp_path / name)
            if output == "pdf":
                with pikepdf.open(out) as pdf:
                    assert not any(p.get_images() for p in pdf.pages)
            elif output == "html":
                assert "base64" not in out.read_text() and "TOPSECRET" not in out.read_text()
            else:
                z = zipfile.ZipFile(out)
                assert not any(re.search(r"media/|Pictures/", n) and n.endswith("png") for n in z.namelist())
                assert not any(b"TOPSECRET" in z.read(n) for n in z.namelist())


@pytest.mark.parametrize("source", ["slides.pptx", "slides.ppt", "slides.odp"])
def test_presentation(convert, samples, source):
    [out] = convert("presentation", "pdf", samples / source)
    assert "Grüße" in pdf_text(out)


def test_from_pdf(convert, samples):
    [out] = convert("pdf", "txt", samples / "text.pdf")
    assert "Annual meeting" in out.read_text()
    [out] = convert("pdf", "html", samples / "text.pdf")
    assert "budget" in out.read_text()
    for mode in ("layout", "text"):
        [out] = convert("pdf", "docx", samples / "text.pdf", pdf_mode=mode)
        assert "budget" in re.sub(r"<[^>]+>", "", zipfile.ZipFile(out).read("word/document.xml").decode())
    convert("pdf", "txt", samples / "scan.pdf", fails="OCR")


# --- PDF tools


def test_pdf_pages(convert, samples):
    [out] = convert("pdf-merge", "pdf", samples / "five.pdf", samples / "text.pdf")
    assert len(pikepdf.open(out).pages) == 6
    assert len(convert("pdf-split", "pdf", samples / "five.pdf")) == 5
    parts = convert("pdf-split", "pdf", samples / "five.pdf", split_mode="every", every=2)
    assert [len(pikepdf.open(p).pages) for p in parts] == [2, 2, 1]
    parts = convert("pdf-split", "pdf", samples / "five.pdf", split_mode="ranges", ranges="1-2, 4-")
    assert [p.name for p in parts] == ["five pages 1-2.pdf", "five pages 4-5.pdf"]
    convert("pdf-split", "pdf", samples / "five.pdf", split_mode="ranges", ranges="4-9", fails="5 pages")
    convert("pdf-split", "pdf", samples / "five.pdf", split_mode="ranges", ranges="3-1", fails="not valid")
    [out] = convert("pdf-rotate", "pdf", samples / "five.pdf", angle="90", pages="2")
    assert [int(p.obj.get("/Rotate", 0)) for p in pikepdf.open(out).pages] == [0, 90, 0, 0, 0]


def test_pdf_compress(convert, samples):
    before = (samples / "heavy.pdf").stat().st_size
    sizes = [convert("pdf-compress", "pdf", samples / "heavy.pdf", level=v)[0] for v in ("light", "medium", "strong")]
    assert before > sizes[0].stat().st_size > sizes[1].stat().st_size > sizes[2].stat().st_size
    tool("pdftoppm", "-r", "30", sizes[2], sizes[2].with_suffix(""))
    [small] = convert("pdf-compress", "pdf", samples / "text.pdf")
    assert small.stat().st_size <= (samples / "text.pdf").stat().st_size


@pytest.mark.parametrize("output", BY_ID["pdf-to-images"].outputs)
def test_pdf_to_images(convert, samples, output):
    out = convert("pdf-to-images", output, samples / "five.pdf", dpi=72, pages="2-3")
    assert [p.name for p in out] == [f"five page 2.{output}", f"five page 3.{output}"]
    assert Image.open(out[0]).size == (595, 842)


def test_ocr(convert, samples):
    [out] = convert("ocr", "pdf", samples / "scan.pdf")
    assert "Quarterly report" in pdf_text(out)
    with pikepdf.open(out) as pdf:
        assert len(pdf.pages[0].get_images()) == 1  # the scan itself is untouched
    [out] = convert("ocr", "txt", samples / "scan.pdf", language="eng")
    assert "library" in out.read_text()
    [out] = convert("ocr", "pdf", samples / "scan.png")
    assert "Quarterly report" in pdf_text(out)
    [out] = convert("ocr", "txt", samples / "text.pdf")
    assert "Annual meeting" in out.read_text()


def test_ocr_text_lines_up_on_rotated_pages(convert, samples, tmp_path):
    def position(path):
        box = tool("pdftotext", "-bbox", path, "-")
        x, y = re.search(r'xMin="([\d.]+)" yMin="([\d.]+)"[^>]*>Quarterly', box).groups()
        return float(x), float(y)

    turned = tmp_path / "turned.pdf"
    with pikepdf.open(samples / "scan.pdf") as pdf:
        page = pdf.pages[0]
        w, h = (float(v) for v in page.mediabox[2:])
        # Stored on its side and turned upright by /Rotate, as scanners do it.
        page.contents_add(f"q 0 1 -1 0 {h} 0 cm".encode(), prepend=True)
        page.contents_add(b"Q")
        page.mediabox = [0, 0, h, w]
        page.rotate(90, relative=False)
        pdf.save(turned)
    straight = position(convert("ocr", "pdf", samples / "scan.pdf")[0])
    rotated = position(convert("ocr", "pdf", turned)[0])
    assert abs(straight[0] - 58) < 6 and abs(straight[1] - 100) < 12
    assert abs(straight[0] - rotated[0]) < 3 and abs(straight[1] - rotated[1]) < 3


# --- broken and hostile files


@pytest.mark.parametrize("converter, output, source", [
    ("image", "png", "fake.jpg"), ("pdf-compress", "pdf", "fake.pdf"), ("pdf", "docx", "fake.pdf"),
    ("document", "pdf", "fake.docx"), ("video", "mp4", "fake.mp4"), ("ocr", "txt", "fake.jpg"),
    ("images-to-pdf", "pdf", "fake.jpg"),
])  # fmt: skip
def test_broken_files(convert, samples, converter, output, source):
    convert(converter, output, samples / source, fails="could not be converted")


def test_hostile_files(convert, samples, tmp_path):
    for c, out in (("pdf-rotate", "pdf"), ("ocr", "txt"), ("pdf", "txt"), ("pdf-to-images", "png")):
        convert(c, out, samples / "locked.pdf", fails="password")
    Image.new("1", (20000, 20000)).save(tmp_path / "bomb.png")
    convert("image", "jpg", tmp_path / "bomb.png", fails="megapixels")
    convert(
        "image",
        "jpg",
        samples / "photo.png",
        resize="pixels",
        width=16000,
        height=16000,
        fit="stretch",
        fails="megapixels",
    )
    (tmp_path / "bomb.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="30000" height="30000"/>')
    convert("image", "png", tmp_path / "bomb.svg", fails="megapixels")
    with (
        zipfile.ZipFile(tmp_path / "bomb.docx", "w", zipfile.ZIP_DEFLATED) as z,
        z.open("word/document.xml", "w", force_zip64=True) as f,
    ):
        for _ in range(600):
            f.write(bytes(1024 * 1024))
    convert("document", "pdf", tmp_path / "bomb.docx", fails="unpacks")
