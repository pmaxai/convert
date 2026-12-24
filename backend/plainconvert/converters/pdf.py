"""PDF tools on top of pikepdf, Poppler and Tesseract."""

import io
import os
import zlib
from pathlib import Path

import img2pdf
import pikepdf
from PIL import Image

from ..config import settings
from . import image
from .common import DAMAGED, Context, ConvertError, parse_ranges

LEVELS = {"light": (200, 85), "medium": (150, 72), "strong": (100, 50)}


def open_pdf(path: Path) -> pikepdf.Pdf:
    try:
        pdf = pikepdf.open(path)
        pages = len(pdf.pages)
    except pikepdf.PasswordError:
        raise ConvertError("This PDF is protected with a password. Remove the password first.") from None
    except Exception:
        raise ConvertError(DAMAGED) from None
    if not pages:
        raise ConvertError("This PDF has no pages.")
    if pages > settings.max_pdf_pages:
        raise ConvertError(f"PDFs can have at most {settings.max_pdf_pages} pages.")
    return pdf


def _save(pdf: pikepdf.Pdf, target: Path) -> None:
    pdf.save(target, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True)


def merge(ctx: Context) -> None:
    result = pikepdf.new()
    for i, (path, _) in enumerate(ctx.inputs):
        with open_pdf(path) as pdf:
            result.pages.extend(pdf.pages)
        ctx.progress(i + 1, len(ctx.inputs) + 1)
    _save(result, ctx.result(f"{ctx.stem} merged.pdf"))


def split(ctx: Context) -> None:
    o = ctx.opts
    with open_pdf(ctx.input) as pdf:
        count = len(pdf.pages)
        if o["split_mode"] == "ranges":
            if not o["ranges"]:
                raise ConvertError("Enter the page ranges, for example 1-3,5.")
            parts = parse_ranges(o["ranges"], count)
        else:
            n = o["every"] if o["split_mode"] == "every" else 1
            parts = [list(range(i, min(i + n, count))) for i in range(0, count, n)]
        width = len(str(count))
        for i, pages in enumerate(parts):
            part = pikepdf.new()
            for p in pages:
                part.pages.append(pdf.pages[p])
            # Otherwise every part carries along resources of the pages left out.
            part.remove_unreferenced_resources()
            first, last = f"{pages[0] + 1:0{width}}", f"{pages[-1] + 1:0{width}}"
            label = f"page {first}" if len(pages) == 1 else f"pages {first}-{last}"
            _save(part, ctx.result(f"{ctx.stem} {label}.pdf"))
            ctx.progress(i + 1, len(parts))


def rotate(ctx: Context) -> None:
    with open_pdf(ctx.input) as pdf:
        for part in parse_ranges(ctx.opts["pages"], len(pdf.pages)):
            for p in part:
                pdf.pages[p].rotate(int(ctx.opts["angle"]), relative=True)
        _save(pdf, ctx.result(f"{ctx.stem} rotated.pdf"))


def compress(ctx: Context) -> None:
    dpi, quality = LEVELS[ctx.opts["level"]]
    target = ctx.result(f"{ctx.stem} compressed.pdf")
    seen = set()
    with open_pdf(ctx.input) as pdf:
        for i, page in enumerate(pdf.pages):
            # A picture cannot be printed larger than its page, so this never goes below the DPI.
            box = [float(v) for v in page.mediabox]
            longest = max(abs(box[2] - box[0]), abs(box[3] - box[1])) / 72 * dpi
            for picture in _pictures(page):
                if picture.objgen not in seen:
                    seen.add(picture.objgen)
                    _shrink(picture, longest, quality)
            ctx.progress(i + 1, len(pdf.pages) + 1)
        pdf.remove_unreferenced_resources()
        pdf.save(target, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True,
                 recompress_flate=True)  # fmt: skip
    if target.stat().st_size >= ctx.input.stat().st_size:
        target.write_bytes(ctx.input.read_bytes())  # already as small as it gets


def _pictures(holder, depth: int = 0):
    """Image objects of a page, including those inside nested forms."""
    resources = holder.get("/Resources")
    objects = resources.get("/XObject") if resources is not None else None
    if objects is None or depth > 5:
        return
    for obj in list(objects.values()):
        kind = obj.get("/Subtype")
        if kind == "/Image":
            yield obj
        elif kind == "/Form":
            yield from _pictures(obj, depth + 1)


