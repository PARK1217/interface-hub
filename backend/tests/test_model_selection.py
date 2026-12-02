"""AI 모델 선택 (2026-12) — 관리자 1·2순위 · 시험 호출 상태 · 사용자 모델 · 데모 상한 · 비용 합계 · 환율.

네트워크 없음: 채팅 모델은 가짜, ECOS 응답은 고정 JSON.
"""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatResult
from test_agent_flow import world  # noqa: F401 — 같은 데모 데이터 픽스처

from app.agents import llm as agent_llm
from app.agents import model_settings as ms
from app.agents import tracing
from app.agents.graph import run_ask
from app.agents.model_settings import ModelRef
from app.api import deps
from app.api.routes import agent_runs, ai, ai_models, users
from app.core.config import Settings
from app.core.time import now_kst
from app.models import AgentRun, AgentStep, User, UserRole
from app.services import fx
from app.services.ai import llm as legacy

SECRET = "sk-test-SECRET-value-1234567890"


def _settings(**kw: Any) -> Settings:
    base = {"ai_provider": "openai", "openai_api_key": SECRET, "anthropic_api_key": "ak-test-other-secret",
            "ai_settings_admins": "owner", "ai_demo_usernames": "admin,operator,viewer", "ai_daily_budget_usd": 1.0}
    return Settings(**{**base, **kw})


@pytest.fixture
def cfg(monkeypatch):
    s = _settings()
    for mod in (legacy, tracing, ms):
        monkeypatch.setattr(mod, "get_settings", lambda s=s: s)
    tracing._price_table.cache_clear()
    tracing.model_catalog.cache_clear()
    return s


class _Raises(BaseChatModel):
    exc: Any = None

    @property
    def _llm_type(self) -> str:
        return "fake-raise"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs: Any) -> ChatResult:
        raise self.exc


def _http_error(status: int, text: str) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    return httpx.HTTPStatusError(str(status), request=req, response=httpx.Response(status, request=req, text=text))


def _ok(text: str = "ok", tin: int = 100, tout: int = 20, model: str = "gpt-6-luna") -> GenericFakeChatModel:
    msg = AIMessage(content=text, usage_metadata={"input_tokens": tin, "output_tokens": tout, "total_tokens": tin + tout},
                    response_metadata={"model_name": model})
    return GenericFakeChatModel(messages=iter([msg]))


def _user(name: str, role: UserRole = UserRole.ADMIN, uid: int = 1) -> User:
    return User(id=uid, username=name, role=role)


# ---------- 시험 호출 상태 종류 ---------------------------------------------------------------

@pytest.mark.parametrize(("exc", "kind"), [
    (_http_error(401, '{"error": "invalid api key"}'), "auth"),
    (_http_error(429, '{"error": {"code": "insufficient_quota"}}'), "credit"),
    (_http_error(400, '{"error": {"message": "Your credit balance is too low"}}'), "credit"),
    (_http_error(404, '{"error": "model_not_found"}'), "not_found"),
    (_http_error(429, '{"error": "rate limit"}'), "rate_limit"),
    # 몇 시간 뒤에나 풀리는 한도 → quota (기다리지 않고 다음 모델), 짧은 대기는 그대로 rate_limit
    (_http_error(429, "Rate limit reached for gpt-6-luna on tokens per min (TPM): Limit 100000, Used 99670. "
                      "Please try again in 21h59m19.68s."), "quota"),
    (_http_error(429, "Rate limit reached. Please try again in 1m30s."), "rate_limit"),
    # 몰림 제한 안내문의 결제 페이지 주소(billing) 때문에 '크레딧 없음'으로 잘못 판정하지 않음
    (_http_error(429, "Rate limit reached for gpt-6-luna on tokens per min. "
                      "Add a payment method at https://platform.openai.com/account/billing"), "rate_limit"),
    (httpx.ReadTimeout("slow"), "timeout"),
])
async def test_check_kinds(cfg, monkeypatch, exc, kind):
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _Raises(exc=exc))
    r = await ms.check_model(ModelRef("openai", "gpt-6-luna"))
    assert (r["ok"], r["kind"], r["reason"]) == (False, kind, ms.CHECK_REASON[kind])
    assert SECRET not in str(r)


