"""管理写操作的审计日志（P1-7）。

- 追加式 NDJSON，每行带 `seq` / `prev_hash` / `hash`，构成 SHA-256 哈希链；
- 任何一行被改/删/插入，`verify()` 都能定位到第一个断点；
- 只记录“谁在什么时间对哪个路径做了什么、结果如何”，**不记录请求体**
  （避免把密钥/用户输入写进日志）；
- 默认路径 `data/audit.ndjson`，多租户时跟随租户目录；
- 设置 `ST_AUDIT_HMAC_KEY` 后，hash 改为 HMAC-SHA256（本机 key 仍在，
  更强的不否认性需要把日志实时外送/WORM 存储，见 DEPLOY）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import threading
import time
import urllib.request
from pathlib import Path

from app.config import DB_PATH, STATE_DIR
from app import tenant

_LOCK = threading.Lock()
AUDIT_PATH = Path(os.environ.get("ST_AUDIT_LOG") or STATE_DIR / "audit.ndjson")
GENESIS = "0" * 64

# P1-7 外送：后台单 worker 保序 POST；失败不阻塞业务，只记指标。
_QUEUE: "queue.Queue[dict]" = queue.Queue(maxsize=1000)
_WORKER_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None


def _webhook_url() -> str:
    url = (os.environ.get("ST_AUDIT_WEBHOOK") or "").strip()
    return url if url.startswith(("http://", "https://")) else ""


def _post(entry: dict) -> None:
    from app import obs

    url = _webhook_url()
    body = json.dumps(entry, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "X-Audit-Seq": str(entry.get("seq")),
        "X-Audit-Hash": str(entry.get("hash")),
    })
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            if 200 <= resp.status < 300:
                obs.inc("researchscout_audit_webhook_sent_total")
                return
    except Exception:
        pass
    obs.inc("researchscout_audit_webhook_failures_total")


def _worker_loop() -> None:
    while True:
        entry = _QUEUE.get()
        try:
            if _webhook_url():
                _post(entry)
        finally:
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER
    if not _webhook_url():
        return
    with _WORKER_LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_worker_loop, name="audit-webhook", daemon=True)
            _WORKER.start()


def _enqueue(entry: dict) -> None:
    if not _webhook_url():
        return
    from app import obs

    try:
        _ensure_worker()
        _QUEUE.put_nowait(entry)
    except queue.Full:
        obs.inc("researchscout_audit_webhook_dropped_total")


def path() -> Path:
    return tenant.current_dir(AUDIT_PATH.parent) / AUDIT_PATH.name


def _digest(payload: dict) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    key = os.environ.get("ST_AUDIT_HMAC_KEY")
    if key:
        return hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()
    return hashlib.sha256(body.encode()).hexdigest()


def _last(path_obj: Path) -> tuple[int, str]:
    if not path_obj.exists():
        return 0, GENESIS
    last = ""
    with path_obj.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                last = line
    if not last:
        return 0, GENESIS
    try:
        obj = json.loads(last)
        return int(obj.get("seq") or 0), str(obj.get("hash") or GENESIS)
    except Exception:
        return 0, GENESIS


def record(action: str, *, actor: str = "", status: int = 0, request_id: str = "",
           extra: dict | None = None) -> dict | None:
    """追加一条；失败返回 None，绝不因审计失败影响业务。"""
    try:
        target = path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            seq, prev = _last(target)
            entry = {
                "ts": round(time.time(), 3),
                "seq": seq + 1,
                "actor": actor or "unknown",
                "action": action,
                "status": int(status),
                "request_id": request_id or "",
                "tenant": tenant.get_current() or "",
                "prev_hash": prev,
            }
            if extra:
                entry.update({k: v for k, v in extra.items() if v is not None})
            entry["hash"] = _digest(entry)
            with target.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            _enqueue(entry)
            return entry
    except Exception:
        return None


def flush(timeout: float = 5.0) -> bool:
    """等待外送队列清空（测试/停机前用）；超时返回 False。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _QUEUE.unfinished_tasks == 0:
            return True
        time.sleep(0.02)
    return _QUEUE.unfinished_tasks == 0


def read(limit: int = 50) -> list[dict]:
    target = path()
    if not target.exists():
        return []
    rows: list[dict] = []
    with target.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                rows.append({"error": "unparseable line"})
    return rows[-max(1, min(limit, 1000)):]


def verify() -> dict:
    """校验整条链；返回 {ok, entries, broken_at, reason}。"""
    target = path()
    if not target.exists():
        return {"ok": True, "entries": 0, "broken_at": None, "reason": ""}
    prev = GENESIS
    count = 0
    with target.open(encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                return {"ok": False, "entries": count, "broken_at": lineno, "reason": "unparseable"}
            count += 1
            claimed = obj.pop("hash", None)
            if obj.get("prev_hash") != prev:
                return {"ok": False, "entries": count, "broken_at": lineno, "reason": "prev_hash mismatch"}
            if obj.get("seq") != count:
                return {"ok": False, "entries": count, "broken_at": lineno, "reason": "seq gap"}
            if not claimed or not hmac.compare_digest(str(claimed), _digest(obj)):
                return {"ok": False, "entries": count, "broken_at": lineno, "reason": "hash mismatch"}
            prev = claimed
    return {"ok": True, "entries": count, "broken_at": None, "reason": ""}
