"""测试全局配置：把演示库**复制到临时文件**再用。

为什么：很多用例会写库（问答缓存 kv、反馈表、扩充日志），如果直接指向
`data/snapshot/demo.db`，每跑一次测试 `git status` 就会多出一个修改——
学习/提交时很烦，也容易把测试数据误提交。

显式 ST_DB 仅接受仓库外的路径；默认复制到每进程独立的临时目录。
准备失败直接终止测试，禁止回落到仓库内数据库。
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "data" / "snapshot" / "demo.db"


def _prepare_db() -> None:
    configured = os.environ.get("ST_DB")
    if configured:
        try:
            target = Path(configured).resolve()
        except (OSError, ValueError):
            pytest.exit("Invalid ST_DB path; test database isolation is required", returncode=4)
        if target.is_relative_to(ROOT.resolve()):
            pytest.exit("ST_DB points inside the repository; use an external temporary database", returncode=4)
        return
    if not DEMO.exists():
        pytest.exit("Demo snapshot is missing; cannot prepare an isolated test database", returncode=4)
    try:
        directory = Path(tempfile.mkdtemp(prefix="rs-test-")).resolve()
        atexit.register(shutil.rmtree, directory, ignore_errors=True)
        tmp = directory / "demo.db"
        shutil.copyfile(DEMO, tmp)
        os.environ["ST_DB"] = str(tmp)
    except Exception as exc:
        pytest.exit(f"Cannot prepare isolated test database ({type(exc).__name__}); refusing repository fallback", returncode=4)


_prepare_db()
# Never pick up a developer's local service settings or make a paid request in CI.
os.environ["ST_IGNORE_ENV"] = "1"
for _key in ("DEEPSEEK_API_KEY", "LLM_API_KEY", "ANYSEARCH_API_KEY", "ST_PUBLIC",
             "ST_MEM_DB", "ST_STATE_DIR", "ST_USER_TOKEN_SECRET", "ST_ADMIN_KEY",
             "ST_READ_KEY", "ST_READ_AUTH", "ST_API_KEY", "ST_AUTO_EXPAND",
             "ST_TENANT_DIR", "ST_AUDIT_LOG", "ST_AUDIT_WEBHOOK", "ST_SHARE_EPISODES"):
    os.environ.pop(_key, None)

def _isolate_model_settings():
    from app import model_config, secrets_store
    isolated = Path(tempfile.mkdtemp(prefix="rs-config-"))
    atexit.register(shutil.rmtree, isolated, ignore_errors=True)
    model_config.CONFIG_PATH = isolated / "model_config.json"
    secrets_store.SECRETS_PATH = isolated / "secrets.json"


_isolate_model_settings()