async def test_check_ok_no_key_and_cache(cfg, monkeypatch):
    calls = []

    def build(p, m, **kw):
        calls.append(m)
        return _ok("ok")

    monkeypatch.setattr(agent_llm, "build_chat_model", build)
    r1 = await ms.check_model(ModelRef("openai", "gpt-6-luna"))
    r2 = await ms.check_model(ModelRef("openai", "gpt-6-luna"))  # 10분 기억 → 다시 부르지 않음
    assert r1["kind"] == r2["kind"] == "ok" and calls == ["gpt-6-luna"]
    s = _settings(anthropic_api_key=None)
    monkeypatch.setattr(legacy, "get_settings", lambda: s)
    assert (await ms.check_model(ModelRef("anthropic", "claude-haiku-5-5")))["kind"] == "no_key"


# ---------- 순서: 관리자 1·2순위 → 기본 순서 ---------------------------------------------------

async def test_first_fails_then_second(cfg, monkeypatch):
    ms.set_for_test(chains={"balanced": [ModelRef("openai", "gpt-6-luna"), ModelRef("anthropic", "claude-haiku-5-5")]})

    def build(p, m, **kw):
        return _Raises(exc=_http_error(429, "insufficient_quota")) if p == "openai" else _ok("둘째 답", model=m)

    monkeypatch.setattr(agent_llm, "build_chat_model", build)
    res, attempts = await agent_llm.ainvoke_llm("stats_agent", "q")
    assert res.provider == "anthropic" and res.model == "claude-haiku-5-5" and res.content == "둘째 답"
    assert attempts == [{"provider": "openai", "model": "gpt-6-luna", "kind": "no_credit", "status": 429,
                         "title": "크레딧(잔액) 부족"}]


def test_candidates_admin_first_then_defaults_and_demo_filter(cfg):
    ms.set_for_test(chains={"top": [ModelRef("anthropic", "claude-sonnet-5-5")]})
    # 관리자 1순위 → 코드 기본 haiku → luna
    assert ms.candidate_models("top") == [ModelRef("anthropic", "claude-sonnet-5-5"),
                                          ModelRef("anthropic", "claude-haiku-5-5"), ModelRef("openai", "gpt-6-luna")]
    # 데모 계정은 싼 모델(단가표 demo: true)만
    assert ms.candidate_models("top", user_kind="demo") == [ModelRef("anthropic", "claude-haiku-5-5"),
                                                            ModelRef("openai", "gpt-6-luna")]


def test_user_kind_and_edit_rights(cfg):
    assert ms.user_kind(_user("admin")) == "demo" and not ms.can_edit(_user("admin"))
    assert ms.user_kind(_user("owner")) == "admin" and ms.can_edit(_user("owner"))
    assert ms.user_kind(_user("kim", UserRole.OPERATOR)) == "member"
    assert not ms.can_edit(_user("owner", UserRole.VIEWER))


# ---------- 관리자 API ------------------------------------------------------------------------

def _client(router, user: User, factory=None) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[deps.get_current_user] = lambda: user
    if factory is not None:
        def _db():
            db = factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[deps.get_db] = _db
    return TestClient(app)


def test_admin_view_hides_keys_and_demo_cannot_save(cfg, sqlite_db):
    c = _client(ai_models.router, _user("admin"), sqlite_db)
    view = c.get("/api/admin/ai-models").json()
    assert SECRET not in str(view) and "ak-test" not in str(view)
    assert view["can_edit"] is False and view["is_demo_account"] is True
    assert {p["provider"]: p["key_configured"] for p in view["providers"]} == {"openai": True, "anthropic": True}
    r = c.put("/api/admin/ai-models", json={"chains": {"fast": [{"provider": "openai", "model": "gpt-6-luna"}]}})
    assert r.status_code == 403


