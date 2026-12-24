"""Declarations of every converter.

The interface, option validation and API reference are all derived from this. It must stay free of
heavy imports, because the web container has none of the conversion tools: a converter names its
implementation as "module:function" and only the runner imports it.
"""

import re
from dataclasses import dataclass
from typing import Any

ALIASES = {
    "jpeg": "jpg", "jfif": "jpg", "tif": "tiff", "heif": "heic", "htm": "html", "xhtml": "html",
    "markdown": "md", "text": "txt", "oga": "ogg", "aif": "aiff", "mpeg": "mpg", "qt": "mov",
}  # fmt: skip


def extension(filename: str) -> str:
    """Normalised extension of a file name, or an empty string."""
    _, dot, ext = filename.rpartition(".")
    ext = ext.lower().strip() if dot else ""
    ext = ALIASES.get(ext, ext)
    return ext if re.fullmatch(r"[a-z0-9]{1,8}", ext) else ""


class OptionError(ValueError):
    """An option value the caller has to correct."""


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    type: str  # int, float, bool, select, color, time, pages
    default: Any = None
    min: float | None = None
    max: float | None = None
    unit: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    help: str = ""
    inputs: frozenset[str] | None = None  # only for these input formats
    outputs: frozenset[str] | None = None  # only for these output formats
    show_if: tuple[str, tuple[Any, ...]] | None = None  # (other key, values that reveal this one)

    def applies(self, inputs: set[str], output: str) -> bool:
        return (self.outputs is None or output in self.outputs) and (
            self.inputs is None or bool(self.inputs & inputs)
        )

    def parse(self, value: Any) -> Any:
        if value is None or value == "":
            return self.default
        try:
            return getattr(self, f"_parse_{self.type}")(value)
        except OptionError as e:
            raise OptionError(f"{self.label}: {e}") from None
        except (TypeError, ValueError, OverflowError):
            raise OptionError(f"{self.label}: {str(value)[:40]!r} is not valid") from None

    def _range(self, n):
        if n != n or (self.min is not None and n < self.min) or (self.max is not None and n > self.max):
            raise OptionError(f"must be between {self.min:g} and {self.max:g}")
        return n

    def _parse_int(self, v):
        n = float(v)
        if isinstance(v, bool) or n != int(n):
            raise OptionError("must be a whole number")
        return self._range(int(n))

    def _parse_float(self, v):
        if isinstance(v, bool):
            raise ValueError
        return self._range(float(v))

    def _parse_bool(self, v):
        if isinstance(v, bool):
            return v
        return {"true": True, "false": False}[str(v).lower()] if str(v).lower() in ("true", "false") else self._bad()

    def _bad(self):
        raise OptionError("must be true or false")

    def _parse_select(self, v):
        if str(v) not in (c[0] for c in self.choices):
            raise OptionError("must be one of " + ", ".join(c[0] for c in self.choices))
        return str(v)

    def _parse_color(self, v):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)):
            raise OptionError("must look like #ffffff")
        return str(v).lower()

    def _parse_time(self, v):
        """Seconds, MM:SS or HH:MM:SS, with optional fractions."""
        if not re.fullmatch(r"(\d{1,2}:){0,2}\d{1,6}(\.\d{1,3})?", str(v)):
            raise OptionError("must look like 90, 1:30 or 0:01:30")
        seconds = 0.0
        for part in str(v).split(":"):
            seconds = seconds * 60 + float(part)
        return seconds

    def _parse_pages(self, v):
        v = re.sub(r"\s+", "", str(v))
        if len(v) > 200 or not re.fullmatch(r"(\d{1,5}(-\d{0,5})?)(,\d{1,5}(-\d{0,5})?)*", v):
            raise OptionError("must look like 1-3,5,8-")
        return v

    def public(self) -> dict:
        d = {"key": self.key, "label": self.label, "type": self.type, "default": self.default}
        for k in ("min", "max", "unit", "help"):
            if getattr(self, k) not in (None, ""):
                d[k] = getattr(self, k)
        if self.choices:
            d["choices"] = [{"value": v, "label": label} for v, label in self.choices]
        for k in ("inputs", "outputs"):
            if getattr(self, k) is not None:
                d[k] = sorted(getattr(self, k))
        if self.show_if:
            d["show_if"] = {"key": self.show_if[0], "values": list(self.show_if[1])}
        return d


