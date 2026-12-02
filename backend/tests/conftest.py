"""공용 픽스처 — sqlite 메모리 DB (CI 와 같은 조건)."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch):
    """테스트에서 실제 LLM 호출 금지 — 로컬 backend/.env 에 진짜 키가 있어도 네트워크로 나가지 않게.
    가짜 모델이 필요한 테스트는 각자 build_chat_model 을 다시 바꿔 끼움 (이 픽스처보다 나중이라 그쪽이 이김).
    모델 설정·시험 호출 기억도 테스트마다 비움."""
    from app.agents import llm as agent_llm
    from app.agents import model_settings
    from app.services import fx

    def _blocked(provider, model, **kw):
        raise RuntimeError(f"테스트에서 실제 LLM 호출 금지: {provider}:{model}")

    monkeypatch.setattr(agent_llm, "build_chat_model", _blocked)
    model_settings.set_for_test()
    model_settings.clear_check_cache()
    fx.clear_cache()
    yield
    model_settings.set_for_test()
    model_settings.clear_check_cache()
    fx.clear_cache()


@pytest.fixture
def sqlite_db(monkeypatch):
    """모든 테이블을 가진 sqlite 메모리 DB. 도구·기록이 쓰는 SessionLocal 을 이것으로 바꿔 끼움."""
    from app import models  # noqa: F401
    from app.agents import tools
    from app.core import database

    engine = create_engine("sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    database.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(tools, "SESSION_FACTORY", factory)
    yield factory
    engine.dispose()
