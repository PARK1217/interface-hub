"""AI 호출 기록 (공통 작업 8) — 호출 1번(시도 1번)을 llm_calls 1줄로 남기는 규칙.

- 원문 저장 대상: 데모 계정 · 관리자 본인 · 시스템(시험 호출). 그 밖의 계정은 숫자·구조만 (raw_kept=False)
- 원문은 개인정보·키를 가린 뒤 64KB 상한(잘림 표시). 오류 원문은 모든 호출에서 가려서 2KB
- 시스템 프롬프트는 sha256 해시로 prompt_texts 에 한 번만 (우리가 쓴 지시문이라 모든 호출에서 저장)
- 원문은 30일 뒤 지움(purge_old_raw, 스케줄러 매일) — 숫자·구조는 계속
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.time import now_kst

log = logging.getLogger("noahub.agents.llm_calls")

RAW_MAX_BYTES = 64 * 1024
ERROR_MAX_CHARS = 2000
RAW_KEEP_DAYS = 30
RAW_OWNER_TYPES = {"demo", "admin", "system"}  # 원문을 남기는 사용자 구분

# LLMError.kind → error_code (기준 모양: no_credit / rate_limited / quota / timeout / no_model / bad_key / error)
_ERROR_CODE = {
    "no_credit": "no_credit", "quota": "quota", "rate_limited": "rate_limited", "timeout": "timeout",
    "model_not_found": "no_model", "auth_failed": "bad_key", "forbidden": "bad_key",
    "empty_response": "empty", "not_configured": "no_key",
}

# 원문 가림 — tracing.redact 와 같은 규칙 + 계좌번호. 줄바꿈·길이는 그대로 둠 (원문 보기용)
_MASKS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+/=]+"), "Bearer [가림]"),
    (re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\s*[:=]\s*\S+"), r"\1=[가림]"),
    (re.compile(r"\b(sk|sk-ant|sk-proj)-[A-Za-z0-9_\-]{8,}"), "[키 가림]"),
    (re.compile(r"\b(org|proj|acct)[-_][A-Za-z0-9]{10,}"), r"\1-[계정 id 가림]"),  # OpenAI 조직·프로젝트 id
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "[이메일 가림]"),
    (re.compile(r"\b\d{6}-?[1-4]\d{6}\b"), "[주민번호 가림]"),
    (re.compile(r"\b01[016789][-\s]?\d{3,4}[-\s]?\d{4}\b"), "[전화번호 가림]"),
    (re.compile(r"\b\d{3,6}-\d{2,6}-\d{4,8}(?:-\d{1,3})?\b"), "[계좌번호 가림]"),
    (re.compile(r"\b\d{2,3}-\d{3,4}-\d{4}\b"), "[전화번호 가림]"),
    (re.compile(r"\b[A-Za-z0-9+/=_\-]{40,}\b"), "[긴 토큰 가림]"),
]


def mask(text: Any) -> str | None:
    """개인정보·키 가리기 (원문 형태는 유지)."""
    if text is None:
        return None
    s = str(text)
    for pat, repl in _MASKS:
        s = pat.sub(repl, s)
    return s


def cap(text: str | None, limit: int = RAW_MAX_BYTES) -> tuple[str | None, bool]:
    """UTF-8 바이트 상한. 넘으면 자르고 표시 (True)."""
    if text is None:
        return None, False
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text, False
    return b[:limit].decode("utf-8", errors="ignore") + "\n…[잘림: 64KB 상한]", True


def prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def error_code_of(exc: BaseException | None, provider: str | None, model: str | None) -> str | None:
    if exc is None:
        return None
    from app.services.ai.llm import error_from_exception

    return _ERROR_CODE.get(error_from_exception(exc, provider or "", model).kind, "error")


def error_message_of(exc: BaseException | None) -> str | None:
    if exc is None:
        return None
    msg = mask(f"{type(exc).__name__}: {exc}") or ""
    return msg[:ERROR_MAX_CHARS] + ("…" if len(msg) > ERROR_MAX_CHARS else "")


@dataclass
class LLMCallRecord:
    """호출 1번의 기록 (메모리) — 실행이 끝날 때 한 번에 저장."""

    feature: str
    agent: str | None
    provider: str | None
    model: str | None
    rank: int = 1
    settings: dict[str, Any] | None = None
    system_text: str | None = None
    user_text: str | None = None
    output_text: str | None = None
    response_model: str | None = None
    status: str = "ok"
    error_code: str | None = None
    error_message: str | None = None
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_tokens: int | None = None
    cost_usd: float | None = None
    step_id: uuid.UUID | None = None
    context_refs: dict[str, Any] | None = None
    ts: datetime = field(default_factory=now_kst)
    id: uuid.UUID = field(default_factory=uuid.uuid4)


def to_rows(records: list[LLMCallRecord], *, run_id: uuid.UUID | None, owner_type: str | None,
            sources: list[dict] | None = None):
    """LLMCallRecord → (LlmCall 행들, {해시: (agent, 시스템 프롬프트)})."""
    from app.models import LlmCall

    keep = owner_type in RAW_OWNER_TYPES
    rows, prompts = [], {}
    for r in records:
        sys_hash = None
        if r.system_text:
            sys_hash = prompt_hash(r.system_text)
            prompts[sys_hash] = (r.agent, r.system_text)
        user, t1 = cap(mask(r.user_text)) if keep else (None, False)
        out, t2 = cap(mask(r.output_text)) if keep else (None, False)
        refs = dict(r.context_refs or {})
        if sources:
            refs["sources"] = sources
        rows.append(LlmCall(
            id=r.id, ts=r.ts, run_id=run_id, step_id=r.step_id, agent=r.agent, feature=r.feature,
            owner_type=owner_type, provider=r.provider, model=r.model, response_model=r.response_model,
            rank=r.rank, settings=r.settings, system_hash=sys_hash, raw_kept=keep,
            user_text=user, user_chars=len(r.user_text) if r.user_text is not None else None,
            context_refs=refs or None, output_text=out,
            output_chars=len(r.output_text) if r.output_text is not None else None,
            truncated=t1 or t2, status=r.status, error_code=r.error_code, error_message=r.error_message,
            latency_ms=r.latency_ms, input_tokens=r.input_tokens, output_tokens=r.output_tokens,
            cache_tokens=r.cache_tokens,
            cost_usd=None if r.cost_usd is None else Decimal(str(round(r.cost_usd, 6))),
        ))
    return rows, prompts


def save(db, records: list[LLMCallRecord], *, run_id: uuid.UUID | None, owner_type: str | None,
         sources: list[dict] | None = None) -> None:
    """llm_calls + prompt_texts 저장 (commit 은 부른 쪽)."""
    from app.models import PromptText

    if not records:
        return
    rows, prompts = to_rows(records, run_id=run_id, owner_type=owner_type, sources=sources)
    now = now_kst()
    for h, (agent, text) in prompts.items():
        pt = db.get(PromptText, h)
        if pt is None:
            db.add(PromptText(hash=h, agent=agent, text=text, first_seen=now, last_seen=now))
        else:
            pt.last_seen = now
    db.add_all(rows)


def save_standalone(records: list[LLMCallRecord], *, owner_type: str) -> None:
    """실행에 묶이지 않는 호출(시험 호출) 저장. 실패해도 조용히 (기록 때문에 기능이 멈추지 않게)."""
    from app.core import database

    try:
        with database.SessionLocal() as db:
            save(db, records, run_id=None, owner_type=owner_type)
            db.commit()
    except Exception:  # noqa: BLE001
        log.exception("llm_calls 기록 실패 (시험 호출) — 기능은 정상")


def purge_old_raw(db, days: int = RAW_KEEP_DAYS) -> int:
    """원문(user_text·output_text)을 days 일 뒤 지움. 숫자·구조·오류 원문(가림)은 남김. 지운 줄 수."""
    from sqlalchemy import update

    from app.models import LlmCall

    cutoff = now_kst() - timedelta(days=days)
    res = db.execute(
        update(LlmCall)
        .where(LlmCall.ts < cutoff, LlmCall.raw_purged_at.is_(None), LlmCall.raw_kept.is_(True))
        .values(user_text=None, output_text=None, raw_purged_at=now_kst())
    )
    db.commit()
    return int(res.rowcount or 0)
