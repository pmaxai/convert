"""Converts one file in its own process, so that it can be killed without consequences.

Reads the task as JSON from standard input and writes one JSON object per line to standard output:
{"progress": 0.5}, then either {"results": [...]} or {"error": "..."}.
"""

import importlib
import json
import os
import sys
import time
import traceback
from pathlib import Path


def main() -> None:
    # Tools and libraries must not be able to write into the protocol.
    channel = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    try:  # if memory runs out, this process should go rather than the worker
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass

    task = json.load(sys.stdin)
    from .converters.common import DAMAGED, Context, ConvertError
    from .registry import BY_ID

    last = 0.0

    def progress(p: float) -> None:
        nonlocal last
        if time.monotonic() - last > 0.3:
            last = time.monotonic()
            channel.write(json.dumps({"progress": p}) + "\n")

    ctx = Context(
        inputs=[(Path(p), name) for p, name in task["inputs"]], output=task["output"],
        opts=task["options"], out_dir=Path(task["out_dir"]), tmp=Path(task["tmp"]), on_progress=progress,
    )  # fmt: skip
    try:
        module, _, function = BY_ID[task["converter"]].run.partition(":")
        getattr(importlib.import_module(f"plainconvert.converters.{module}"), function)(ctx)
        channel.write(json.dumps({"results": ctx.results}) + "\n")
    except ConvertError as e:
        channel.write(json.dumps({"error": str(e)}) + "\n")
    except MemoryError:
        channel.write(json.dumps({"error": "This file needs more memory than is available."}) + "\n")
    except Exception as e:
        # The message may quote the document, so only the place is logged.
        where = traceback.extract_tb(e.__traceback__)[-1]
        print(f"{type(e).__name__} in {where.filename}:{where.lineno}", file=sys.stderr)
        if os.environ.get("DEBUG"):
            traceback.print_exc()
        channel.write(json.dumps({"error": DAMAGED}) + "\n")


if __name__ == "__main__":
    main()
