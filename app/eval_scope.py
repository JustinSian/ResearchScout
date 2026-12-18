"""Isolate evaluation state and candidate policies from concurrent interactive requests."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory

directory: ContextVar[Path | None] = ContextVar("eval_state", default=None)
allow_discovery = ContextVar("eval_discovery", default=False)
candidate: ContextVar[dict | None] = ContextVar("candidate_policy", default=None)


@contextmanager
def isolated(policy=None):
    with TemporaryDirectory(prefix="rs-evaluation-") as tmp:
        state = directory.set(Path(tmp))
        config = candidate.set(policy)
        try:
            yield
        finally:
            from app import user_memory

            user_memory._ENSURED.discard(str(user_memory._mem_path()))
            candidate.reset(config)
            directory.reset(state)


def isolated_run(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        import gc
        import sqlite3
        from contextlib import closing

        from app import db

        with isolated():
            if not kwargs.pop("with_discovery", False):
                return fn(*args, **kwargs)
            private = directory.get() / "corpus.db"
            with closing(db.connect()) as source, closing(sqlite3.connect(private)) as dest:
                source.backup(dest)
            token = db._build_path.set(private)
            enable = allow_discovery.set(True)
            try:
                return fn(*args, **kwargs)
            finally:
                allow_discovery.reset(enable)
                db._build_path.reset(token)
                gc.collect()

    return run
