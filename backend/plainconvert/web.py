"""The HTTP side: website endpoints, public API, downloads and the static interface."""

import asyncio
import hmac
import ipaddress
import json
import logging
import re
import shutil
import time
import zipfile
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from urllib.parse import quote

import redis
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Security
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.security import APIKeyHeader
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import __version__
from .config import MB, settings
from .registry import ALIASES, BY_ID, CONVERTERS, OptionError, extension
from .store import Refused, Store
from .uploads import UploadError, receive

log = logging.getLogger("web")
store = Store()


async def _sweep_forever():
    while True:
        try:
            await run_in_threadpool(store.sweep)
        except Exception as e:
            log.warning("clean-up: %s", type(e).__name__)
        await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    task = asyncio.create_task(_sweep_forever())
    yield
    task.cancel()


app = FastAPI(
    title="Plainconvert", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
)

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
}


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    if request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(redis.RedisError)
async def redis_down(*_):
    return JSONResponse({"detail": "The service is starting or unavailable. Try again shortly."}, 503)


# --- who is asking


class Client:
    def __init__(self, id: str, per_hour: int, active: int):
        self.id, self.per_hour, self.active = id, per_hour, active


def website(request: Request) -> Client:
    # Browsers do not let other websites set this header, so they cannot use their visitors as clients.
    if request.method not in ("GET", "HEAD") and request.headers.get("x-requested-with") != "plainconvert":
        raise HTTPException(403, "This address is only for the website. Use /api/v1 with an API key.")
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
        address = getattr(address, "ipv4_mapped", None) or address
        if address.version == 6:  # one connection usually owns a whole /64
            address = ipaddress.ip_network((address, 64), strict=False).network_address
    except ValueError:
        address = "unknown"
    return Client(store.anonymous_id(str(address)), settings.ip_jobs_per_hour, settings.ip_active_jobs)


api_key = APIKeyHeader(name="X-API-Key", auto_error=False, description="A key from the operator of this service.")


def key_holder(key: str | None = Security(api_key)) -> Client:
    match = None
    for name, secret in settings.api_keys.items():  # always compares with every key
        if hmac.compare_digest(secret.encode(), (key or "").encode()):
            match = name
    if not match:
        raise HTTPException(401, "A valid API key is required in the X-API-Key header.")
    return Client(f"key:{match}", settings.key_jobs_per_hour, settings.key_active_jobs)


# --- jobs


def clean_name(name: str) -> str:
    """The file name without folders or characters that some system refuses."""
    name = re.split(r"[/\\]", name)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*\u202a-\u202e\u2066-\u2069]', "_", name).strip(". ")
    stem, dot, ext = name.rpartition(".")
    return f"{(stem or 'file')[:150]}.{ext[:10]}" if dot else (name[:150] or "file")


def public(job: str, data: dict) -> dict:
    d = {
        "id": job, "status": data["status"], "progress": data["progress"],
        "converter": data.get("converter"), "output": data.get("output"),
        "files": [{"name": f["name"], "error": f.get("error")} for f in data["files"]],
        "results": [{"index": i, **r} for i, r in enumerate(data["results"]) if not r.get("gone")],
        "error": data.get("error"),
    }  # fmt: skip
    if data["status"] == "queued":
        d["queue_position"] = store.position(job, data["heavy"] == "1")
    if data["expires"]:
        d["expires_in"] = max(0, round(data["expires"] - time.time()))
    if data["status"] != "done":
        d["results"] = []
    return d


def disposition(name: str) -> str:
    ascii_name = re.sub(r'[^\x20-\x7e]|["\\%]', "_", name)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


class _Pipe:
    """Lets zipfile write into a stream."""

    def __init__(self):
        self.parts = []
        self.position = 0

    def write(self, data) -> int:
        self.parts.append(bytes(data))
        self.position += len(data)
        return len(data)

    def tell(self) -> int:
        return self.position

    def flush(self) -> None: ...

    def take(self) -> bytes:
        data, self.parts = b"".join(self.parts), []
        return data


def unique_names(names: list[str]) -> list[str]:
    seen, result = set(), []
    for name in names:
        stem, dot, ext = name.rpartition(".")
        candidate, n = name, 2
        while candidate.lower() in seen:
            candidate, n = f"{stem} ({n}){dot}{ext}", n + 1
        seen.add(candidate.lower())
        result.append(candidate)
    return result


def read_file(path):
    with open(path, "rb") as f:
        while chunk := f.read(256 * 1024):
            yield chunk


def read_zip(folder, results: list[dict]):
    pipe = _Pipe()
    names = unique_names([r["name"] for r in results])
    with zipfile.ZipFile(pipe, "w", zipfile.ZIP_STORED) as z:
        for r, name in zip(results, names, strict=True):
            info = zipfile.ZipInfo(name, time.localtime()[:6])
            with z.open(info, "w", force_zip64=r["size"] > 2**31) as entry:
                for chunk in read_file(folder / str(r["index"])):
                    entry.write(chunk)
                    yield pipe.take()
    yield pipe.take()


