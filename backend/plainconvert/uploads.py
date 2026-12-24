"""Reads multipart uploads straight to disk, stopping as soon as a limit is exceeded."""

import asyncio
import time
from pathlib import Path

from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import Request

from .config import MB, settings

IDLE_SECONDS = 60
MAX_FIELD = 64 * 1024


class UploadError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class _Receiver:
    def __init__(self, folder: Path):
        self.folder = folder
        self.fields: dict[str, bytearray] = {}
        self.files: list[dict] = []
        self.headers: dict[bytes, bytes] = {}
        self.name = self.value = b""
        self.target = None  # open file, bytearray or None
        self.total = 0

    def callbacks(self) -> dict:
        names = (
            "part_begin",
            "header_field",
            "header_value",
            "header_end",
            "headers_finished",
            "part_data",
            "part_end",
        )
        return {f"on_{n}": getattr(self, n) for n in names}

    def part_begin(self):
        self.headers, self.name, self.value = {}, b"", b""

    def header_field(self, data, start, end):
        self.name += data[start:end]
        self._limit_header()

    def header_value(self, data, start, end):
        self.value += data[start:end]
        self._limit_header()

    def _limit_header(self):
        if len(self.name) + len(self.value) > 8192 or len(self.headers) > 16:
            raise UploadError("The upload is malformed.")

    def header_end(self):
        self.headers[self.name.lower()] = self.value
        self.name = self.value = b""

    def headers_finished(self):
        _, options = parse_options_header(self.headers.get(b"content-disposition", b""))
        field = options.get(b"name", b"").decode("utf-8", "replace")
        if b"filename" in options:
            if field != "files":
                raise UploadError("Files have to be sent in the field “files”.")
            if len(self.files) >= settings.max_files:
                raise UploadError(f"At most {settings.max_files} files can be converted at once.", 413)
            name = options[b"filename"].decode("utf-8", "replace")
            # Browsers escape these characters, and only these, in file names.
            for code, char in (("%22", '"'), ("%0D", ""), ("%0A", "")):
                name = name.replace(code, char)
            self.files.append({"name": name, "size": 0})
            self.target = open(self.folder / str(len(self.files) - 1), "wb")  # noqa: SIM115
        elif len(self.fields) >= 10:
            raise UploadError("The upload has too many fields.")
        else:
            self.target = self.fields.setdefault(field, bytearray())

    def part_data(self, data, start, end):
        if isinstance(self.target, bytearray):
            self.target += data[start:end]
            if len(self.target) > MAX_FIELD:
                raise UploadError("A form field is too long.", 413)
            return
        size = end - start
        self.files[-1]["size"] += size
        self.total += size
        if self.files[-1]["size"] > settings.max_file_mb * MB:
            raise UploadError(f"Files can have at most {settings.max_file_mb} MB.", 413)
        if self.total > settings.max_job_mb * MB:
            raise UploadError(f"All files together can have at most {settings.max_job_mb} MB.", 413)
        self.target.write(data[start:end])

    def part_end(self):
        self.close()

    def close(self):
        if self.target is not None and not isinstance(self.target, bytearray):
            self.target.close()
        self.target = None


async def receive(request: Request, folder: Path) -> tuple[dict[str, str], list[dict]]:
    kind, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary or len(boundary) > 200:
        raise UploadError("Send the files as multipart/form-data.", 415)
    receiver = _Receiver(folder)
    parser = MultipartParser(boundary, receiver.callbacks())
    deadline = time.monotonic() + settings.upload_timeout
    stream = request.stream().__aiter__()
    finished = False
    try:
        while True:
            wait = min(IDLE_SECONDS, deadline - time.monotonic())
            try:
                chunk = await asyncio.wait_for(anext(stream), max(wait, 0.01))
            except StopAsyncIteration:
                break
            except TimeoutError:
                raise UploadError("The upload took too long.", 408) from None
            if chunk:
                parser.write(chunk)
        parser.finalize()
        finished = receiver.target is None
    except UploadError:
        raise
    except ValueError:  # python_multipart's parse errors
        raise UploadError("The upload is malformed.") from None
    finally:
        receiver.close()
    if not finished:
        raise UploadError("The upload is incomplete.")
    return {k: v.decode("utf-8", "replace") for k, v in receiver.fields.items()}, receiver.files
