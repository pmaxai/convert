"""The complete service: real Redis, real worker, requests over HTTP."""

import io
import json
import os
import socket
import subprocess
import sys
import time
import zipfile

import httpx
import pytest
from conftest import BACKEND
from PIL import Image

from plainconvert.config import settings
from plainconvert.store import Store

WEB = {"X-Requested-With": "plainconvert"}
ALICE, BOB = {"X-API-Key": "a" * 32}, {"X-API-Key": "b" * 32}
LIMITS = {"MAX_FILE_MB": "2", "MAX_JOB_MB": "3", "MAX_FILES": "4", "IP_JOBS_PER_HOUR": "10", "IP_ACTIVE_JOBS": "2",
          "KEY_ACTIVE_JOBS": "50", "RESULT_TTL_SECONDS": "600", "JOB_TIMEOUT_SECONDS": "8"}  # fmt: skip


@pytest.fixture(scope="module")
def service():
    store = Store()
    try:
        store.redis.ping()
    except Exception:
        pytest.skip("needs Redis")
    store.redis.flushdb()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, **LIMITS, "PYTHONPATH": str(BACKEND)}
    uvicorn = ["uvicorn", "plainconvert.web:app", "--port", str(port), "--no-access-log",
               "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1"]  # fmt: skip
    web = subprocess.Popen([sys.executable, "-m", *uvicorn], env=env)
    worker = subprocess.Popen([sys.executable, "-m", "plainconvert.worker"], env=env)
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
    for _ in range(100):
        try:
            if client.get("/healthz").status_code == 200:
                break
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    client.worker = worker
    yield client
    for p in (web, worker):
        p.terminate()
        p.wait(15)


@pytest.fixture(autouse=True)
def clean():
    store = Store()
    yield
    for pattern in ("active:*", "hourly:*"):
        for key in store.redis.scan_iter(pattern):
            store.redis.delete(key)


def post(service, *files, converter="image", output="webp", options=None, headers=ALICE, base="/api/v1"):
    data = {"converter": converter, "output": output, "options": json.dumps(options or {})}
    return service.post(f"{base}/jobs", data=data, files=[("files", f) for f in files], headers=headers)