@dataclass(frozen=True)
class Converter:
    id: str
    category: str  # image, audio, video, document, pdf
    name: str
    description: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    run: str
    options: tuple[Option, ...] = ()
    heavy: bool = False
    tool: bool = False  # an action such as "Merge PDFs" rather than a change of format
    combine: bool = False  # all files go into one result
    min_files: int = 1
    same_format: bool = True  # whether input and output format may be equal

    def validate(self, exts: list[str], output: str, raw: dict[str, Any]) -> dict[str, Any]:
        """Check a request and return the complete set of parsed options."""
        if output not in self.outputs:
            raise OptionError(f"{self.name} cannot produce {output[:12]!r}")
        for ext in exts:
            if ext not in self.inputs:
                raise OptionError(f"{self.name} does not accept .{ext or '?'} files")
            if ext == output and not self.same_format:
                raise OptionError(f"The file is already in {output.upper()} format")
        if len(exts) < self.min_files:
            raise OptionError(f"{self.name} needs at least {self.min_files} files")
        unknown = set(raw) - {o.key for o in self.options}
        if unknown:
            raise OptionError(f"Unknown option {sorted(unknown)[0][:40]!r}")
        # Options that do not apply to this combination fall back to their default, so that one set
        # of options can be sent for several output formats.
        return {
            o.key: o.parse(raw.get(o.key)) if o.applies(set(exts), output) else o.default
            for o in self.options
        }

    def public(self) -> dict:
        return {
            "id": self.id, "category": self.category, "name": self.name,
            "description": self.description, "inputs": list(self.inputs),
            "outputs": list(self.outputs), "tool": self.tool, "combine": self.combine,
            "min_files": self.min_files, "same_format": self.same_format,
            "options": [o.public() for o in self.options],
        }  # fmt: skip


def _f(*items: str) -> frozenset[str]:
    return frozenset(items)


IMAGE_IN = ("jpg", "png", "webp", "avif", "heic", "gif", "tiff", "bmp", "ico", "svg")
VIDEO_IN = ("mp4", "m4v", "mov", "mkv", "webm", "avi", "wmv", "flv", "mpg", "ts", "3gp")
AUDIO_IN = ("mp3", "m4a", "aac", "ogg", "opus", "flac", "wav", "wma", "aiff", "amr")
SIZED = _f("jpg", "png", "webp", "avif")
VIDEO_FILES = _f("mp4", "webm", "mkv", "mov")
TRIM = (
    Option("start", "Start at", "time", help="For example 1:30. Empty means the beginning."),
    Option("end", "End at", "time", help="For example 2:45. Empty means the end."),
)
PAGE_SIZES = (("a4", "A4"), ("letter", "Letter"), ("a5", "A5"), ("a3", "A3"), ("legal", "Legal"))
IMAGE_DPI = Option("dpi", "Resolution", "int", 150, 36, 400, "DPI", help="150 for screens, 300 for print.")

