"""Image conversion with Pillow. SVG is drawn by librsvg first."""

import io
import warnings
from pathlib import Path

import pillow_heif
from PIL import Image, ImageCms, ImageOps, ImageSequence

from ..config import settings
from .common import DAMAGED, Context, ConvertError

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = settings.max_megapixels * 1_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)

# Only these decoders may be used, whatever the file claims to be.
DECODERS = {
    "jpg": "JPEG", "png": "PNG", "webp": "WEBP", "avif": "AVIF", "heic": "HEIF", "gif": "GIF",
    "tiff": "TIFF", "bmp": "BMP", "ico": "ICO",
}  # fmt: skip
FORMATS = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "avif": "AVIF", "gif": "GIF",
           "tiff": "TIFF", "bmp": "BMP", "ico": "ICO"}  # fmt: skip
TOO_LARGE = f"Images can have at most {settings.max_megapixels} megapixels."


def open_image(ctx: Context, path: Path, svg_size: tuple[int | None, int | None] = (None, None)):
    """Open an image without decoding it yet, after checking its dimensions."""
    if path.suffix == ".svg":
        path = _draw_svg(ctx, path, svg_size)
        decoders = ["PNG"]
    else:
        decoders = [DECODERS[path.suffix[1:]], *(["MPO"] if path.suffix == ".jpg" else [])]
    try:
        im = Image.open(path, formats=decoders)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ConvertError(TOO_LARGE) from None
    except Exception:
        # Phones and websites often hand out images under the wrong extension.
        try:
            im = Image.open(path, formats=[*set(DECODERS.values()), "MPO"])
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise ConvertError(TOO_LARGE) from None
        except Exception:
            raise ConvertError(DAMAGED) from None
    _check_pixels(*im.size)
    return im


def _check_pixels(w: int, h: int) -> None:
    if w * h > settings.max_megapixels * 1_000_000:
        raise ConvertError(TOO_LARGE)


def _draw_svg(ctx: Context, path: Path, size: tuple[int | None, int | None]) -> Path:
    # In an empty folder, so that relative references inside the file lead nowhere.
    folder = ctx.tmp / "svg"
    folder.mkdir(exist_ok=True)
    source, target = folder / "in.svg", ctx.tmp / f"{path.stem}-svg.png"
    source.write_bytes(path.read_bytes())
    args = ["--keep-aspect-ratio"]
    for flag, value in zip(("-w", "-h"), size, strict=True):
        if value:
            args += [flag, str(value)]
    ctx.run("rsvg-convert", *args, "-o", target, source)
    return target


def to_srgb(im: Image.Image) -> Image.Image:
    """Return RGB or RGBA in sRGB, with the camera's rotation applied."""
    icc = im.info.get("icc_profile")
    im = ImageOps.exif_transpose(im)
    if im.mode.startswith("I") or im.mode == "F":
        if im.mode != "F":
            im = im.convert("I").point(lambda v: v / 256)
        im = im.convert("L")
    alpha = "A" in im.getbands() or "transparency" in im.info
    if icc and im.mode in ("RGB", "RGBA", "CMYK", "L"):
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            mode = "RGBA" if im.mode == "RGBA" else "RGB"
            im = ImageCms.profileToProfile(im, source, ImageCms.createProfile("sRGB"), outputMode=mode)
        except (ImageCms.PyCMSError, OSError, ValueError):
            pass  # a broken profile is no reason to refuse the picture
    return im.convert("RGBA" if alpha else "RGB")


def flatten(im: Image.Image, color: str) -> Image.Image:
    if im.mode != "RGBA":
        return im.convert("RGB")
    canvas = Image.new("RGB", im.size, color)
    canvas.paste(im, mask=im.getchannel("A"))
    return canvas


def transform(im: Image.Image, o: dict) -> Image.Image:
    if o["rotate"] != "0":
        im = im.rotate(-int(o["rotate"]), expand=True)
    if o["flip"] != "none":
        im = ImageOps.mirror(im) if o["flip"] == "horizontal" else ImageOps.flip(im)
    size = target_size(im.size, o)
    if o["resize"] == "pixels" and o["width"] and o["height"] and o["fit"] == "crop":
        return ImageOps.fit(im, size, Image.Resampling.LANCZOS)
    return im if size == im.size else im.resize(size, Image.Resampling.LANCZOS)


def target_size(size: tuple[int, int], o: dict) -> tuple[int, int]:
    w, h = size
    if o["resize"] == "percent":
        w, h = w * o["percent"] / 100, h * o["percent"] / 100
    elif o["resize"] == "pixels":
        tw, th = o["width"], o["height"]
        if not tw and not th:
            raise ConvertError("Enter a width or a height.")
        if tw and th and o["fit"] in ("crop", "stretch"):
            w, h = tw, th
        else:
            scale = min(x for x in (tw and tw / w, th and th / h) if x)
            w, h = w * scale, h * scale
    w, h = max(1, round(w)), max(1, round(h))
    _check_pixels(w, h)
    return w, h