def wait(service, job, headers=ALICE, base="/api/v1", timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        state = service.get(f"{base}/jobs/{job}", headers=headers).json()
        if state["status"] in ("done", "failed"):
            return state
        time.sleep(0.1)
    raise AssertionError(state)


def png(size=(60, 40), color="red"):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def folder(job):
    return settings.jobs_dir / job


def gone(job):
    for _ in range(50):
        if not folder(job).exists():
            return True
        time.sleep(0.1)
    return False


def test_whole_life_of_a_file(service):
    r = post(service, ('grüße "1".png', png()), headers=WEB, base="/api/web")
    assert r.status_code == 202, r.text
    job = r.json()["id"]
    state = wait(service, job, headers={}, base="/api/web")
    assert state["status"] == "done"
    assert [x["name"] for x in state["results"]] == ["grüße _1_.webp"]
    assert 590 < state["expires_in"] <= 600
    # The upload is gone before the result is collected.
    assert [p.name for p in folder(job).rglob("*") if p.is_file()] == ["0"]
    r = service.get(f"/api/web/jobs/{job}/download")
    assert Image.open(io.BytesIO(r.content)).format == "WEBP"
    assert "gr%C3%BC%C3%9Fe" in r.headers["content-disposition"]
    assert r.headers["content-disposition"].startswith("attachment")
    assert gone(job)
    assert service.get(f"/api/web/jobs/{job}").status_code == 404
    assert service.get(f"/api/web/jobs/{job}/download").status_code == 404


def test_batch_with_a_broken_file(service):
    r = post(service, ("a.png", png()), ("b.png", b"broken"), ("A.png", png(color="blue")))
    job = r.json()["id"]
    state = wait(service, job)
    assert state["status"] == "done"
    assert [bool(f["error"]) for f in state["files"]] == [False, True, False]
    r = service.get(f"/api/v1/jobs/{job}/download", headers=ALICE)
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    assert z.namelist() == ["a.webp", "A (2).webp"]
    assert gone(job)


def test_single_results_are_deleted_one_by_one(service):
    job = post(service, ("a.png", png()), ("b.png", png())).json()["id"]
    wait(service, job)
    assert service.get(f"/api/v1/jobs/{job}/results/0", headers=ALICE).status_code == 200
    time.sleep(0.3)
    assert service.get(f"/api/v1/jobs/{job}/results/0", headers=ALICE).status_code == 404
    assert [r["index"] for r in service.get(f"/api/v1/jobs/{job}", headers=ALICE).json()["results"]] == [1]
    assert not (folder(job) / "out" / "0").exists()
    assert service.get(f"/api/v1/jobs/{job}/results/1", headers=ALICE).status_code == 200
    assert gone(job)


def test_interrupted_download_can_be_repeated(service):
    noise = Image.effect_noise((900, 900), 90).convert("RGB")
    buf = io.BytesIO()
    noise.save(buf, "JPEG", quality=90)
    job = post(service, ("n.jpg", buf.getvalue()), output="bmp", options={"resize": "percent", "percent": 400}).json()[
        "id"
    ]
    size = wait(service, job)["results"][0]["size"]
    assert size > 30_000_000
    with service.stream("GET", f"/api/v1/jobs/{job}/download", headers=ALICE) as r:
        next(r.iter_bytes(1000))
    time.sleep(1)
    r = service.get(f"/api/v1/jobs/{job}/download", headers=ALICE)
    assert len(r.content) == size
    assert gone(job)


def test_failed_job_leaves_nothing(service):
    job = post(service, ("b.png", b"broken")).json()["id"]
    state = wait(service, job)
    assert state["status"] == "failed" and "damaged" in state["error"]
    assert gone(job)


def test_delete_stops_a_running_conversion(service, samples):
    clip = (samples / "clip.mp4").read_bytes()
    job = post(service, ("c.mp4", clip), converter="video", output="webm", options={"quality": "high"}).json()["id"]
    while service.get(f"/api/v1/jobs/{job}", headers=ALICE).json()["status"] == "queued":
        time.sleep(0.05)
    assert service.delete(f"/api/v1/jobs/{job}", headers=ALICE).status_code == 204
    time.sleep(1.5)
    assert gone(job)
    assert subprocess.run(["pgrep", "-f", f"ffmpeg.*{job}"], capture_output=True).returncode == 1


def test_timeout(service, samples, tmp_path):
    long = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=1920x1080:r=60:d=600", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", long], check=True)  # fmt: skip
    job = post(service, ("l.mp4", long.read_bytes()), converter="video", output="webm").json()["id"]
    state = wait(service, job)
    assert state["status"] == "failed" and "longer than" in state["error"]
    assert gone(job)


def test_lost_worker(service):
    store = Store()
    job = store.admit("key:alice", 1000, 1000)
    store.update(job, status="running", files=[], beat=time.time() - 100)
    state = wait(service, job, timeout=25)
    assert "interrupted" in state["error"]


def test_expiry_and_unknown_folders(service):
    job = post(service, ("a.png", png())).json()["id"]
    wait(service, job)
    Store().update(job, expires=time.time() - 1)
    stray = folder("x" * 32)
    stray.mkdir()
    os.utime(stray, (0, 0))
    end = time.time() + 15
    while time.time() < end and (folder(job).exists() or stray.exists()):
        time.sleep(0.5)
    assert not folder(job).exists() and not stray.exists()


def test_access(service):
    assert post(service, ("a.png", png()), headers={}).status_code == 401
    assert post(service, ("a.png", png()), headers={"X-API-Key": "wrong"}).status_code == 401
    assert service.get("/api/v1/converters").status_code == 401
    assert post(service, ("a.png", png()), headers={}, base="/api/web").status_code == 403
    job = post(service, ("a.png", png())).json()["id"]
    wait(service, job)
    for headers, base in ((BOB, "/api/v1"), ({}, "/api/web")):
        assert service.get(f"{base}/jobs/{job}", headers=headers).status_code == 404
        assert service.get(f"{base}/jobs/{job}/download", headers=headers).status_code == 404
        assert service.delete(f"{base}/jobs/{job}", headers={**headers, **WEB}).status_code == 404
    service.delete(f"/api/v1/jobs/{job}", headers=ALICE)