def _shrink(obj, longest: float, quality: int) -> None:
    try:
        w, h = int(obj.Width), int(obj.Height)
        if w * h < 10_000 or w * h > settings.max_megapixels * 1_000_000:
            return
        if obj.get("/ImageMask") or int(obj.get("/BitsPerComponent", 8)) == 1 or "/Decode" in obj or "/Mask" in obj:
            return  # stencils and black-and-white scans are already compact
        im = pikepdf.PdfImage(obj).as_pil_image()
        if im.mode not in ("RGB", "L"):
            if im.mode != "P":
                return  # CMYK and the like would change colour
            im = im.convert("RGB")
        scale = min(1.0, longest / max(w, h))
        if scale < 0.95:
            im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True)
        if buf.tell() >= len(obj.read_raw_bytes()) * 0.95:
            return
        space = obj.get("/ColorSpace")
        obj.write(buf.getvalue(), filter=pikepdf.Name.DCTDecode)
        obj.Width, obj.Height, obj.BitsPerComponent = im.width, im.height, 8
        # A matching ICC profile stays; indexed and other colour spaces no longer apply.
        icc = isinstance(space, pikepdf.Array) and space[0] == "/ICCBased"
        if not (icc and int(space[1].N) == len(im.getbands())):
            obj.ColorSpace = pikepdf.Name.DeviceRGB if im.mode == "RGB" else pikepdf.Name.DeviceGray
    except (pikepdf.PdfError, pikepdf.UnsupportedImageTypeError, NotImplementedError, OSError, zlib.error,
            AttributeError, KeyError, TypeError, ValueError):  # fmt: skip
        return  # leave pictures that cannot be read as they are


def _size_in_pixels(page: pikepdf.Page, dpi: int) -> tuple[float, float]:
    box = [float(v) for v in page.cropbox]
    unit = float(page.obj.get("/UserUnit", 1))
    return abs(box[2] - box[0]) * unit / 72 * dpi, abs(box[3] - box[1]) * unit / 72 * dpi


def _draw(ctx: Context, page: int, dpi: int, name: str, *args: str) -> Path:
    ctx.run("pdftoppm", "-r", str(dpi), "-f", str(page + 1), "-l", str(page + 1), "-singlefile", *args,
            ctx.input, ctx.tmp / name)  # fmt: skip
    return next(ctx.tmp.glob(f"{name}.*"))


def to_images(ctx: Context) -> None:
    dpi, fmt = ctx.opts["dpi"], ctx.output
    with open_pdf(ctx.input) as pdf:
        count = len(pdf.pages)
        pages = [p for part in parse_ranges(ctx.opts["pages"], count) for p in part]
        for p in pages:
            w, h = _size_in_pixels(pdf.pages[p], dpi)
            if w * h > settings.max_megapixels * 1_000_000:
                raise ConvertError(f"Page {p + 1} is too large for this resolution. Choose a lower one.")
    for i, p in enumerate(pages):
        drawn = _draw(ctx, p, dpi, "page")
        name = f"{ctx.stem}.{fmt}" if count == 1 else f"{ctx.stem} page {p + 1:0{len(str(count))}}.{fmt}"
        with Image.open(drawn) as im:
            options = {
                "jpg": {"quality": min(ctx.opts["quality"], 95), "optimize": True},
                "webp": {"quality": ctx.opts["quality"]}, "tiff": {"compression": "tiff_lzw"},
            }.get(fmt, {})  # fmt: skip
            im.save(ctx.result(name), image.FORMATS[fmt], dpi=(dpi, dpi), **options)
        drawn.unlink()
        ctx.progress(i + 1, len(pages))


def _flat_copy(ctx: Context, path: Path, index: int) -> Path:
    """A plain RGB copy with rotation and transparency applied."""
    im = image.flatten(image.to_srgb(image.open_image(ctx, path)), "#ffffff")
    photo = path.suffix in (".jpg", ".heic", ".webp", ".avif")
    target = ctx.tmp / f"flat-{index}.{'jpg' if photo else 'png'}"
    im.save(target, **({"quality": 92} if photo else {}))
    return target


