"""AI 호출 기록 (공통 작업 8) — 원문 저장 범위 · 가림 · 잘림 · 실패/2순위 줄 · 관리자만 · 30일 정리 · 시험 호출."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from sqlalchemy import select
from test_agent_flow import world  # noqa: F401 — 같은 데모 데이터 픽스처

from app.agents import llm as agent_llm
from app.agents import llm_calls, tracing
from app.agents import model_settings as ms
from app.agents.graph import run_ask
from app.agents.model_settings import ModelRef
from app.api import deps
from app.api.routes import llm_calls as llm_calls_api
from app.core.config import Settings
from app.core.time import now_kst
from app.models import LlmCall, PromptText, User, UserRole
from app.services.ai import llm as legacy

Q = "지금 실패율 높은 인터페이스 통계 보여줘 (연락: kim@example.com 010-1234-5678)"


@pytest.fixture
def cfg(monkeypatch):
    s = Settings(ai_provider="openai", openai_api_key="sk-test-key-1234567890", anthropic_api_key="ak-test",
                 ai_settings_admins="owner", ai_daily_budget_usd=1.0)
    for mod in (legacy, tracing, ms):
        monkeypatch.setattr(mod, "get_settings", lambda s=s: s)
    tracing._price_table.cache_clear()
    tracing.model_catalog.cache_clear()
    return s


def _ok(text="통계 답 [#11]", tin=500, tout=80, model="claude-haiku-5-5"):
    msg = AIMessage(content=text, usage_metadata={"input_tokens": tin, "output_tokens": tout, "total_tokens": tin + tout,
                                                  "input_token_details": {"cache_read": 100}},
                    response_metadata={"model_name": model})
    return GenericFakeChatModel(messages=iter([msg]))


class _Raises(BaseChatModel):
    exc: Any = None

    @property
    def _llm_type(self) -> str:
        return "fake-raise"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        raise self.exc


def _quota() -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    text = "Rate limit reached. Please try again in 21h59m. key sk-proj-abcdefghijklmnop"
    return httpx.HTTPStatusError("429", request=req, response=httpx.Response(429, request=req, text=text))


def _calls(factory, run_id):
    with factory() as db:
        return db.scalars(select(LlmCall).where(LlmCall.run_id == uuid.UUID(run_id)).order_by(LlmCall.rank)).all()


# ---------- 가림 · 잘림 ----------------------------------------------------------------------------

def test_mask_and_cap():
    s = llm_calls.mask("메일 a.b@corp.co.kr 전화 010-1234-5678 계좌 110-123-456789 Bearer abc.def 키 sk-ant-abcdefgh12345")
    for leaked in ("corp.co.kr", "1234-5678", "123-456789", "abc.def", "sk-ant-abcdefgh"):
        assert leaked not in s
    assert "2026-12-02" in llm_calls.mask("날짜 2026-12-02 는 그대로")  # 날짜를 계좌로 가리지 않음
    assert "U9a0LN0" not in llm_calls.mask("Rate limit reached for gpt-6-luna in organization org-U9a0LN02pRKxjvyu")
    text, cut = llm_calls.cap("가" * 30000)  # 90KB
    assert cut and len(text.encode()) <= llm_calls.RAW_MAX_BYTES + 40 and "잘림" in text
    assert llm_calls.cap("짧음") == ("짧음", False)


# ---------- 원문 저장 범위 ----------------------------------------------------------------------------

async def test_demo_call_keeps_masked_raw(world, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok(model=m))
    res = await run_ask(Q, user_kind="demo")
    [c] = _calls(world, res["run_id"])
    assert c.raw_kept and c.owner_type == "demo" and c.feature == "chat" and c.agent == "stats_agent"
    assert "실패율" in c.user_text and "example.com" not in c.user_text and "1234-5678" not in c.user_text
    assert c.output_text == "통계 답 [#11]" and c.status == "ok" and c.rank == 1
    assert (c.input_tokens, c.output_tokens, c.cache_tokens) == (500, 80, 100) and float(c.cost_usd) > 0
    assert c.settings["max_tokens"] == 2000 and c.context_refs["tools"][0]["tool"] == "get_ops_stats"
    with world() as db:
        pt = db.get(PromptText, c.system_hash)
        assert pt is not None and "통계" in pt.text  # 시스템 프롬프트는 버전(해시)별로


async def test_member_call_keeps_numbers_only(world, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok(model=m))
    res = await run_ask(Q, user_kind="member")
    [c] = _calls(world, res["run_id"])
    assert not c.raw_kept and c.user_text is None and c.output_text is None  # 회원 내용은 원문 없음
    assert c.user_chars > 0 and c.output_chars > 0 and c.input_tokens == 500 and c.system_hash  # 숫자·구조는 남음


async def test_failed_and_second_rank_rows(world, cfg, monkeypatch):  # noqa: F811
    ms.set_for_test(chains={"balanced": [ModelRef("openai", "gpt-6-luna"), ModelRef("anthropic", "claude-haiku-5-5")]})
    monkeypatch.setattr(agent_llm, "build_chat_model",
                        lambda p, m, **kw: _Raises(exc=_quota()) if p == "openai" else _ok(model=m))
    res = await run_ask(Q, user_kind="admin")
    first, second = _calls(world, res["run_id"])
    assert (first.rank, first.status, first.error_code, first.model) == (1, "error", "quota", "gpt-6-luna")
    assert "sk-proj-abcdefgh" not in first.error_message  # 오류 원문도 키 가림
    assert (second.rank, second.status, second.model) == (2, "ok", "claude-haiku-5-5")


async def test_same_system_prompt_stored_once(world, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok(model=m))
    await run_ask(Q, user_kind="demo")
    await run_ask(Q + " 다시", user_kind="demo")
    with world() as db:
        hashes = {c.system_hash for c in db.scalars(select(LlmCall)).all()}
        assert len(hashes) == 1 and db.scalar(select(PromptText).where(PromptText.hash.in_(hashes))) is not None


async def test_model_check_is_recorded_as_system(cfg, sqlite_db, monkeypatch):
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok("ok", model=m))
    r = await ms.check_model(ModelRef("anthropic", "claude-haiku-5-5"))
    assert r["ok"]
    with sqlite_db() as db:
        [c] = db.scalars(select(LlmCall)).all()
        assert (c.feature, c.owner_type, c.run_id, c.raw_kept) == ("model_check", "system", None, True)
        assert c.user_text == "ok 라고만 답해." and c.settings["max_tokens"] == 16


# ---------- 30일 정리 ----------------------------------------------------------------------------------

def test_purge_old_raw_keeps_numbers(sqlite_db):
    old, new = uuid.uuid4(), uuid.uuid4()
    with sqlite_db() as db:
        for cid, age in ((old, 31), (new, 1)):
            db.add(LlmCall(id=cid, ts=now_kst() - timedelta(days=age), feature="chat", owner_type="demo",
                           status="ok", raw_kept=True, user_text="질문", output_text="답", input_tokens=10))
        db.commit()
        assert llm_calls.purge_old_raw(db) == 1
        o, n = db.get(LlmCall, old), db.get(LlmCall, new)
        assert (o.user_text, o.output_text, o.input_tokens) == (None, None, 10) and o.raw_purged_at is not None
        assert n.user_text == "질문"


# ---------- 관리자만 ----------------------------------------------------------------------------------

async def test_api_admin_only(world, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok(model=m))
    res = await run_ask(Q, user_kind="demo")

    def client(role):
        app = FastAPI()
        app.include_router(llm_calls_api.router, prefix="/api")
        app.dependency_overrides[deps.get_current_user] = lambda: User(id=1, username="u", role=role)

        def _db():
            db = world()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[deps.get_db] = _db
        return TestClient(app)

    for role in (UserRole.VIEWER, UserRole.OPERATOR):
        assert client(role).get("/api/llm-calls").status_code == 403
    c = client(UserRole.ADMIN)
    lst = c.get("/api/llm-calls", params={"period": "all", "owner_type": "demo"}).json()
    assert lst["total"] == 1 and lst["items"][0]["model"] == "claude-haiku-5-5" and lst["raw_keep_days"] == 30
    d = c.get(f"/api/llm-calls/{lst['items'][0]['id']}").json()
    assert "통계" in d["system_prompt"] and d["output_text"] and d["run_calls"][0]["id"] == d["id"]
    assert d["run_id"] == res["run_id"]
    assert c.get("/api/llm-calls", params={"period": "all", "fallback": True}).json()["total"] == 0
