"""Takes jobs from the queue and converts their files, each in a process of its own."""

import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import redis

from .config import MB, settings
from .registry import BY_ID
from .store import Store, folder_size

log = logging.getLogger("worker")
stopping = threading.Event()


class Stopped(Exception):
    """The job was deleted or the worker is shutting down."""


def convert(task: dict, folder: Path, deadline: float, on_tick) -> dict:
    """Run one conversion under supervision. Returns {"results": ...} or {"error": ...}."""
    # Nothing of the worker's own environment, such as the Redis address, reaches the tools.
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
        "HOME": task["tmp"], "TMPDIR": task["tmp"], "DATA_DIR": str(settings.data_dir),
        "PYTHONDONTWRITEBYTECODE": "1", "OMP_THREAD_LIMIT": "2",
        **{k: os.environ[k] for k in ("DEBUG", "MAX_MEGAPIXELS", "MAX_PDF_PAGES", "MAX_VIDEO_HEIGHT", "PYTHONPATH")
           if k in os.environ},
    }  # fmt: skip
    process = subprocess.Popen(
        [sys.executable, "-m", "plainconvert.runner"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, env=env, start_new_session=True,
    )  # fmt: skip
    state = {"progress": 0.0}

    def read():
        for line in process.stdout:
            try:
                state.update(json.loads(line))
            except ValueError:
                continue

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        try:
            process.stdin.write(json.dumps(task))
            process.stdin.close()
        except BrokenPipeError:
            pass
        while True:
            try:
                process.wait(0.5)
                break
            except subprocess.TimeoutExpired:
                pass
            on_tick(state["progress"])
            if time.time() > deadline:
                minutes = settings.job_timeout / 60
                return {"error": f"This took longer than the allowed {minutes:g} minutes."}
            if folder_size(folder) > (settings.max_output_mb + settings.max_job_mb) * MB:
                return {"error": "The result is larger than allowed."}
        reader.join(5)
    finally:
        # The whole group, because tools may have left children behind.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
    if "results" in state or "error" in state:
        return {k: state[k] for k in ("results", "error") if k in state}
    log.warning("runner ended with %s", process.returncode)
    if process.returncode == -signal.SIGKILL:
        return {"error": "This file needs more memory than is available."}
    return {"error": "The conversion failed unexpectedly."}


def run_job(store: Store, job: str) -> None:
    if not store.update(job, "queued", status="running", beat=time.time()):
        return  # deleted while it was waiting
    data = store.get(job)
    if not data:
        return
    converter, files = BY_ID[data["converter"]], data["files"]
    folder, started = store.dir(job), time.time()
    deadline = started + settings.job_timeout
    groups = [list(range(len(files)))] if converter.combine else [[i] for i in range(len(files))]
    results = []
    for number, group in enumerate(groups):
        tmp, out = folder / "tmp", folder / f"new-{number}"
        for d in (tmp, out):
            d.mkdir()

        def tick(progress: float, number=number) -> None:
            overall = (number + min(progress, 1)) / len(groups)
            if stopping.is_set() or not store.update(job, "running", beat=time.time(), progress=round(overall, 3)):
                raise Stopped

        tick(0)
        inputs = [folder / "in" / f"{i}.{files[i]['ext']}" for i in group]
        task = {
            "converter": converter.id, "output": data["output"], "options": data["options"], "out_dir": str(out),
            "tmp": str(tmp), "inputs": [(str(p), files[i]["name"]) for p, i in zip(inputs, group, strict=True)],
        }  # fmt: skip
        try:
            outcome = convert(task, folder, deadline, tick)
        finally:
            for path in inputs:
                path.unlink(missing_ok=True)
            shutil.rmtree(tmp, ignore_errors=True)
        for stored, name in outcome.get("results", []):
            source = out / stored
            if source.is_file() and source.stat().st_size:
                index = len(results)
                source.replace(folder / "out" / str(index))
                size = (folder / "out" / str(index)).stat().st_size
                results.append({"name": name, "size": size, "file": group[0]})
            else:
                outcome = {"error": "The conversion produced no result."}
        shutil.rmtree(out, ignore_errors=True)
        for i in group:
            files[i]["error" if "error" in outcome else "done"] = outcome.get("error", True)
        store.update(job, "running", files=files, results=results)

    errors = [f["error"] for f in files if "error" in f]
    if results:
        store.finish(job, data["client"], status="done", progress=1)
    else:
        store.finish(job, data["client"], status="failed", error=errors[0])
        shutil.rmtree(folder, ignore_errors=True)
    log.info("%s to %s: %d files, %d failed, %.1f s", converter.id, data["output"], len(files), len(errors),
             time.time() - started)  # fmt: skip


def slot(store: Store, queues: list[str]) -> None:
    while not stopping.is_set():
        job = None
        try:
            item = store.redis.blpop(queues, timeout=2)
            if item:
                job = item[1]
                run_job(store, job)
        except Stopped:
            shutil.rmtree(store.dir(job), ignore_errors=True)  # the sweep reports it if it still exists
        except redis.RedisError as e:
            log.warning("Redis: %s", type(e).__name__)
            stopping.wait(2)
        except Exception as e:
            log.exception("job failed: %s", type(e).__name__)
            if job and (data := store.get(job)):
                store.finish(job, data["client"], status="failed", error="The conversion failed unexpectedly.")
                shutil.rmtree(store.dir(job), ignore_errors=True)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.set())
    store = Store()
    threads = []
    for i in range(settings.worker_slots):
        # Slots that may take heavy jobs prefer them, the others keep small jobs moving.
        queues = ["queue:heavy", "queue:light"] if i < settings.heavy_slots else ["queue:light"]
        threads.append(threading.Thread(target=slot, args=(store, queues)))
        threads[-1].start()
    log.info("ready with %d slots, %d for heavy jobs", settings.worker_slots, settings.heavy_slots)
    while not stopping.wait(5):
        if not all(t.is_alive() for t in threads):
            log.error("a slot died")
            stopping.set()
            break
        try:
            store.redis.set("worker:alive", int(time.time()), ex=20)
        except redis.RedisError:
            continue
    for t in threads:
        t.join(8)


if __name__ == "__main__":
    main()
