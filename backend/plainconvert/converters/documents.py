"""Documents through LibreOffice, Pandoc and WeasyPrint.

Pandoc can be talked into reading local files that a document refers to, even with --sandbox. So a
document is first read into Pandoc's syntax tree, every reference is checked here, and only the
cleaned tree is written to the new format.
"""

import base64
import html
import json
import re
import zipfile
from pathlib import Path

from .common import DAMAGED, Context, ConvertError, check_zip

IMAGE_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
    "webp": "image/webp", "svg": "image/svg+xml", "bmp": "image/bmp", "tif": "image/tiff",
    "tiff": "image/tiff",
}  # fmt: skip
# Other metadata can name files to include (css, cover-image) or change the template.
METADATA = {"title", "subtitle", "author", "date", "lang", "abstract", "keywords", "description"}
OFFICE = {"docx", "odt", "rtf", "doc"}
READERS = {"md": "markdown", "html": "html", "docx": "docx", "odt": "odt", "epub": "epub"}
WRITERS = {"md": "gfm", "html": "html5", "txt": "plain"}
LIMITS = ("+RTS", "-M1500M", "-RTS")

# Runs no macros and follows no links to other files.
LO_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""

CSS = """
@page {{ size: {size}; margin: {margin}mm; @bottom-center {{ content: counter(page); font: 8pt sans-serif; color: #666 }} }}
"""
TEXT_CSS = """
html {{ font: {font}pt/1.5 "Liberation Serif", "Noto Serif", "Noto Serif CJK SC", serif; hyphens: auto }}
h1, h2, h3, h4 {{ line-height: 1.25; break-after: avoid; font-family: "Liberation Sans", "Noto Sans", sans-serif }}
img {{ max-width: 100% }}
pre, code {{ font-family: "Liberation Mono", "Noto Sans Mono", monospace; font-size: .88em }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; background: #f4f4f4; padding: .6em .8em }}
table {{ border-collapse: collapse; margin: 1em 0 }}
th, td {{ border: .5pt solid #999; padding: .3em .6em; text-align: left; vertical-align: top }}
blockquote {{ margin-left: 0; padding-left: 1em; border-left: 2pt solid #bbb }}
nav#TOC {{ break-after: page }}
nav#TOC a {{ color: inherit; text-decoration: none }}
"""


def libreoffice(ctx: Context, source: Path, target_filter: str, infilter: str | None = None) -> Path:
    """Convert with LibreOffice and return the new file, in the job's scratch folder."""
    profile, out = ctx.tmp / "lo", ctx.tmp / "lo-out"
    (profile / "user").mkdir(parents=True, exist_ok=True)
    (profile / "user" / "registrymodifications.xcu").write_text(LO_SETTINGS)
    out.mkdir(exist_ok=True)
    ctx.run(
        "soffice", "--headless", "--norestore", "--nolockcheck", "--nodefault",
        f"-env:UserInstallation={profile.as_uri()}", *([f"--infilter={infilter}"] if infilter else []),
        "--convert-to", target_filter, "--outdir", out, source,
    )  # fmt: skip
    result = out / f"{source.stem}.{target_filter.partition(':')[0]}"
    if not result.is_file() or not result.stat().st_size:  # it reports success even on failure
        raise ConvertError(DAMAGED)
    return result


def _deliver(ctx: Context, path: Path) -> None:
    path.replace(ctx.result())


def _check(ctx: Context) -> None:
    if ctx.ext in ("docx", "odt", "epub", "pptx", "odp"):
        check_zip(ctx.input)


def presentation(ctx: Context) -> None:
    _check(ctx)
    ctx.progress(0.1)
    _deliver(ctx, libreoffice(ctx, ctx.input, "pdf:impress_pdf_Export"))


def document(ctx: Context) -> None:
    _check(ctx)
    ctx.progress(0.1)
    source, ext, out = ctx.input, ctx.ext, ctx.output
    if ext in OFFICE and out in OFFICE | {"pdf"}:
        office = {"pdf": "pdf:writer_pdf_Export", "docx": "docx:MS Word 2007 XML", "odt": "odt:writer8",
                  "rtf": "rtf:Rich Text Format"}  # fmt: skip
        return _deliver(ctx, libreoffice(ctx, source, office[out]))
    if ext == "html" and out == "pdf" and not ctx.opts["toc"]:
        # Rendered directly, so that the page keeps its own styles.
        return render_pdf(ctx, decode(source), styled=False)
    if ext in ("rtf", "doc"):  # Pandoc cannot read DOC and loses the pictures of RTF
        source, ext = libreoffice(ctx, source, "odt:writer8"), "odt"
        ctx.progress(0.5)

    tree = read_tree(ctx, source, ext)
    ctx.progress(0.6)
    if out == "pdf":
        page = ctx.tmp / "page.html"
        write_tree(ctx, tree, "html5", page)
        return render_pdf(ctx, page.read_text("utf-8"), styled=True)
    if out == "rtf":  # LibreOffice writes pictures and tables into RTF better than Pandoc
        middle = ctx.tmp / "middle.docx"
        write_tree(ctx, tree, "docx", middle)
        return _deliver(ctx, libreoffice(ctx, middle, "rtf:Rich Text Format"))
    write_tree(ctx, tree, WRITERS.get(out, out), ctx.result())


def decode(path: Path) -> str:
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def text_to_html(text: str) -> str:
    """Plain text keeps its paragraphs and line breaks and is never read as Markdown."""
    paragraphs = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\f", "\n\n").strip())
    return "\n".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paragraphs if p.strip())


