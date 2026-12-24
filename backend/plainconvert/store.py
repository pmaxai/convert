"""Job state in Redis and job files on disk.

Every change to a job goes through a script that refuses to touch a job that no longer exists.
Otherwise a late update could bring back a job that was deleted a moment before.
"""

import hashlib
import json
import secrets
import shutil
import time
from pathlib import Path

import redis

from .config import MB, settings

LOST_AFTER = 30  # seconds without a sign of life from the worker
KEY_TTL = 6 * 3600  # safety net, far longer than any job can live

UPDATE = """
local status = redis.call('HGET', KEYS[1], 'status')
if not status or (ARGV[1] ~= '' and status ~= ARGV[1]) then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 2))
return 1
"""
ADMIT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[1])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 'active' end
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[3]) then return 'hourly' end
if redis.call('INCR', KEYS[2]) == 1 then redis.call('EXPIRE', KEYS[2], 3600) end
redis.call('ZADD', KEYS[1], ARGV[1] + ARGV[5], ARGV[4])
redis.call('EXPIRE', KEYS[1], ARGV[5])
return 'ok'
"""


class Refused(Exception):
    """A limit was reached."""


class Store:
    def __init__(self):
        self.redis = redis.Redis.from_url(settings.redis_url, decode_responses=True, health_check_interval=30)
        self._update = self.redis.register_script(UPDATE)
        self._admit = self.redis.register_script(ADMIT)

    # --- who

    def anonymous_id(self, address: str) -> str:
        """A salted hash. The salt only exists in Redis' memory and is gone after a restart."""
        self.redis.set("salt", secrets.token_hex(16), nx=True)
        return "ip:" + hashlib.sha256((self.redis.get("salt") + address).encode()).hexdigest()[:24]

    # --- life of a job

    def admit(self, client: str, per_hour: int, active: int) -> str:
        """Check the limits and create the job, before anything is read from the network."""
        if self.redis.llen("queue:light") + self.redis.llen("queue:heavy") >= settings.max_queue:
            raise Refused("The queue is full at the moment. Try again in a few minutes.")
        job = secrets.token_urlsafe(24)
        lifetime = settings.upload_timeout + settings.job_timeout * 2
        verdict = self._admit(
            keys=[f"active:{client}", f"hourly:{client}"], args=[int(time.time()), active, per_hour, job, lifetime]
        )
        if verdict == "active":
            raise Refused("Your other conversions have to finish first.")
        if verdict == "hourly":
            raise Refused("You reached the limit of conversions per hour. Try again later.")
        self.redis.hset(f"job:{job}", mapping={"status": "uploading", "client": client, "created": time.time()})
        self.redis.expire(f"job:{job}", KEY_TTL)
        for part in ("in", "out"):
            (self.dir(job) / part).mkdir(parents=True)
        return job

    def dir(self, job: str) -> Path:
        return settings.jobs_dir / job

    def update(self, job: str, only_if: str = "", **fields) -> bool:
        flat = [x for k, v in fields.items() for x in (k, v if isinstance(v, (str, int, float)) else json.dumps(v))]
        return bool(self._update(keys=[f"job:{job}"], args=[only_if, *flat]))

    def get(self, job: str) -> dict | None:
        raw = self.redis.hgetall(f"job:{job}")
        if not raw:
            return None
        for key in ("options", "files", "results"):
            raw[key] = json.loads(raw.get(key) or "[]")
        for key in ("progress", "created", "expires", "beat"):
            raw[key] = float(raw.get(key) or 0)
        return raw

    def enqueue(self, job: str, converter: str, output: str, options: dict, files: list, heavy: bool) -> bool:
        ok = self.update(job, "uploading", status="queued", converter=converter, output=output,
                         options=options, files=files, heavy=int(heavy), progress=0)  # fmt: skip
        if ok:
            self.redis.rpush("queue:heavy" if heavy else "queue:light", job)
        return ok

    def position(self, job: str, heavy: bool) -> int:
        """How many jobs of the same kind come first."""
        return self.redis.lpos("queue:heavy" if heavy else "queue:light", job) or 0

    def release(self, job: str, client: str) -> None:
        self.redis.zrem(f"active:{client}", job)

    def finish(self, job: str, client: str, **fields) -> None:
        self.update(job, "running", expires=time.time() + settings.result_ttl, **fields)
        self.release(job, client)

    def delete(self, job: str) -> None:
        """Remove every trace. A running conversion notices and stops."""
        client = self.redis.hget(f"job:{job}", "client")
        self.redis.delete(f"job:{job}")
        for queue in ("queue:light", "queue:heavy"):
            self.redis.lrem(queue, 0, job)
        if client:
            self.release(job, client)
        shutil.rmtree(self.dir(job), ignore_errors=True)

    # --- clean-up

    def used_mb(self) -> float:
        return folder_size(settings.jobs_dir) / MB

    def sweep(self) -> None:
        """Delete expired results, fail jobs of a dead worker and remove folders nobody knows."""
        now = time.time()
        for key in self.redis.scan_iter("job:*", count=200):
            job = key.partition(":")[2]
            data = self.get(job)
            if not data:
                continue
            if data["expires"] and data["expires"] < now:
                self.delete(job)
            elif data["status"] == "running" and data["beat"] < now - LOST_AFTER:
                shutil.rmtree(self.dir(job), ignore_errors=True)
                self.finish(job, data["client"], status="failed", error="The conversion was interrupted. Try again.")
            elif data["status"] == "uploading" and data["created"] < now - settings.upload_timeout - 60:
                self.delete(job)
        if settings.jobs_dir.is_dir():
            for folder in settings.jobs_dir.iterdir():
                try:
                    recent = folder.stat().st_mtime > now - 60
                except FileNotFoundError:
                    continue
                if not recent and not self.redis.exists(f"job:{folder.name}"):
                    shutil.rmtree(folder, ignore_errors=True)


def folder_size(folder: Path) -> int:
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:  # deleted meanwhile
            continue
    return total