def test_save_only_checked_models(cfg, sqlite_db, monkeypatch):
    def build(p, m, **kw):
        return _Raises(exc=_http_error(404, "model_not_found")) if m == "nope-model" else _ok("ok", model=m)

    monkeypatch.setattr(agent_llm, "build_chat_model", build)
    c = _client(ai_models.router, _user("owner"), sqlite_db)
    bad = c.put("/api/admin/ai-models", json={"chains": {"balanced": [{"provider": "openai", "model": "nope-model"}]}})
    assert bad.status_code == 400 and "없는 모델" in bad.json()["detail"]
    assert ms.admin_chains() == {}
    good = c.put("/api/admin/ai-models", json={"chains": {"balanced": [
        {"provider": "anthropic", "model": "claude-haiku-5-5"}, {"provider": "openai", "model": "gpt-6-luna"}]}})
    assert good.status_code == 200
    assert ms.admin_chains()["balanced"][0] == ModelRef("anthropic", "claude-haiku-5-5")
    # DB 에서 다시 읽어도 같음 (재시작 없이 적용 + 다른 워커도 같은 값)
    ms.set_for_test()
    with sqlite_db() as db:
        ms.load_settings(db)
    assert ms.admin_chains()["balanced"][1] == ModelRef("openai", "gpt-6-luna")


# ---------- 사용자 모델 선택 -------------------------------------------------------------------

def test_disallowed_model_is_rejected(cfg, sqlite_db):
    ms.set_for_test(users=[ModelRef("openai", "gpt-6-luna"), ModelRef("anthropic", "claude-sonnet-5-5")])
    demo = _client(ai.router, _user("viewer", UserRole.VIEWER), sqlite_db)
    # 데모 계정: 비싼 sonnet 은 목록에도 없고, 요청하면 400
    models = demo.get("/api/ai/models").json()
    assert models["demo_budget"] == {"exceeded": False}  # 데모 화면엔 금액을 보내지 않음
    assert [m["model"] for m in models["models"]] == ["gpt-6-luna"] and models["user_kind"] == "demo"
    assert models["models"][0]["display"] == "빠른 답 · gpt-6-luna"
    r = demo.post("/api/ai/ask", json={"question": "지금 장애 많은 곳", "model": {"provider": "anthropic",
                                                                              "model": "claude-sonnet-5-5"}})
    assert r.status_code == 400
    # 허용 목록에 없는 모델은 회원도 400
    member = _client(ai.router, _user("kim", UserRole.OPERATOR, 7), sqlite_db)
    r = member.post("/api/ai/ask", json={"question": "지금 장애 많은 곳", "model": {"provider": "openai",
                                                                                "model": "gpt-4o-mini"}})
    assert r.status_code == 400


async def test_chosen_model_only_and_retry_models(world, cfg, monkeypatch):  # noqa: F811
    ms.set_for_test(users=[ModelRef("openai", "gpt-6-luna"), ModelRef("anthropic", "claude-haiku-5-5")])
    tried = []

    def build(p, m, **kw):
        tried.append(m)
        return _Raises(exc=_http_error(500, "boom"))

    monkeypatch.setattr(agent_llm, "build_chat_model", build)
    res = await run_ask("지금 실패율 높은 인터페이스 통계 보여줘", user_kind="member",
                        model_choice=ModelRef("openai", "gpt-6-luna"))
    assert tried == ["gpt-6-luna"]  # 고른 모델 하나만 시도
    assert res["outcome"] == "llm_failed"
    assert [m["model"] for m in res["retry_models"]] == ["claude-haiku-5-5"]  # 아직 안 써 본 허용 모델
    with world() as db:
        run = db.get(AgentRun, uuid.UUID(res["run_id"]))
        assert (run.user_kind, run.chosen_model) == ("member", "openai:gpt-6-luna")


async def test_demo_budget_stops_llm(world, cfg, monkeypatch):  # noqa: F811
    s = _settings(ai_daily_budget_usd=0.0)
    for mod in (legacy, ms):
        monkeypatch.setattr(mod, "get_settings", lambda s=s: s)
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: pytest.fail("상한을 넘었는데 LLM 을 부름"))
    res = await run_ask("지금 실패율 높은 인터페이스 통계 보여줘", user_kind="demo")
    assert res["outcome"] == "budget_exceeded" and res["llm_error"]["kind"] == "budget_exceeded"
    assert res.get("retry_models") in (None, [])


# ---------- 비용 합계 ------------------------------------------------------------------------

