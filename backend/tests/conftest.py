from __future__ import annotations
import os
import tempfile
from pathlib import Path

import pytest

# 必须在任何 app.* 被导入之前钉住库路径（config 在 import 期读环境变量）。
# 优先放 /dev/shm：本机 /tmp 所在盘 fsync 慢，会让每个夹具多耗 ~2s。
_BASE = Path("/dev/shm") if Path("/dev/shm").is_dir() else Path(tempfile.gettempdir())
_TMP = Path(tempfile.mkdtemp(prefix="slotflash-test-", dir=str(_BASE)))
os.environ["SLOTFLASH_DB"] = str(_TMP / "slotflash.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.config import DB_PATH  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_if_empty  # noqa: E402


def _wipe() -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(DB_PATH) + suffix)
        if p.exists():
            p.unlink()


@pytest.fixture(autouse=True)
def fresh_db():
    _wipe()
    seed_if_empty()
    yield
    _wipe()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)
