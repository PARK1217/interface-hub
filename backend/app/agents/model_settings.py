"""관리자가 고르는 AI 모델 1·2순위 · 사용자에게 보여 줄 모델 · 시험 호출 · 데모 하루 비용 상한.

기준 구현: kitten-feeding-report 7591a72 (작업 종류별 1·2순위, 시험 호출, 확인된 모델만 저장)
           87010ed (답이 안 나오면 안내 + 다른 모델로 다시 묻기, 허용 모델만)

- 작업 종류 = agents.yaml 의 model_level: fast(빠른 응답) · balanced(일반 답변) · top(원인 분석)
- 실제 순서: 관리자 1·2순위 → (둘 다 실패하면) 기본 순서(.env AI_FALLBACK_CHAIN · AGENT_MODEL_*)의 나머지
- 저장: app_settings (llm_model_chains · llm_user_models). 저장하면 메모리 값도 바로 바뀌고,
  다른 워커는 30초 안에 DB 에서 다시 읽음 (재시작 불필요)
- 시험 호출: "ok 라고만 답해" · 출력 16토큰 · 30초. 결과는 10분 기억(키 없음은 기억하지 않음)
- 키 값은 어디에도 내보내지 않음 (있음/없음만). 오류 원문은 가린 200자만.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.config import get_settings
from app.core.time import now_kst

log = logging.getLogger("noahub.agents.model_settings")

CHAIN_LEVELS: tuple[str, ...] = ("fast", "balanced", "top")
LEVEL_LABELS = {"fast": "빠른 응답", "balanced": "일반 답변", "top": "원인 분석"}
LEVEL_AGENTS = {
    "fast": "안내 에이전트 · 설정 점검",
    "balanced": "통계 분석 · 장애 사례 검색",
    "top": "장애 원인 분석",
}
CHAINS_KEY = "llm_model_chains"
USER_MODELS_KEY = "llm_user_models"
MAX_CHAIN_LENGTH = 2
MAX_USER_MODELS = 8
RELOAD_SECONDS = 30.0
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")


def providers() -> tuple[str, ...]:
    from app.services.ai.llm import PROVIDERS

    return PROVIDERS


@dataclass(frozen=True)
class ModelRef:
    provider: str
    model: str

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.model}"

    def to_dict(self) -> dict[str, str]:
        return {"provider": self.provider, "model": self.model}


# ---------- 값 검사 ------------------------------------------------------------------

def parse_model_ref(item: Any) -> ModelRef | str:
    """{provider, model} → ModelRef. 잘못되면 오류 문구."""
    if not isinstance(item, dict):
        return "모델은 {provider, model} 형식이어야 합니다"
    provider = str(item.get("provider") or "").strip().lower()
    model = str(item.get("model") or "").strip()
    if provider not in providers():
        return f"모르는 제공사: {provider or '(빈 값)'} (openai · anthropic 만)"
    if not MODEL_NAME.match(model):
        return f"모델 이름이 올바르지 않습니다 ({model or '빈 값'})"
    return ModelRef(provider, model)


def parse_chains(value: Any) -> dict[str, list[ModelRef]] | str:
    if not isinstance(value, dict):
        return "chains 는 객체여야 합니다"
    out: dict[str, list[ModelRef]] = {}
    for level, items in value.items():
        if level not in CHAIN_LEVELS:
            return f"모르는 작업 종류: {level}"
        if items is None:
            continue
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_CHAIN_LENGTH:
            return f"{LEVEL_LABELS[level]}: 1순위(필수)와 2순위(선택)만 고를 수 있습니다"
        refs: list[ModelRef] = []
        for item in items:
            ref = parse_model_ref(item)
            if isinstance(ref, str):
                return f"{LEVEL_LABELS[level]}: {ref}"
            if ref in refs:
                return f"{LEVEL_LABELS[level]}: 1순위와 2순위가 같습니다"
            refs.append(ref)
        out[level] = refs
    return out


MAX_LABEL = 20


def parse_user_models(value: Any) -> list[ModelRef] | str:
    """사용자 모델 목록. 각 항목의 label(쉬운 이름, 선택)은 parse_user_labels 로 따로 읽음."""
    if not isinstance(value, list):
        return "models 는 배열이어야 합니다"
    if len(value) > MAX_USER_MODELS:
        return f"사용자 모델은 {MAX_USER_MODELS}개까지 고를 수 있습니다"
    refs: list[ModelRef] = []
    for item in value:
        ref = parse_model_ref(item)
        if isinstance(ref, str):
            return ref
        label = str(item.get("label") or "").strip()
        if len(label) > MAX_LABEL:
            return f"쉬운 이름은 {MAX_LABEL}자까지예요 ({label[:MAX_LABEL]}…)"
        if ref not in refs:
            refs.append(ref)
    return refs


def parse_user_labels(value: Any) -> dict[str, str]:
    """관리자가 입력한 쉬운 이름 {provider:model: label} (비우면 자동)."""
    out: dict[str, str] = {}
    for item in value if isinstance(value, list) else []:
        ref = parse_model_ref(item)
        label = str((item or {}).get("label") or "").strip()[:MAX_LABEL] if isinstance(item, dict) else ""
        if not isinstance(ref, str) and label:
            out[ref.key] = label
    return out


# ---------- 저장값 (메모리 + app_settings) ----------------------------------------------

_state: dict[str, Any] = {"chains": {}, "user_models": [], "labels": {}, "updated_at": None, "loaded_at": None}


def _load(db) -> None:
    from app.models import AppSetting

    rows = {r.key: r for r in db.query(AppSetting).filter(AppSetting.key.in_([CHAINS_KEY, USER_MODELS_KEY]))}
    chains: dict[str, list[ModelRef]] = {}
    updated_at = None
    if CHAINS_KEY in rows:
        parsed = parse_chains(rows[CHAINS_KEY].value)
        if isinstance(parsed, str):
            log.error("저장된 AI 모델 순서가 올바르지 않아 기본 순서를 씁니다: %s", parsed)
        else:
            chains = parsed
            updated_at = rows[CHAINS_KEY].updated_at
    users: list[ModelRef] = []
    labels: dict[str, str] = {}
    if USER_MODELS_KEY in rows:
        parsed_u = parse_user_models(rows[USER_MODELS_KEY].value)
        if isinstance(parsed_u, str):
            log.error("저장된 사용자 모델 목록이 올바르지 않아 비워 둡니다: %s", parsed_u)
        else:
            users = parsed_u
            labels = parse_user_labels(rows[USER_MODELS_KEY].value)
    _state.update(chains=chains, user_models=users, labels=labels, updated_at=updated_at,
                  loaded_at=time.monotonic())


def load_settings(db) -> None:
    """DB 값 읽기. 실패하면 지금 값을 그대로 둠 (기본 순서로 동작)."""
    try:
        _load(db)
    except Exception:  # noqa: BLE001
        log.exception("AI 모델 설정 읽기 실패 — 지금 값(없으면 기본 순서)으로 동작")
        _state["loaded_at"] = time.monotonic()


async def refresh(force: bool = False) -> None:
    """요청 시작 때 부름. 30초가 지났으면 DB 에서 다시 읽음 (여러 워커가 같은 값을 쓰게)."""
    if not force and _state["loaded_at"] is not None and time.monotonic() - _state["loaded_at"] < RELOAD_SECONDS:
        return

    def _do():
        from app.core import database

        with database.SessionLocal() as db:
            load_settings(db)

    await asyncio.to_thread(_do)


def admin_chains() -> dict[str, list[ModelRef]]:
    return _state["chains"]


def user_models() -> list[ModelRef]:
    return _state["user_models"]


def user_labels() -> dict[str, str]:
    return _state["labels"]


def updated_at() -> datetime | None:
    return _state["updated_at"]


def _upsert(db, key: str, value: Any, user_id: int | None) -> None:
    from app.models import AppSetting

    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value, updated_at=now_kst(), updated_by=user_id))
    else:
        row.value = value
        row.updated_at = now_kst()
        row.updated_by = user_id


def save_chains(db, chains: dict[str, list[ModelRef]] | None, user_id: int | None) -> None:
    """관리자 저장. None 이나 빈 값이면 설정을 지워 기본 순서로 되돌림. commit 까지 함."""
    from app.models import AppSetting

    if not chains:
        row = db.get(AppSetting, CHAINS_KEY)
        if row is not None:
            db.delete(row)
        db.commit()
        _state.update(chains={}, updated_at=None)
        return
    _upsert(db, CHAINS_KEY, {lv: [r.to_dict() for r in refs] for lv, refs in chains.items()}, user_id)
    db.commit()
    _state.update(chains=chains, updated_at=now_kst())


def save_user_models(db, models: list[ModelRef], user_id: int | None, labels: dict[str, str] | None = None) -> None:
    from app.models import AppSetting

    labels = {k: v for k, v in (labels or {}).items() if any(m.key == k for m in models)}
    if not models:
        row = db.get(AppSetting, USER_MODELS_KEY)
        if row is not None:
            db.delete(row)
    else:
        _upsert(db, USER_MODELS_KEY,
                [{**r.to_dict(), **({"label": labels[r.key]} if r.key in labels else {})} for r in models], user_id)
    db.commit()
    _state.update(user_models=list(models), labels=labels)


def set_for_test(chains: dict[str, list[ModelRef]] | None = None, users: list[ModelRef] | None = None,
                 labels: dict[str, str] | None = None) -> None:
    _state.update(chains=chains or {}, user_models=users or [], labels=labels or {}, updated_at=None,
                  loaded_at=time.monotonic())


# ---------- 모델 목록 · 이름 --------------------------------------------------------------

def catalog() -> list[dict[str, Any]]:
    from app.agents.tracing import model_catalog
    from app.services.ai.llm import key_configured

    out = []
    for m in model_catalog():
        if m["provider"] not in providers():
            continue
        ref = ModelRef(m["provider"], m["model"])
        out.append({**m, "key_configured": key_configured(m["provider"]), "demo": is_demo_model(ref),
                    "default_label": default_label(m["model"]), "label": label_for(ref)})
    return out


def _catalog_row(ref: ModelRef) -> dict[str, Any] | None:
    from app.agents.tracing import model_catalog

    return next((m for m in model_catalog() if m["provider"] == ref.provider and m["model"] == ref.model), None)


_FAST_NAME = re.compile(r"luna|haiku|mini|nano|flash", re.I)


def default_label(model: str) -> str:
    """쉬운 이름 기본값 (kitten 과 같음): 싸고 빠른 모델은 "빠른 답", 나머지는 "꼼꼼한 답"."""
    return "빠른 답" if _FAST_NAME.search(model or "") else "꼼꼼한 답"


def label_for(ref: ModelRef) -> str:
    """사용자 화면 쉬운 이름: 관리자가 입력한 이름 → 없으면 기본값."""
    return _state["labels"].get(ref.key) or default_label(ref.model)


def demo_max_input_price() -> float:
    from app.agents.config import demo_config

    v = demo_config().get("max_input_per_1m_usd")
    return float(v) if v is not None else 0.5


def is_demo_model(ref: ModelRef) -> bool:
    """공개 데모 계정이 쓸 수 있는 싼 모델: 단가표 입력 단가가 기준(기본 $0.5/100만) 이하. 단가 없으면 못 씀."""
    row = _catalog_row(ref)
    price = row.get("input_per_1m_usd") if row else None
    return price is not None and float(price) <= demo_max_input_price()


def daily_budget_usd() -> float:
    """데모 하루 비용 상한: .env AI_DAILY_BUDGET_USD → agents.yaml demo.daily_budget_usd → 1."""
    from app.agents.config import demo_config

    env = get_settings().ai_daily_budget_usd
    if env is not None:
        return float(env)
    v = demo_config().get("daily_budget_usd")
    return float(v) if v is not None else 1.0


# ---------- 시도 순서 ---------------------------------------------------------------------

def default_candidates(level: str | None) -> list[ModelRef]:
    """관리자 설정이 없을 때의 순서: AI_FALLBACK_CHAIN(없으면 openai → anthropic) × 수준별 기본 모델, 키 있는 것만."""
    from app.agents.llm import model_name_for
    from app.services.ai.llm import key_configured, resolve_chain

    out: list[ModelRef] = []
    for p in resolve_chain():
        model = model_name_for(p, level)
        if model and key_configured(p):
            ref = ModelRef(p, model)
            if ref not in out:
                out.append(ref)
    return out


# 코드 기본 1·2순위 (관리자 설정이 없을 때, 세 작업 공통) — 12/02 사용자 결정 "haiku 1순위로":
# OpenAI 가 결제 수단 없는 무료 등급이라 gpt-6-luna 토큰 한도를 여러 프로젝트가 같이 쓰면 하루 가까이 막힘.
DEFAULT_CHAIN: tuple[ModelRef, ...] = (ModelRef("anthropic", "claude-haiku-5-5"), ModelRef("openai", "gpt-6-luna"))


def fallback_candidates(level: str | None) -> list[ModelRef]:
    """관리자 설정이 없을 때(또는 관리자 1·2순위가 모두 실패했을 때)의 순서:
    코드 기본 haiku → luna (키 있는 것만) → .env 기본 순서(AI_FALLBACK_CHAIN · AGENT_MODEL_*)의 나머지."""
    from app.services.ai.llm import key_configured

    out = [r for r in DEFAULT_CHAIN if key_configured(r.provider)]
    return out + [d for d in default_candidates(level) if d not in out]


def candidate_models(level: str | None, *, user_kind: str | None = None) -> list[ModelRef]:
    """시도할 순서: 관리자 1·2순위 → (없으면) 코드 기본 haiku → luna, 키 있는 것만 → .env 기본 순서의 나머지.
    데모 사용자는 데모 허용 모델만."""
    from app.services.ai.llm import is_configured, key_configured

    if not is_configured():  # AI_PROVIDER=fallback 이거나 키가 하나도 없음 → LLM 을 부르지 않음
        return []
    picked = [r for r in admin_chains().get(level or "", []) if key_configured(r.provider)]
    out = picked + [d for d in fallback_candidates(level) if d not in picked]
    if user_kind == "demo":
        out = [r for r in out if is_demo_model(r)]
    return out


def cache_tag(choice: ModelRef | None, user_kind: str | None) -> str:
    """답변 캐시 키 꼬리표 — 모델 순서·고른 모델이 바뀌면 다른 캐시를 씀 (예전 모델 답이 나오지 않게)."""
    if choice is not None:
        return f"m:{choice.key}"
    sig = {lv: [r.key for r in candidate_models(lv, user_kind=user_kind)] for lv in CHAIN_LEVELS}
    return "c:" + hashlib.sha1(json.dumps(sig, sort_keys=True).encode()).hexdigest()[:10]


# ---------- 사용자 구분 · 권한 ------------------------------------------------------------

def _names(value: str) -> set[str]:
    return {x.strip().lower() for x in (value or "").split(",") if x.strip()}


def is_demo_user(user) -> bool:
    return bool(user is not None and (user.username or "").lower() in _names(get_settings().ai_demo_usernames))


def user_kind(user) -> str | None:
    """비용 합계용 구분: demo(공개 데모 계정) · admin(ADMIN 역할) · member(그 밖)."""
    if user is None:
        return None
    if is_demo_user(user):
        return "demo"
    role = getattr(getattr(user, "role", None), "value", getattr(user, "role", None))
    return "admin" if str(role).upper() == "ADMIN" else "member"


def is_protected_username(username: str | None) -> bool:
    """AI 설정을 바꿀 수 있는 계정 — 데모 계정이 사용자 관리로 건드리지 못하게 보호."""
    return bool(username and username.lower() in _names(get_settings().ai_settings_admins))


def can_edit(user) -> bool:
    """AI 모델 설정을 바꿀 수 있는지: ADMIN 역할 + AI_SETTINGS_ADMINS 에 있음 + 공개 데모 계정이 아님."""
    if user is None or is_demo_user(user):
        return False
    role = getattr(getattr(user, "role", None), "value", getattr(user, "role", None))
    return str(role).upper() == "ADMIN" and is_protected_username(user.username)


def usable_user_models(kind: str | None, exclude: list[ModelRef] | None = None) -> list[ModelRef]:
    """사용자가 고를 수 있는 모델: 관리자가 허용 + 키 있음 (+ 데모면 싼 모델만)."""
    from app.services.ai.llm import key_configured

    out = [m for m in user_models() if key_configured(m.provider)]
    if kind == "demo":
        out = [m for m in out if is_demo_model(m)]
    if exclude:
        out = [m for m in out if m not in exclude]
    return out


def user_model_view(ref: ModelRef) -> dict[str, Any]:
    """사용자 화면용 — 쉬운 이름 + 실제 이름 (「빠른 답 · gpt-6-luna」)."""
    return {**ref.to_dict(), "label": label_for(ref), "display": f"{label_for(ref)} · {ref.model}"}


# ---------- 데모 하루 비용 상한 ------------------------------------------------------------

def demo_cost_today_usd(db) -> float:
    """오늘(KST) 데모 계정 실행의 LLM 비용 합 (저장된 달러 비용, 없으면 단가표로 계산). 단가 모르는 호출은 0."""
    from sqlalchemy import select

    from app.agents.tracing import cost_usd
    from app.models import AgentRun, AgentStep

    start = now_kst().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.execute(
        select(AgentStep.cost_usd, AgentStep.model, AgentStep.input_tokens, AgentStep.output_tokens)
        .join(AgentRun, AgentRun.run_id == AgentStep.run_id)
        .where(AgentRun.user_kind == "demo", AgentStep.kind == "llm", AgentStep.started_at >= start)
    ).all()
    return round(sum(float(c) if c is not None else (cost_usd(m, i, o) or 0.0) for c, m, i, o in rows), 6)


def demo_budget_status(db) -> dict[str, Any]:
    limit = daily_budget_usd()
    used = demo_cost_today_usd(db)
    return {"limit_usd": limit, "used_usd": used, "exceeded": limit is not None and used >= limit}


async def demo_budget_exceeded() -> bool:
    def _do() -> bool:
        from app.core import database

        with database.SessionLocal() as db:
            return bool(demo_budget_status(db)["exceeded"])

    try:
        return await asyncio.to_thread(_do)
    except Exception:  # noqa: BLE001 — 집계 실패로 답을 막지 않음
        log.exception("데모 비용 집계 실패 — 상한 검사 건너뜀")
        return False


# ---------- 시험 호출 ---------------------------------------------------------------------

CHECK_TIMEOUT_SECONDS = 30.0
CHECK_CACHE_SECONDS = 10 * 60
CHECK_REASON = {
    "ok": "사용 가능",
    "no_key": "서버에 이 회사 키가 없음",
    "auth": "키가 잘못됐거나 권한 없음",
    "credit": "크레딧(잔액) 부족",
    "not_found": "없는 모델 이름이거나 이 키로 쓸 수 없는 모델",
    "timeout": "응답 없음(30초)",
    "rate_limit": "요청 한도 초과 — 잠시 뒤 다시 확인",
    "quota": "사용 한도를 다 씀 (몇 시간 뒤 풀림)",
    "empty": "빈 응답",
    "error": "호출 실패",
}
_KIND_FROM_LLM_ERROR = {
    "auth_failed": "auth", "forbidden": "auth", "model_not_found": "not_found", "no_credit": "credit",
    "rate_limited": "rate_limit", "quota": "quota", "timeout": "timeout", "empty_response": "empty", "not_configured": "no_key",
}
_check_cache: dict[str, dict[str, Any]] = {}


def cached_check(ref: ModelRef) -> dict[str, Any] | None:
    hit = _check_cache.get(ref.key)
    if hit and time.monotonic() - hit["_t"] < CHECK_CACHE_SECONDS:
        return {k: v for k, v in hit.items() if k != "_t"}
    return None


def clear_check_cache() -> None:
    _check_cache.clear()


def check_kind(err: Any) -> str:
    """LLMError → 상태 종류."""
    return _KIND_FROM_LLM_ERROR.get(getattr(err, "kind", ""), "error")


async def check_model(ref: ModelRef, *, force: bool = False) -> dict[str, Any]:
    """짧은 시험 호출로 키·크레딧·모델 이름을 확인. 실행 기록에는 남기지 않음."""
    from langchain_core.messages import HumanMessage

    from app.agents.llm import build_chat_model, message_text
    from app.agents.tracing import redact
    from app.services.ai.llm import error_from_exception, key_configured

    if not force:
        hit = cached_check(ref)
        if hit is not None:
            return hit

    def done(kind: str, **extra: Any) -> dict[str, Any]:
        r = {**ref.to_dict(), "ok": kind == "ok", "kind": kind, "reason": CHECK_REASON[kind],
             "checked_at": now_kst().isoformat(), **extra}
        if kind != "no_key":  # 키 문제는 서버 설정이라 기억하지 않음 (키를 넣고 바로 다시 확인할 수 있게)
            _check_cache[ref.key] = {**r, "_t": time.monotonic()}
        return r

    if ref.provider not in providers() or not key_configured(ref.provider):
        return done("no_key")
    from app.agents.llm import _tagged
    from app.agents.llm_calls import save_standalone
    from app.agents.tracing import LLMCallTracker

    # AI 호출 기록 — 시험 호출은 시스템 호출(원문 저장), 실행에 묶이지 않음
    tracker = LLMCallTracker(None, agent_id="model_check")
    settings = {"max_tokens": 16, "timeout_s": CHECK_TIMEOUT_SECONDS, "max_retries": 0}
    t0 = time.perf_counter()
    try:
        model = _tagged(build_chat_model(ref.provider, ref.model, max_tokens=16, timeout=CHECK_TIMEOUT_SECONDS),
                        ref.provider, ref.model, settings=settings, feature="model_check")
        msg = await asyncio.wait_for(model.ainvoke([HumanMessage(content="ok 라고만 답해.")],
                                                   config={"callbacks": [tracker]}),
                                     timeout=CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        await asyncio.to_thread(save_standalone, tracker.standalone, owner_type="system")
        return done("timeout", latency_ms=int((time.perf_counter() - t0) * 1000))
    except Exception as e:  # noqa: BLE001 — 제공사 오류를 종류로 나눔
        await asyncio.to_thread(save_standalone, tracker.standalone, owner_type="system")
        err = error_from_exception(e, ref.provider, ref.model)
        detail = redact(f"{err.title} — {err.body_excerpt or err.detail}", 200)
        return done(check_kind(err), detail=detail, latency_ms=int((time.perf_counter() - t0) * 1000))
    await asyncio.to_thread(save_standalone, tracker.standalone, owner_type="system")
    latency = int((time.perf_counter() - t0) * 1000)
    return done("ok" if message_text(msg) else "empty", latency_ms=latency)
