import sqlite3

import pytest
from fastapi.testclient import TestClient

from store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.sqlite")
    yield s
    s.db.close()


import asyncio  # noqa: E402

import pytest_asyncio  # noqa: E402

from writer import Writer  # noqa: E402


@pytest_asyncio.fixture
async def writer(store):
    w = Writer(store.open_writer())
    task = asyncio.create_task(w.run())
    yield w
    await w.close()
    task.cancel()


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "api.sqlite"
    monkeypatch.setenv("ADMIN_API_KEY", "k")
    monkeypatch.setenv("ENCRYPTION_KEY", "00" * 32)
    monkeypatch.setenv("TELEGRAM_API_ID", "")
    monkeypatch.setenv("TELEGRAM_API_HASH", "")
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("DB_FILE", str(path))
    return path


@pytest.fixture
def client(db_path):
    import app as backend
    with TestClient(backend.app) as c:
        yield c


@pytest.fixture
def db(client, db_path):
    # The app's own connection belongs to the server thread; tests write through their own.
    conn = sqlite3.connect(db_path, isolation_level=None)
    yield conn
    conn.close()