def send(job: str, chunks, name: str, size: int | None, after: Callable[[], None]) -> StreamingResponse:
    """Stream a result and call `after` only if all of it was sent."""

    async def body():
        complete = False
        # A slow download must not be cut off by the clean-up.
        await run_in_threadpool(store.update, job, "done", expires=time.time() + 3600)
        try:
            while (chunk := await run_in_threadpool(next, chunks, None)) is not None:
                if chunk:
                    yield chunk
            complete = True
        finally:
            chunks.close()
            if complete:
                after()
            else:
                store.update(job, "done", expires=time.time() + settings.result_ttl)

    head = {"Content-Disposition": disposition(name)}
    if size is not None:
        head["Content-Length"] = str(size)
    return StreamingResponse(body(), media_type="application/octet-stream", headers=head)


def delete_result(job: str, index: int) -> None:
    data = store.get(job)
    if not data:
        return
    data["results"][index]["gone"] = True
    if all(r.get("gone") for r in data["results"]):
        store.delete(job)
    else:
        (store.dir(job) / "out" / str(index)).unlink(missing_ok=True)
        store.update(job, "done", results=data["results"], expires=time.time() + settings.result_ttl)


UPLOAD_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["converter", "output", "files"],
                    "properties": {
                        "converter": {"type": "string", "enum": [c.id for c in CONVERTERS]},
                        "output": {"type": "string", "description": "Target format, for example `webp`"},
                        "options": {
                            "type": "string", "default": "{}",
                            "description": 'Options as a JSON object, for example `{"quality": 70}`',
                        },
                        "files": {"type": "array", "items": {"type": "string", "format": "binary"}},
                    },
                }
            }
        },
    }
}  # fmt: skip


def job_routes(who: Callable[..., Client]) -> APIRouter:
    """The same endpoints serve the website and the public API; only the access rules differ."""
    router = APIRouter()

    def find(job: str, client: Client = Depends(who)) -> tuple[str, dict]:
        data = store.get(job) if re.fullmatch(r"[\w-]{32}", job) else None
        # The random job id is the website's permission. Its address may change between requests.
        same = data and (data["client"] == client.id or (client.id[:3] == data["client"][:3] == "ip:"))
        if not same:
            raise HTTPException(404, "This conversion does not exist, or was already downloaded or deleted.")
        return job, data

    @router.get("/converters", summary="List converters, formats and options")
    def converters(_: Client = Depends(who)) -> dict:
        return {
            "converters": [c.public() for c in CONVERTERS],
            "aliases": ALIASES,
            "limits": {
                "file_mb": settings.max_file_mb, "job_mb": settings.max_job_mb, "files": settings.max_files,
                "result_minutes": round(settings.result_ttl / 60, 1),
            },
        }  # fmt: skip

    @router.post("/jobs", status_code=202, summary="Upload files and start converting", openapi_extra=UPLOAD_SCHEMA)
    async def create(request: Request, client: Client = Depends(who)) -> dict:
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > (settings.max_job_mb + 1) * MB:
            raise HTTPException(413, f"All files together can have at most {settings.max_job_mb} MB.")
        used = await run_in_threadpool(store.used_mb)
        free = shutil.disk_usage(settings.jobs_dir).free / MB
        if used + settings.max_job_mb > settings.max_storage_mb or free < settings.max_job_mb * 2:
            raise HTTPException(503, "The server is busy. Try again in a few minutes.")
        try:
            job = await run_in_threadpool(store.admit, client.id, client.per_hour, client.active)
        except Refused as e:
            raise HTTPException(429, str(e)) from None
        try:
            fields, files = await receive(request, store.dir(job) / "in")
            await run_in_threadpool(_start, job, fields, files)
        except BaseException as e:
            await asyncio.shield(run_in_threadpool(store.delete, job))
            if isinstance(e, UploadError):
                raise HTTPException(e.status, str(e)) from None
            if isinstance(e, OptionError):
                raise HTTPException(422, str(e)) from None
            if isinstance(e, ClientDisconnect):
                return Response(status_code=400)
            raise
        data = store.get(job)
        if not data:
            raise HTTPException(404, "This conversion was deleted.")
        return public(job, data)

    @router.get("/jobs/{job}", summary="Get the state of a conversion")
    def state(found: tuple = Depends(find)) -> dict:
        return public(*found)

    @router.delete("/jobs/{job}", status_code=204, summary="Cancel and delete everything now")
    def delete(found: tuple = Depends(find)) -> None:
        store.delete(found[0])

    def finished(found: tuple) -> list[dict]:
        if found[1]["status"] != "done":
            raise HTTPException(409, "This conversion is not finished.")
        return public(*found)["results"]

    @router.get("/jobs/{job}/download", summary="Download the result, or all results as ZIP, and delete them",
                response_class=StreamingResponse)  # fmt: skip
    def download(found: tuple = Depends(find)):
        job, results = found[0], finished(found)
        if len(results) == 1:
            return result(results[0]["index"], found)
        return send(job, read_zip(store.dir(job) / "out", results), "converted.zip", None, lambda: store.delete(job))

    @router.get("/jobs/{job}/results/{index}", summary="Download one result and delete it",
                response_class=StreamingResponse)  # fmt: skip
    def result(index: int, found: tuple = Depends(find)):
        job = found[0]
        entry = next((r for r in finished(found) if r["index"] == index), None)
        path = store.dir(job) / "out" / str(index)
        if not entry or not path.is_file():
            raise HTTPException(404, "This result was already downloaded or deleted.")
        return send(job, read_file(path), entry["name"], entry["size"], lambda: delete_result(job, index))

    return router