def read_tree(ctx: Context, source: Path, ext: str) -> dict:
    clean = ctx.tmp / f"source.{ext}"
    if ext in ("txt", "md", "html"):
        text = decode(source)
        clean.write_text(text_to_html(text) if ext == "txt" else text, "utf-8")
        source = clean
    out = ctx.tmp / "tree.json"
    ctx.run("pandoc", *LIMITS, "--sandbox", "-f", READERS.get(ext, "html"), "-t", "json", "-o", out, source)
    tree = json.loads(out.read_text("utf-8"))
    meta = {k: v for k, v in tree["meta"].items() if k in METADATA}
    cleaner = _Cleaner(source if ext in ("docx", "odt", "epub") else None)
    return {**tree, "meta": cleaner.clean(meta), "blocks": cleaner.clean(tree["blocks"])}


class _Cleaner:
    """Replaces pictures by embedded copies from the same document, or by their description."""

    def __init__(self, archive: Path | None):
        self.zip = zipfile.ZipFile(archive) if archive else None
        self.names = self.zip.namelist() if self.zip else []

    def clean(self, node):
        if isinstance(node, list):
            return [self.clean(n) for n in node]
        if not isinstance(node, dict):
            return node
        if node.get("t") == "Image":
            attr, alt, (url, title) = node["c"]
            url = self._embed(url)
            if not url:
                return {"t": "Span", "c": [["", [], []], self.clean(alt)]}
            return {"t": "Image", "c": [attr, self.clean(alt), [url, title]]}
        if node.get("t") in ("RawBlock", "RawInline"):
            if node["t"] == "RawBlock":
                return {"t": "Plain", "c": []}
            is_break = re.fullmatch(r"<br\s*/?>", node["c"][1].strip(), re.I)
            return {"t": "LineBreak"} if is_break else {"t": "Str", "c": ""}
        return {k: self.clean(v) for k, v in node.items()}

    def _embed(self, url: str) -> str | None:
        if re.match(r"data:image/[a-z0-9.+-]+[;,]", url, re.I):
            return url
        kind = IMAGE_TYPES.get(url.rpartition(".")[2].lower())
        path = url.lstrip("./")
        name = next((n for n in self.names if n == path or n.endswith("/" + path)), None) if path else None
        if not kind or not name:
            return None
        return f"data:{kind};base64,{base64.b64encode(self.zip.read(name)).decode()}"


def write_tree(ctx: Context, tree: dict, writer: str, target: Path) -> None:
    source = ctx.tmp / "clean.json"
    source.write_text(json.dumps(tree, ensure_ascii=False), "utf-8")
    args = ["-f", "json", "-t", writer, "--wrap=none", "-o", str(target)]
    if writer in ("html5", "epub", "docx", "odt"):
        args.append("--standalone")
        if "title" not in tree["meta"]:
            args += ["--metadata", f"{'pagetitle' if writer == 'html5' else 'title'}={ctx.stem[:200]}"]
        if ctx.opts.get("toc"):
            args.append("--toc")
    ctx.run("pandoc", *LIMITS, *args, source)


def render_pdf(ctx: Context, page: str, styled: bool) -> None:
    import weasyprint
    from weasyprint.urls import URLFetcher

    o = ctx.opts
    css = CSS.format(size=o["page_size"], margin=o["margin"])
    if styled:
        css += TEXT_CSS.format(font=o["font_size"])
    # Nothing outside the document itself may be loaded.
    fetcher = URLFetcher(allowed_protocols={"data"}, allow_redirects=False)
    document = weasyprint.HTML(string=page, url_fetcher=fetcher, base_url=None)
    document.write_pdf(ctx.result(), stylesheets=[weasyprint.CSS(string=css, url_fetcher=fetcher)])


def from_pdf(ctx: Context) -> None:
    from .pdf import open_pdf

    with open_pdf(ctx.input):
        pass  # checks password, damage and page count
    ctx.progress(0.1)
    out = ctx.output
    if out == "txt":
        layout = ["-layout"] if ctx.opts["keep_columns"] else []
        target = ctx.result()
        ctx.run("pdftotext", "-enc", "UTF-8", *layout, ctx.input, target)
        if not target.read_text("utf-8", errors="replace").strip():
            raise ConvertError(NO_TEXT)
    elif out == "html":
        ctx.run("pdftohtml", "-q", "-s", "-noframes", "-dataurls", "-enc", "UTF-8", ctx.input, ctx.result())
    elif ctx.opts["pdf_mode"] == "layout":
        _deliver(ctx, libreoffice(ctx, ctx.input, "docx:MS Word 2007 XML", "writer_pdf_import"))
    else:
        text = ctx.tmp / "text.txt"
        ctx.run("pdftotext", "-enc", "UTF-8", ctx.input, text)
        paragraphs = _reflow(text.read_text("utf-8", errors="replace"))
        if not paragraphs:
            raise ConvertError(NO_TEXT)
        blocks = [{"t": "Para", "c": [{"t": "Str", "c": p}]} for p in paragraphs]
        write_tree(ctx, {"pandoc-api-version": [1, 23, 1], "meta": {}, "blocks": blocks}, "docx", ctx.result())


NO_TEXT = "This PDF contains no text, so it is probably a scan. Use “Recognize text (OCR)” instead."


def _reflow(text: str) -> list[str]:
    """Join the lines of each paragraph and undo hyphenation at line ends."""
    result = []
    for block in re.split(r"\n\s*\n|\f", text):
        joined = re.sub(r"(?<=\w)-\n(?=[a-zäöü])", "", block.strip())
        joined = re.sub(r"\s+", " ", joined)
        if joined:
            result.append(joined)
    return result
