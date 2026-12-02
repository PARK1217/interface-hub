"""/demo 진입 — 공개 데모 계정만 비밀번호 없이 로그인."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import deps
from app.api.routes import auth
from app.core.config import Settings
from app.models import User, UserRole


@pytest.fixture
def client(sqlite_db):
    with sqlite_db() as db:
        db.add_all([User(id=1, username="admin", password_hash="x", role=UserRole.ADMIN),
                    User(id=2, username="owner", password_hash="x", role=UserRole.ADMIN)])
        db.commit()
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")

    def _db():
        db = sqlite_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[deps.get_db] = _db
    return TestClient(app)


def test_demo_login_only_demo_accounts(client, monkeypatch):
    monkeypatch.setattr(auth, "get_settings", lambda: Settings(ai_demo_usernames="admin,operator,viewer"))
    r = client.post("/api/auth/demo", json={})
    assert r.status_code == 200 and r.json()["user"]["username"] == "admin" and r.json()["access_token"]
    assert client.post("/api/auth/demo", json={"account": "owner"}).status_code == 404  # 데모 계정이 아님
    assert client.post("/api/auth/demo", json={"account": "viewer"}).status_code == 404  # 계정 없음


def test_demo_login_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(auth, "get_settings", lambda: Settings(demo_login_enabled=False))
    assert client.post("/api/auth/demo", json={}).status_code == 404