def convert(ctx: Context) -> None:
    o, fmt = ctx.opts, ctx.output
    wanted = (o["width"], o["height"]) if o["resize"] == "pixels" and o["rotate"] in ("0", "180") else (None, None)
    source = open_image(ctx, ctx.input, wanted)
    meta = {}
    if not o["strip"]:
        exif = source.getexif()
        exif.pop(0x0112, None)  # the rotation is applied to the pixels
        if len(exif):
            meta["exif"] = exif.tobytes()

    try:
        frames, durations = _frames(source, o, animated=fmt in ("gif", "webp"))
    except (OSError, SyntaxError, ValueError, EOFError):
        raise ConvertError(DAMAGED) from None
    ctx.progress(0.4)

    if fmt in ("jpg", "bmp"):
        frames = [flatten(frames[0], o["background"])]
    if fmt == "ico":
        frames = [_icon(frames[0])]
        biggest = int(o["icon_size"])
        meta["sizes"] = [(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= biggest]
    if len(frames) > 1:
        meta |= {"save_all": True, "duration": durations, "loop": source.info.get("loop", 0)}
        if fmt == "gif":
            meta["disposal"] = 2

    def encode(images: list[Image.Image], quality: int, fast: bool = False) -> bytes:
        kw = dict(meta)
        if len(images) > 1:
            kw["append_images"] = images[1:]
        if fmt == "jpg":
            kw |= {"quality": min(quality, 95), "optimize": True, "progressive": True}
            if quality >= 90:
                kw["subsampling"] = 0
        elif fmt == "webp":
            kw |= {"quality": quality, "method": 2 if fast or len(images) > 1 else 4}
        elif fmt == "avif":
            kw |= {"quality": quality, "speed": 8 if fast else 6, "max_threads": 1}
        elif fmt == "tiff":
            kw["compression"] = "tiff_lzw"
        buf = io.BytesIO()
        images[0].save(buf, FORMATS[fmt], **kw)
        return buf.getvalue()

    if fmt in ("jpg", "png", "webp", "avif") and o["compression"] == "target":
        data = _fit_size(ctx, frames, encode, fmt, o["target_kb"] * 1000)
    else:
        data = encode(frames, o["quality"])
    ctx.result().write_bytes(data)


def _frames(source: Image.Image, o: dict, animated: bool) -> tuple[list[Image.Image], list[int]]:
    count = getattr(source, "n_frames", 1) if animated and source.format in ("GIF", "WEBP", "PNG") else 1
    if count == 1:
        return [transform(to_srgb(source), o)], [0]
    turned = source.size[::-1] if o["rotate"] in ("90", "270") else source.size
    w, h = target_size(turned, o)
    # All frames are held in memory at four bytes per pixel.
    if max(w * h, source.width * source.height) * count > 100_000_000:
        raise ConvertError("This animation is too long or too large. Try smaller dimensions or fewer frames.")
    frames, durations = [], []
    for frame in ImageSequence.Iterator(source):
        durations.append(int(frame.info.get("duration", 100)) or 100)
        frames.append(transform(frame.convert("RGBA"), o))
    return frames, durations


def _icon(im: Image.Image) -> Image.Image:
    """Icons are square: pad with transparency, and never store less than the listed sizes."""
    return ImageOps.pad(im.convert("RGBA"), (256, 256), Image.Resampling.LANCZOS, color=(0, 0, 0, 0))


def _fit_size(ctx: Context, frames, encode, fmt: str, limit: int) -> bytes:
    """Find the best picture that fits: quality first, then colours or dimensions."""
    if fmt == "png":
        data = encode(frames, 0)
        if len(data) <= limit:
            return data

    def attempt(images) -> tuple[bytes | None, int]:
        """The best result that fits, if any, and the smallest size that was seen."""
        if fmt == "png":  # lossless, so only fewer colours help
            for colors in (256, 128, 64, 32):
                method = Image.Quantize.FASTOCTREE if images[0].mode == "RGBA" else Image.Quantize.MEDIANCUT
                data = encode([images[0].quantize(colors, method=method)], 0)
                if len(data) <= limit:
                    return data, len(data)
            return None, len(data)
        # Try the worst acceptable quality first: if that is too large, there is no point in searching.
        low, high, best = 30, 95, encode(images, 30, fast=True)
        if len(best) > limit:
            return None, len(best)
        while low < high:
            q = (low + high + 1) // 2
            data = encode(images, q, fast=True)
            if len(data) <= limit:
                best, low = data, q
            else:
                high = q - 1
        return best, len(best)

    scale, images = 1.0, frames
    for step in range(14):
        data, smallest = attempt(images)
        if data:
            return data
        ctx.progress(0.4 + step * 0.04)
        # The size grows roughly with the area. Stay a little above the estimate, to not shrink too much.
        scale *= max(0.3, min(0.85, (limit / smallest) ** 0.5 * 1.1))
        size = (max(1, round(frames[0].width * scale)), max(1, round(frames[0].height * scale)))
        images = [f.resize(size, Image.Resampling.LANCZOS) for f in frames]
    raise ConvertError("This maximum size is too small for the picture.")