def _seed_runs(factory) -> None:
    now = now_kst()
    with factory() as db:
        for kind, model, tin, tout in [("demo", "gpt-6-luna", 1000, 200), ("admin", "claude-sonnet-5-5", 500, 100),
                                       ("member", "gpt-6-luna", 300, 50), ("member", "mystery-model", 10, 5)]:
            rid = uuid.uuid4()
            db.add(AgentRun(run_id=rid, entry="chat", route="stats_agent", status="ok", user_kind=kind,
                            total_input_tokens=tin, total_output_tokens=tout, total_cost_krw=Decimal("0"),
                            started_at=now, finished_at=now))
            db.flush()
            db.add(AgentStep(step_id=uuid.uuid4(), run_id=rid, seq=1, kind="llm", name=model, agent_id="stats_agent",
                             model=model, input_tokens=tin, output_tokens=tout, started_at=now))
        db.commit()


def test_usage_totals_match_runs(cfg, sqlite_db, monkeypatch):
    _seed_runs(sqlite_db)
    with sqlite_db() as db:
        fx.save_rate(db, date(2026, 12, 2), Decimal("1324.7"))
    c = _client(agent_runs.router, _user("owner"), sqlite_db)  # 비용 합계는 관리자 전용
    u = c.get("/api/agent-runs/usage", params={"period": "month"}).json()
    steps_usd = sum(tracing.cost_usd(m, i, o) or 0 for m, i, o in [("gpt-6-luna", 1000, 200),
                                                                   ("claude-sonnet-5-5", 500, 100),
                                                                   ("gpt-6-luna", 300, 50)])
    assert u["total_cost_usd"] == pytest.approx(steps_usd)
    for view in ("rows", "by_model", "by_agent", "by_user_kind"):  # 어느 묶음으로 봐도 합은 같음
        assert sum(r["cost_usd"] or 0 for r in u[view]) == pytest.approx(steps_usd)
    assert u["unpriced_calls"] == 1  # mystery-model → "단가 없음" (0원으로 숨기지 않음)
    mystery = next(r for r in u["by_model"] if r["model"] == "mystery-model")
    assert mystery["cost_usd"] is None and mystery["cost_krw"] is None
    assert u["fx"] == {"rate": 1324.7, "date": "2026-12-02", "source": "한국은행 ECOS 731Y001"}
    assert float(u["total_cost_krw"]) == pytest.approx(round(steps_usd * 1324.7, 2))
    demo_usd = tracing.cost_usd("gpt-6-luna", 1000, 200)
    assert u["demo_budget"]["used_usd"] == pytest.approx(demo_usd) and u["demo_budget"]["limit_usd"] == 1.0
    kinds = {r["user_kind"]: r for r in u["by_user_kind"]}
    assert set(kinds) == {"demo", "admin", "member"}


# ---------- 환율 (ECOS) -----------------------------------------------------------------------

def test_ecos_parse_takes_last_business_day():
    data = {"StatisticSearch": {"row": [
        {"TIME": "20261127", "DATA_VALUE": "1,330.5"}, {"TIME": "20261201", "DATA_VALUE": "1324.7"},
        {"TIME": "20261130", "DATA_VALUE": "1328.0"}]}}
    assert fx.parse_ecos(data) == (date(2026, 12, 1), Decimal("1324.7"))
    assert fx.parse_ecos({"RESULT": {"CODE": "INFO-200"}}) is None


def test_fx_fallback_order(sqlite_db, monkeypatch):
    s = Settings(usd_krw_rate=1400.0)
    monkeypatch.setattr(fx, "get_settings", lambda: s)
    assert fx.current_rate() == {"rate": 1400.0, "date": None, "source": ".env USD_KRW_RATE 고정값"}
    with sqlite_db() as db:
        fx.save_rate(db, date(2026, 12, 1), Decimal("1324.7"))
    assert fx.current_rate()["date"] == "2026-12-01"  # 저장값이 고정값보다 먼저


def test_fx_none_without_anything(sqlite_db, monkeypatch):
    monkeypatch.setattr(fx, "get_settings", lambda: Settings(usd_krw_rate=None))
    assert fx.current_rate() is None  # 저장값·고정값 모두 없으면 달러로만 표시