def test_refusals_leave_nothing(service):
    before = set(settings.jobs_dir.iterdir())
    big = b"x" * (2 * 1024 * 1024 + 1)
    cases = [
        (413, dict(files=[("a.png", big)])),
        (413, dict(files=[("a.png", big[:-9])] * 2)),
        (413, dict(files=[("a.png", png())] * 5)),
        (422, dict(files=[("a.exe", png())])),
        (422, dict(files=[("a.png", b"")])),
        (422, dict(files=[("a.png", png())], converter="nope")),
        (422, dict(files=[("a.png", png())], output="../x")),
        (422, dict(files=[("a.png", png())], options={"quality": 500})),
        (422, dict(files=[("a.png", png())], options=[1])),
        (422, dict(files=[("a.pdf", png())], converter="pdf-merge", output="pdf")),
    ]
    for status, case in cases:
        r = post(service, *case.pop("files"), **case)
        assert r.status_code == status, r.text
        assert isinstance(r.json()["detail"], str)
    raw = {**ALICE, "Content-Type": "multipart/form-data; boundary=x"}
    for body in (b"", b"garbage", b'--x\r\nContent-Disposition: form-data; name="files"; filename="a.png"\r\n\r\nabc'):
        assert service.post("/api/v1/jobs", content=body, headers=raw).status_code in (400, 422)
    assert service.post("/api/v1/jobs", json={}, headers=ALICE).status_code == 415
    assert set(settings.jobs_dir.iterdir()) <= before


def test_limits_per_address(service, samples):
    def web(address, *file):
        return post(
            service, *(file or [("a.png", b"broken")]), headers={**WEB, "X-Forwarded-For": address}, base="/api/web"
        )

    codes = []
    for _ in range(12):
        r = web("203.0.113.5")
        codes.append(r.status_code)
        if r.status_code == 202:
            wait(service, r.json()["id"], headers={}, base="/api/web")
    assert codes == [202] * 10 + [429] * 2
    assert web("203.0.113.6").status_code == 202
    for i in range(10):
        r = web(f"2001:db8::{i + 1}")
        wait(service, r.json()["id"], headers={}, base="/api/web")
    assert web("2001:db8::ffff").status_code == 429  # same network
    # Nothing in Redis reveals an address.
    assert not [k for k in Store().redis.scan_iter("*203.0*")]


def test_active_limit(service, samples):
    clip = ("c.mp4", (samples / "clip.mp4").read_bytes())
    jobs = [post(service, clip, converter="video", output="webm", headers=WEB, base="/api/web") for _ in range(3)]
    assert [j.status_code for j in jobs] == [202, 202, 429]
    assert jobs[1].json()["status"] == "queued"
    for j in jobs[:2]:
        service.delete(f"/api/web/jobs/{j.json()['id']}", headers=WEB)


def test_path_in_file_name(service):
    job = post(service, ("../../etc/x\\..\\evil\u202egnp.png", png())).json()["id"]
    [result] = wait(service, job)["results"]
    assert result["name"] == "evil_gnp.webp"
    service.delete(f"/api/v1/jobs/{job}", headers=ALICE)


def test_reference(service):
    schema = service.get("/api/openapi.json").json()
    assert set(schema["paths"]) == {"/api/v1/converters", "/api/v1/jobs", "/api/v1/jobs/{job}",
                                    "/api/v1/jobs/{job}/download", "/api/v1/jobs/{job}/results/{index}"}  # fmt: skip
    assert "target_kb" in schema["info"]["description"]
    r = service.get("/api/docs")
    assert (
        "http" not in r.text.replace("https://YOUR_HOST", "")
        and "default-src 'none'" in r.headers["content-security-policy"]
    )
    assert service.get("/api/nothing").status_code == 404


def test_aborted_upload_leaves_nothing(service):
    before = set(settings.jobs_dir.iterdir())
    head = (
        "POST /api/v1/jobs HTTP/1.1\r\nHost: x\r\nX-API-Key: " + "a" * 32 + "\r\nContent-Length: 1000000\r\n"
        "Content-Type: multipart/form-data; boundary=x\r\n\r\n"
        '--x\r\nContent-Disposition: form-data; name="files"; filename="a.png"\r\n\r\n'
    )
    with socket.create_connection((service.base_url.host, service.base_url.port)) as s:
        s.sendall(head.encode() + bytes(50_000))
        time.sleep(0.5)
        assert len(set(settings.jobs_dir.iterdir()) - before) == 1
    time.sleep(1)
    assert set(settings.jobs_dir.iterdir()) <= before
    assert not Store().redis.zcard("active:key:alice")