def _pdf_ready(ctx: Context, path: Path, index: int) -> Path:
    if path.suffix == ".jpg":
        with image.open_image(ctx, path) as im:
            plain = im.format == "JPEG" and im.mode in ("RGB", "L") and im.getexif().get(0x0112, 1) == 1
        if plain:
            return path  # goes into the PDF without another round of compression
    return _flat_copy(ctx, path, index)


def from_images(ctx: Context) -> None:
    o = ctx.opts
    files = []
    for i, (path, _) in enumerate(ctx.inputs):
        try:
            files.append(str(_pdf_ready(ctx, path, i)))
        except (OSError, SyntaxError, ValueError):
            raise ConvertError(DAMAGED) from None
        ctx.progress(i + 1, len(ctx.inputs) + 1)
    layout = {}
    if o["page_size"] != "image":
        size = tuple(img2pdf.mm_to_pt(v) for v in {
            "a4": (210, 297), "a5": (148, 210), "a3": (297, 420), "letter": (215.9, 279.4), "legal": (215.9, 355.6),
        }[o["page_size"]])  # fmt: skip
        if o["orientation"] == "landscape":
            size = size[::-1]
        border = img2pdf.mm_to_pt(o["margin"])
        layout["layout_fun"] = img2pdf.get_layout_fun(
            size, None, (border, border), img2pdf.FitMode.into, o["orientation"] == "auto"
        )
    with open(ctx.result(), "wb") as f:
        img2pdf.convert(files, outputstream=f, rotation=img2pdf.Rotation.ifvalid, **layout)


def ocr(ctx: Context) -> None:
    os.environ["OMP_THREAD_LIMIT"] = "2"
    texts = []
    if ctx.ext != "pdf":
        try:
            picture = _flat_copy(ctx, ctx.input, 0)
            with Image.open(picture) as im:
                # Without a sensible DPI the page would come out in an odd size.
                dpi = round(min(im.info.get("dpi", (0, 0)))) or max(70, round(max(im.size) / 11.7))
        except (OSError, SyntaxError, ValueError):
            raise ConvertError(DAMAGED) from None
        if ctx.output == "pdf":
            _tesseract(ctx, picture, dpi, "pdf").replace(ctx.result())
        else:
            texts.append(_tesseract(ctx, picture, dpi, "txt").read_text("utf-8"))
    else:
        with open_pdf(ctx.input) as pdf:
            for i, page in enumerate(pdf.pages):
                existing = "" if ctx.opts["force"] else _text_of(ctx, i)
                if len(existing.strip()) > 20:
                    texts.append(existing)
                else:
                    texts.append(_ocr_page(ctx, page, i))
                ctx.progress(i + 1, len(pdf.pages) + 1)
            if ctx.output == "pdf":
                _save(pdf, ctx.result(f"{ctx.stem} searchable.pdf"))
    if ctx.output == "txt":
        ctx.result().write_text("\n\n".join(t.strip() for t in texts).strip() + "\n", "utf-8")


def _text_of(ctx: Context, page: int) -> str:
    return ctx.run("pdftotext", "-enc", "UTF-8", "-f", str(page + 1), "-l", str(page + 1), ctx.input, "-")


def _ocr_page(ctx: Context, page: pikepdf.Page, index: int) -> str:
    """Recognize one page and, for PDF output, lay the invisible text under it."""
    w, h = _size_in_pixels(page, 300)
    dpi = min(300, int(300 * (25_000_000 / (w * h)) ** 0.5)) if w * h else 300
    drawn = _draw(ctx, index, max(dpi, 50), "ocr", "-gray", "-png")
    if ctx.output == "txt":
        text = _tesseract(ctx, drawn, dpi, "txt").read_text("utf-8")
    else:
        text = ""
        with pikepdf.open(_tesseract(ctx, drawn, dpi, "pdf", "-c", "textonly_pdf=1")) as layer:
            page.add_underlay(layer.pages[0], pikepdf.Rectangle(page.cropbox))
    drawn.unlink()
    return text


def _tesseract(ctx: Context, picture: Path, dpi: int, kind: str, *args: str) -> Path:
    ctx.run("tesseract", picture, ctx.tmp / "ocr-out", "-l", ctx.opts["language"], "--dpi", str(max(dpi, 70)),
            *args, kind)  # fmt: skip
    return ctx.tmp / f"ocr-out.{kind}"