# ---------- 데모 계정이 보호 계정을 건드리지 못함 ---------------------------------------------------

def test_demo_admin_cannot_touch_settings_admin(cfg, sqlite_db, monkeypatch):
    import app.agents.model_settings as msmod

    with sqlite_db() as db:
        db.add(User(id=50, username="owner", password_hash="x", role=UserRole.ADMIN))
        db.commit()
    monkeypatch.setattr(msmod, "get_settings", lambda: cfg)
    c = _client(users.router, _user("admin"), sqlite_db)
    assert c.post("/api/users/50/reset-password").status_code == 403
    assert c.post("/api/users", json={"username": "owner", "password": "Aa1!aaaaaa", "role": "ADMIN"}).status_code == 403


# ---------- kitten 과 맞춘 규칙 (12/02): 데모 모델 자동 · 쉬운 이름 · 달러 저장 --------------------------

def test_demo_models_by_price_and_labels(cfg):
    # 단가표 입력 단가 $0.5/100만 이하면 데모 허용 (자동), 단가 없으면 불가
    assert ms.is_demo_model(ModelRef("openai", "gpt-6-luna")) and ms.is_demo_model(ModelRef("openai", "gpt-4o-mini"))
    assert ms.is_demo_model(ModelRef("anthropic", "claude-haiku-5-5"))
    assert not ms.is_demo_model(ModelRef("anthropic", "claude-sonnet-5-5"))
    assert not ms.is_demo_model(ModelRef("openai", "mystery-model"))
    # 쉬운 이름: 관리자 입력 → 없으면 기본값 (luna·haiku "빠른 답", sonnet "꼼꼼한 답")
    assert ms.label_for(ModelRef("anthropic", "claude-sonnet-5-5")) == "꼼꼼한 답"
    ms.set_for_test(users=[ModelRef("openai", "gpt-6-luna")], labels={"openai:gpt-6-luna": "가성비 답"})
    assert ms.user_model_view(ModelRef("openai", "gpt-6-luna"))["display"] == "가성비 답 · gpt-6-luna"
    assert ms.user_model_view(ModelRef("anthropic", "claude-haiku-5-5"))["label"] == "빠른 답"


def test_daily_budget_order(cfg, monkeypatch):
    assert ms.daily_budget_usd() == 1.0  # cfg 는 .env 값 1.0
    s = _settings(ai_daily_budget_usd=None)
    monkeypatch.setattr(ms, "get_settings", lambda: s)
    assert ms.daily_budget_usd() == 1.0  # .env 가 없으면 agents.yaml demo.daily_budget_usd


def test_save_user_model_labels(cfg, sqlite_db, monkeypatch):
    monkeypatch.setattr(agent_llm, "build_chat_model", lambda p, m, **kw: _ok("ok", model=m))
    c = _client(ai_models.router, _user("owner"), sqlite_db)
    r = c.put("/api/admin/ai-models/user-models", json={"models": [
        {"provider": "openai", "model": "gpt-6-luna", "label": "가성비 답"},
        {"provider": "anthropic", "model": "claude-sonnet-5-5", "label": ""}]})
    assert r.status_code == 200
    views = {m["model"]: (m["display"], m["demo"], m["custom_label"]) for m in r.json()["user_models"]}
    assert views == {"gpt-6-luna": ("가성비 답 · gpt-6-luna", True, True),
                     "claude-sonnet-5-5": ("꼼꼼한 답 · claude-sonnet-5-5", False, False)}
    ms.set_for_test()
    with sqlite_db() as db:
        ms.load_settings(db)
    assert ms.label_for(ModelRef("openai", "gpt-6-luna")) == "가성비 답"


async def test_cost_saved_in_dollars(world, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agent_llm, "build_chat_model",
                        lambda p, m, **kw: _ok("통계 답", tin=1000, tout=200, model="gpt-6-luna-2026-11-01"))
    res = await run_ask("지금 실패율 높은 인터페이스 통계 보여줘", user_kind="admin")
    assert res["mode"] == "llm"
    expected = tracing.cost_usd("gpt-6-luna", 1000, 200)
    with world() as db:
        run = db.get(AgentRun, uuid.UUID(res["run_id"]))
        step = db.query(AgentStep).filter(AgentStep.run_id == run.run_id, AgentStep.kind == "llm").one()
        assert float(step.cost_usd) == pytest.approx(expected)  # 스냅샷 이름도 단가표 이름으로
        assert float(run.total_cost_usd) == pytest.approx(expected)