CONVERTERS: tuple[Converter, ...] = (
    Converter(
        "image", "image", "Convert image", "Change format, dimensions or file size.",
        IMAGE_IN, ("jpg", "png", "webp", "avif", "gif", "tiff", "bmp", "ico"),
        "image:convert",
        (
            Option("resize", "Dimensions", "select", "none", choices=(
                ("none", "Keep"), ("percent", "Scale by percent"), ("pixels", "Set width and height"))),
            Option("percent", "Scale", "int", 50, 1, 400, "%", show_if=("resize", ("percent",))),
            Option("width", "Width", "int", None, 1, 16000, "px", show_if=("resize", ("pixels",)),
                   help="Leave one side empty to keep the proportions."),
            Option("height", "Height", "int", None, 1, 16000, "px", show_if=("resize", ("pixels",))),
            Option("fit", "If the proportions differ", "select", "inside", choices=(
                ("inside", "Fit inside"), ("crop", "Crop to fill"), ("stretch", "Stretch")),
                show_if=("resize", ("pixels",))),
            Option("compression", "File size", "select", "quality", choices=(
                ("quality", "Choose quality"), ("target", "Choose maximum size")), outputs=SIZED),
            Option("quality", "Quality", "int", 82, 1, 100, "%", outputs=_f("jpg", "webp", "avif"),
                   show_if=("compression", ("quality",))),
            Option("target_kb", "Maximum size", "int", 500, 5, 100000, "KB", outputs=SIZED,
                   show_if=("compression", ("target",)),
                   help="Quality is lowered first, then the dimensions if that is not enough."),
            Option("rotate", "Rotate", "select", "0", choices=(
                ("0", "No"), ("90", "90° right"), ("180", "180°"), ("270", "90° left"))),
            Option("flip", "Mirror", "select", "none", choices=(
                ("none", "No"), ("horizontal", "Left to right"), ("vertical", "Top to bottom"))),
            Option("background", "Background for transparent areas", "color", "#ffffff",
                   outputs=_f("jpg", "bmp")),
            Option("icon_size", "Largest icon size", "select", "256", outputs=_f("ico"), choices=tuple(
                (s, f"{s} px") for s in ("256", "128", "64", "48", "32", "16"))),
            Option("strip", "Remove metadata such as location and camera", "bool", True,
                   outputs=_f("jpg", "png", "webp", "avif", "tiff")),
        ),
    ),
    Converter(
        "images-to-pdf", "image", "Images to PDF", "Put one or more images into a PDF, one per page.",
        IMAGE_IN, ("pdf",), "pdf:from_images",
        (
            Option("page_size", "Page size", "select", "a4", choices=(("image", "Same as image"), *PAGE_SIZES)),
            Option("orientation", "Orientation", "select", "auto", choices=(
                ("auto", "Match each image"), ("portrait", "Portrait"), ("landscape", "Landscape")),
                show_if=("page_size", tuple(p[0] for p in PAGE_SIZES))),
            Option("margin", "Margin", "int", 10, 0, 50, "mm",
                   show_if=("page_size", tuple(p[0] for p in PAGE_SIZES))),
        ),
        combine=True,
    ),
    Converter(
        "audio", "audio", "Convert audio", "Convert audio files, or take the sound out of a video.",
        AUDIO_IN + VIDEO_IN, ("mp3", "m4a", "aac", "ogg", "opus", "flac", "wav"),
        "media:audio",
        (
            Option("bitrate", "Bitrate", "select", "192", outputs=_f("mp3", "m4a", "aac", "ogg", "opus"),
                   choices=tuple((b, f"{b} kbit/s") for b in ("64", "96", "128", "160", "192", "256", "320"))),
            Option("sample_rate", "Sample rate", "select", "keep", choices=(
                ("keep", "Keep"), ("48000", "48 kHz"), ("44100", "44.1 kHz"), ("24000", "24 kHz"), ("16000", "16 kHz")),
                help="Opus always uses 48, 24 or 16 kHz."),
            Option("channels", "Channels", "select", "keep", choices=(
                ("keep", "Keep"), ("1", "Mono"), ("2", "Stereo"))),
            *TRIM,
            Option("normalize", "Even out the loudness", "bool", False),
            Option("strip", "Remove tags such as title and artist", "bool", False),
        ),
    ),
    Converter(
        "video", "video", "Convert video", "Change format, resolution or file size, or make a GIF.",
        VIDEO_IN + ("gif",), ("mp4", "webm", "mkv", "mov", "gif"), "media:video",
        (
            Option("mode", "File size", "select", "quality", outputs=VIDEO_FILES, choices=(
                ("quality", "Choose quality"), ("target", "Choose maximum size"),
                ("copy", "Keep streams unchanged (fast)")),
                help="Keeping the streams only changes the container and works if the codecs fit it."),
            Option("quality", "Quality", "select", "balanced", outputs=VIDEO_FILES, choices=(
                ("high", "High"), ("balanced", "Balanced"), ("small", "Small file")),
                show_if=("mode", ("quality",))),
            Option("target_mb", "Maximum size", "float", 25, 0.5, 1000, "MB", outputs=VIDEO_FILES,
                   show_if=("mode", ("target",))),
            Option("resolution", "Resolution", "select", "keep", outputs=VIDEO_FILES, choices=(
                ("keep", "Keep"), ("1080", "1080p"), ("720", "720p"), ("480", "480p"), ("360", "360p")),
                show_if=("mode", ("quality", "target"))),
            Option("fps", "Frame rate", "select", "keep", outputs=VIDEO_FILES, choices=(
                ("keep", "Keep"), ("60", "60 fps"), ("30", "30 fps"), ("25", "25 fps"), ("24", "24 fps"), ("15", "15 fps")),
                show_if=("mode", ("quality", "target"))),
            Option("gif_width", "Width", "int", 480, 64, 1000, "px", outputs=_f("gif")),
            Option("gif_fps", "Frame rate", "int", 12, 1, 30, "fps", outputs=_f("gif")),
            *TRIM,
            Option("mute", "Remove sound", "bool", False, outputs=VIDEO_FILES),
        ),
        heavy=True,
    ),
    Converter(
        "document", "document", "Convert document", "Convert text documents and e-books.",
        ("docx", "doc", "odt", "rtf", "html", "md", "txt", "epub"),
        ("pdf", "docx", "odt", "rtf", "html", "md", "txt", "epub"), "documents:document",
        (
            Option("page_size", "Page size", "select", "a4", choices=PAGE_SIZES,
                   inputs=_f("html", "md", "txt", "epub"), outputs=_f("pdf")),
            Option("margin", "Margin", "int", 20, 0, 60, "mm",
                   inputs=_f("html", "md", "txt", "epub"), outputs=_f("pdf")),
            Option("font_size", "Font size", "int", 11, 6, 24, "pt",
                   inputs=_f("md", "txt", "epub"), outputs=_f("pdf")),
            Option("toc", "Add a table of contents", "bool", False,
                   inputs=_f("html", "md", "epub"), outputs=_f("pdf", "html", "epub", "docx", "odt")),
        ),
        heavy=True, same_format=False,
    ),
    Converter(
        "presentation", "document", "Presentation to PDF", "Turn slides into a PDF.",
        ("pptx", "ppt", "odp"), ("pdf",), "documents:presentation", heavy=True,
    ),
    Converter(
        "pdf", "pdf", "Convert PDF", "Get the text of a PDF back into an editable format.",
        ("pdf",), ("docx", "txt", "html"), "documents:from_pdf",
        (
            Option("pdf_mode", "Priority", "select", "layout", outputs=_f("docx"), choices=(
                ("layout", "Keep the layout"), ("text", "Flowing text, easier to edit")),
                help="Best effort: complex pages rarely survive this unchanged."),
            Option("keep_columns", "Keep columns and spacing", "bool", False, outputs=_f("txt")),
        ),
        heavy=True,
    ),
    Converter(
        "pdf-to-images", "pdf", "PDF to images", "Turn each page into an image.",
        ("pdf",), ("jpg", "png", "webp", "tiff"), "pdf:to_images",
        (
            IMAGE_DPI,
            Option("pages", "Pages", "pages", help="For example 1-3,5. Empty means all."),
            Option("quality", "Quality", "int", 85, 1, 100, "%", outputs=_f("jpg", "webp")),
        ),
    ),
    Converter(
        "pdf-merge", "pdf", "Merge PDFs", "Join several PDFs in the order you choose.",
        ("pdf",), ("pdf",), "pdf:merge", tool=True, combine=True, min_files=2,
    ),
    Converter(
        "pdf-split", "pdf", "Split PDF", "Cut a PDF into parts, or take out some pages.",
        ("pdf",), ("pdf",), "pdf:split",
        (
            Option("split_mode", "Split", "select", "pages", choices=(
                ("pages", "One file per page"), ("every", "Every few pages"), ("ranges", "By page ranges"))),
            Option("every", "Pages per file", "int", 2, 1, 500, show_if=("split_mode", ("every",))),
            Option("ranges", "Ranges", "pages", show_if=("split_mode", ("ranges",)),
                   help="Each range becomes one file: 1-3,5,8- makes three files."),
        ),
        tool=True,
    ),
    Converter(
        "pdf-compress", "pdf", "Compress PDF", "Make a PDF smaller by reducing its images.",
        ("pdf",), ("pdf",), "pdf:compress",
        (Option("level", "Compression", "select", "medium", choices=(
            ("light", "Light, 200 DPI"), ("medium", "Medium, 150 DPI"), ("strong", "Strong, 100 DPI"))),),
        tool=True,
    ),
    Converter(
        "pdf-rotate", "pdf", "Rotate PDF", "Turn all or some pages.",
        ("pdf",), ("pdf",), "pdf:rotate",
        (
            Option("angle", "Rotate", "select", "90", choices=(
                ("90", "90° right"), ("180", "180°"), ("270", "90° left"))),
            Option("pages", "Pages", "pages", help="For example 1-3,5. Empty means all."),
        ),
        tool=True,
    ),
    Converter(
        "ocr", "pdf", "Recognize text (OCR)", "Make scans searchable, or get their text.",
        ("pdf", "jpg", "png", "webp", "tiff", "bmp", "heic"), ("pdf", "txt"), "pdf:ocr",
        (
            Option("language", "Language", "select", "eng+deu", choices=(
                ("eng+deu", "English and German"), ("eng", "English"), ("deu", "German"))),
            Option("force", "Also read pages that already contain text", "bool", False, inputs=_f("pdf")),
        ),
        heavy=True, tool=True,
    ),
)  # fmt: skip

BY_ID = {c.id: c for c in CONVERTERS}
