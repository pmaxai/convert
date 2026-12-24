"""What every converter implementation gets to work with."""

import os
import signal
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

DAMAGED = "This file could not be converted. It may be damaged, or not be what its name says."


class ConvertError(Exception):
    """A failure whose message is written for the person who uploaded the file."""


@dataclass
class Context:
    inputs: list[tuple[Path, str]]  # stored file and the name it was uploaded with
    output: str
    opts: dict
    out_dir: Path
    tmp: Path
    on_progress: Callable[[float], None] = lambda _: None
    results: list[tuple[str, str]] = field(default_factory=list)  # stored name, download name

    @property
    def input(self) -> Path:
        return self.inputs[0][0]

    @property
    def ext(self) -> str:
        return self.input.suffix[1:]

    @property
    def stem(self) -> str:
        name = self.inputs[0][1]
        return name.rpartition(".")[0] or name

    def progress(self, done: float, total: float = 1) -> None:
        self.on_progress(max(0.0, min(1.0, done / total if total else 0)))

    def result(self, name: str | None = None) -> Path:
        """Register a result under a download name and return the path to write it to."""
        name = name or f"{self.stem}.{self.output}"
        stored = f"{len(self.results)}.{name.rpartition('.')[2]}"
        self.results.append((stored, name))
        return self.out_dir / stored

    def run(self, *cmd: str | Path, on_line: Callable[[str], None] | None = None,
            cwd: Path | None = None, message: str = DAMAGED) -> str:  # fmt: skip
        """Run a tool without a shell; its output is only logged when DEBUG is set."""
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                [str(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=err, cwd=cwd or self.tmp, text=True, errors="replace",
            )  # fmt: skip
            out = []
            for line in proc.stdout:
                on_line(line) if on_line else out.append(line)
            code = proc.wait()
            if code:
                tail = ""
                if os.environ.get("DEBUG"):
                    err.seek(0)
                    tail = ": " + err.read()[-2000:].decode(errors="replace")
                print(f"{Path(cmd[0]).name} exited with {code}{tail}", file=sys.stderr)
                if code == -signal.SIGKILL:
                    raise ConvertError("This file needs more memory than is available.")
                raise ConvertError(message)
        return "".join(out)


def check_zip(path: Path, limit_mb: int = 500) -> None:
    """Refuse office files and e-books that would unpack to an absurd size."""
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ConvertError(DAMAGED) from None
    if len(infos) > 20000 or sum(i.file_size for i in infos) > limit_mb * 1024 * 1024:
        raise ConvertError("This file unpacks to more data than is allowed.")


def parse_ranges(text: str | None, count: int) -> list[list[int]]:
    """Turn "1-3,5,8-" into zero-based page lists, one per part."""
    if not text:
        return [list(range(count))]
    parts = []
    for part in text.split(","):
        first, dash, last = part.partition("-")
        a = int(first)
        b = (int(last) if last else count) if dash else a
        if not 1 <= a <= b:
            raise ConvertError(f"The page range {part} is not valid.")
        if b > count:
            raise ConvertError(f"The page range {part} is outside this PDF, which has {count} pages.")
        parts.append(list(range(a - 1, b)))
    return parts