def test_usage_prefers_saved_dollars(cfg, sqlite_db):
    now = now_kst()
    rid = uuid.uuid4()
    with sqlite_db() as db:
        db.add(AgentRun(run_id=rid, entry="chat", status="ok", user_kind="member", total_cost_krw=Decimal("0"),
                        started_at=now, finished_at=now))
        db.flush()
        db.add(AgentStep(step_id=uuid.uuid4(), run_id=rid, seq=1, kind="llm", name="x", agent_id="stats_agent",
                         model="gpt-6-luna", input_tokens=10, output_tokens=5, cost_usd=Decimal("0.5"), started_at=now))
        db.commit()
    c = _client(agent_runs.router, _user("owner"), sqlite_db)  # 비용 합계는 관리자 전용
    u = c.get("/api/agent-runs/usage", params={"period": "today"}).json()
    assert u["total_cost_usd"] == pytest.approx(0.5)  # 그때 저장한 달러를 그대로 (단가가 바뀌어도 기록은 그대로)
    runs = c.get("/api/agent-runs").json()
    assert runs[0]["total_cost_usd"] == pytest.approx(0.5)


def test_default_order_haiku_then_luna(cfg):
    # 12/02 결정: 관리자 설정이 없으면 세 작업 모두 1순위 claude-haiku-5-5, 2순위 gpt-6-luna
    for lv in ms.CHAIN_LEVELS:
        assert ms.candidate_models(lv)[:2] == [ModelRef("anthropic", "claude-haiku-5-5"), ModelRef("openai", "gpt-6-luna")]


def test_default_order_without_anthropic_key(cfg, monkeypatch):
    # Anthropic 키가 없으면 luna 가 1순위 (haiku 는 건너뜀)
    s = _settings(anthropic_api_key=None)
    monkeypatch.setattr(legacy, "get_settings", lambda: s)
    assert ms.candidate_models("balanced") == [ModelRef("openai", "gpt-6-luna")]


async def test_quota_moves_to_next_model(cfg, monkeypatch):
    ms.set_for_test(chains={"balanced": [ModelRef("openai", "gpt-6-luna"), ModelRef("anthropic", "claude-haiku-5-5")]})

    def build(p, m, **kw):
        if p == "openai":
            return _Raises(exc=_http_error(429, "Rate limit reached ... Please try again in 21h59m19.68s."))
        return _ok("haiku 답", model=m)

    monkeypatch.setattr(agent_llm, "build_chat_model", build)
    res, attempts = await agent_llm.ainvoke_llm("stats_agent", "q")
    assert res.provider == "anthropic" and attempts[0]["kind"] == "quota"


def test_ai_model_applies_only_to_own_provider(monkeypatch):
    # AI_MODEL=gpt-6-luna 가 anthropic 모델 이름으로 쓰이면 안 됨
    s = Settings(ai_provider="openai", ai_model="gpt-6-luna", openai_api_key="k", anthropic_api_key="a")
    monkeypatch.setattr(legacy, "get_settings", lambda: s)
    assert agent_llm.model_name_for("openai", "balanced") == "gpt-6-luna"
    assert agent_llm.model_name_for("anthropic", "balanced") == "claude-haiku-5-5"


def test_fx_reads_saved_rate_right_after_boot(sqlite_db, monkeypatch):
    # 막 켜진 서버(가동 시간 10분 미만)에서도 저장값을 읽어야 함 — CI 에서 '시각 0' 캐시가 안 읽히던 문제
    monkeypatch.setattr(fx.time, "monotonic", lambda: 5.0)
    monkeypatch.setattr(fx, "get_settings", lambda: Settings(usd_krw_rate=None))
    fx.clear_cache()
    with sqlite_db() as db:
        fx.save_rate(db, date(2026, 12, 2), Decimal("1324.7"))
    assert fx.current_rate()["date"] == "2026-12-02"