def _start(job: str, fields: dict[str, str], files: list[dict]) -> None:
    """Validate a complete upload and put it into the queue."""
    converter = BY_ID.get(fields.get("converter", ""))
    if not converter:
        raise OptionError("Unknown converter")
    if not files:
        raise OptionError("Choose at least one file")
    try:
        raw = json.loads(fields.get("options") or "{}")
    except (ValueError, RecursionError):
        raise OptionError("The options are not valid JSON") from None
    if not isinstance(raw, dict):
        raise OptionError("The options have to be a JSON object")
    exts = [extension(f["name"]) for f in files]
    output = fields.get("output", "")
    options = converter.validate(exts, output, raw)
    if any(not f["size"] for f in files):
        raise OptionError("One of the files is empty")
    folder = store.dir(job) / "in"
    entries = []
    for i, (f, ext) in enumerate(zip(files, exts, strict=True)):
        (folder / str(i)).rename(folder / f"{i}.{ext}")
        entries.append({"name": clean_name(f["name"]), "ext": ext, "size": f["size"]})
    if not store.enqueue(job, converter.id, output, options, entries, converter.heavy):
        raise UploadError("This conversion was cancelled.", 409)


app.include_router(job_routes(website), prefix="/api/web")
app.include_router(job_routes(key_holder), prefix="/api/v1", tags=["API"])


# --- API reference


def _reference() -> str:
    text = [
        "Convert files from scripts. Every request needs your key in the `X-API-Key` header.\n",
        "1. `POST /api/v1/jobs` uploads the files and returns an `id`.",
        "2. `GET /api/v1/jobs/{id}` tells the `status`: `queued`, `running`, `done` or `failed`.",
        "3. `GET /api/v1/jobs/{id}/download` returns the result.\n",
        f"**Results are deleted once downloaded**, or after {settings.result_ttl / 60:g} minutes.\n",
        "```sh",
        "curl -H 'X-API-Key: YOUR_KEY' -F converter=image -F output=webp \\",
        "  -F 'options={\"quality\": 70}' -F files=@photo.jpg https://YOUR_HOST/api/v1/jobs",
        "```\n## Converters",
    ]
    for c in CONVERTERS:
        text += [f"\n### {c.name}: `{c.id}`\n", c.description + "\n",
                 f"- From: {', '.join(c.inputs)}\n- To: {', '.join(c.outputs)}\n"]  # fmt: skip
        if c.options:
            text += ["| Option | Meaning | Values | Default |", "|---|---|---|---|"]
        for o in c.options:
            if o.choices:
                values = ", ".join(f"`{v}`" for v, _ in o.choices)
            elif o.min is not None:
                values = f"{o.min:g} to {o.max:g} {o.unit}"
            else:
                values = {"bool": "`true`, `false`", "color": "like `#ffffff`", "time": "like `1:30`"}.get(
                    o.type, "like `1-3,5`"
                )
            only = f" (only for {', '.join(sorted(o.outputs))})" if o.outputs else ""
            default = "" if o.default is None else f"`{json.dumps(o.default)}`"
            text.append(f"| `{o.key}` | {o.label}{only} | {values} | {default} |")
    return "\n".join(text)


@app.get("/api/openapi.json", include_in_schema=False)
def openapi() -> dict:
    routes = [r for r in app.routes if getattr(r, "path", "").startswith("/api/v1")] or app.routes
    schema = get_openapi(title="Plainconvert API", version=__version__, description=_reference(), routes=routes)
    schema["paths"] = {p: v for p, v in schema["paths"].items() if p.startswith("/api/v1")}
    return schema


@app.get("/api/docs", include_in_schema=False)
def docs() -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Plainconvert API</title>'
        '<meta name="viewport" content="width=device-width"><link rel="icon" href="/icon.svg">'
        '<link rel="stylesheet" href="/swagger/swagger-ui.css"><div id="ui"></div>'
        '<script src="/swagger/swagger-ui-bundle.js"></script><script src="/swagger/start.js"></script></html>'
    )


@app.get("/healthz", include_in_schema=False)
def health() -> dict:
    if not store.redis.exists("worker:alive"):
        raise HTTPException(503, "The worker is not running.")
    return {"status": "ok"}


@app.get("/livez", include_in_schema=False)
def live() -> dict:
    return {"status": "ok"}


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
def unknown(path: str):
    raise HTTPException(404, "There is nothing at this address.")


with suppress(RuntimeError):  # the interface is not built in some tests
    app.mount("/", StaticFiles(directory=settings.static_dir, html=True))
