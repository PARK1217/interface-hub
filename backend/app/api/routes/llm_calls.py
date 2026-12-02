"""관리자 「AI 호출 기록」 — 호출(시도) 1번씩: 언제·누가 / 보낸 것 / 받은 것 / 출처 / 결과.

ADMIN 만 (서버에서 막음). 원문은 데모·관리자 본인·시험 호출만 저장돼 있고, 그 밖의 호출은 숫자·구조만 보입니다.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import asc, desc, func, select
from sqlalchemy.orm import Session

from app.agents.llm_calls import RAW_KEEP_DAYS
from app.api.deps import get_db, require_role
from app.core.time import now_kst
from app.models import LlmCall, PromptText, UserRole
from app.services import fx

router = APIRouter(prefix="/llm-calls", tags=["llm-calls"])

_ADMIN = [UserRole.ADMIN]


class CallRow(BaseModel):
    id: uuid.UUID
    ts: datetime
    run_id: uuid.UUID | None
    feature: str
    agent: str | None
    owner_type: str | None
    provider: str | None
    model: str | None
    rank: int
    status: str
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    cost_krw: Decimal | None
    latency_ms: int | None
    raw_kept: bool
    truncated: bool


class CallList(BaseModel):
    items: list[CallRow]
    total: int
    raw_keep_days: int = RAW_KEEP_DAYS


class CallDetail(CallRow):
    step_id: uuid.UUID | None
    response_model: str | None
    settings: dict[str, Any] | None
    system_hash: str | None
    system_prompt: str | None
    system_first_seen: datetime | None
    user_text: str | None
    user_chars: int | None
    context_refs: dict[str, Any] | None
    output_text: str | None
    output_chars: int | None
    raw_purged_at: datetime | None
    error_message: str | None
    cache_tokens: int | None
    run_calls: list[dict[str, Any]]       # 같은 실행의 호출 (시각 순) — 앞뒤 이동


def _row(c: LlmCall, rate: dict | None) -> dict[str, Any]:
    usd = float(c.cost_usd) if c.cost_usd is not None else None
    return dict(
        id=c.id, ts=c.ts, run_id=c.run_id, feature=c.feature, agent=c.agent, owner_type=c.owner_type,
        provider=c.provider, model=c.model, rank=c.rank, status=c.status, error_code=c.error_code,
        input_tokens=c.input_tokens, output_tokens=c.output_tokens, cost_usd=usd,
        cost_krw=Decimal(str(round(usd * rate["rate"], 2))) if usd is not None and rate else None,
        latency_ms=c.latency_ms, raw_kept=c.raw_kept, truncated=c.truncated,
    )


@router.get("", response_model=CallList)
def list_calls(
    period: Literal["today", "7d", "30d", "all"] = "7d",
    feature: str | None = None,
    owner_type: str | None = None,
    model: str | None = None,
    status: Literal["ok", "error"] | None = None,
    fallback: bool = False,                 # 2순위 이하 시도만
    run_id: uuid.UUID | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    _=Depends(require_role(_ADMIN)),
) -> CallList:
    """호출 목록 (최근 순) + 거르기."""
    stmt = select(LlmCall)
    if period != "all":
        now = now_kst()
        since = now.replace(hour=0, minute=0, second=0, microsecond=0) if period == "today" else (
            now - timedelta(days=7 if period == "7d" else 30))
        stmt = stmt.where(LlmCall.ts >= since)
    if feature:
        stmt = stmt.where(LlmCall.feature == feature)
    if owner_type:
        stmt = stmt.where(LlmCall.owner_type == owner_type)
    if model:
        stmt = stmt.where(LlmCall.model == model)
    if status:
        stmt = stmt.where(LlmCall.status == status)
    if fallback:
        stmt = stmt.where(LlmCall.rank > 1)
    if run_id:
        stmt = stmt.where(LlmCall.run_id == run_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(desc(LlmCall.ts)).limit(limit).offset(offset)).all()
    rate = fx.current_rate()
    return CallList(items=[CallRow(**_row(c, rate)) for c in rows], total=int(total))


@router.get("/by-step/{step_id}")
def call_for_step(step_id: uuid.UUID, db: Session = Depends(get_db), _=Depends(require_role(_ADMIN))) -> dict:
    """실행 기록의 LLM 단계 → 호출 id (실행 상세에서 호출 상세로 이동)."""
    c = db.scalars(select(LlmCall).where(LlmCall.step_id == step_id)).first()
    if c is None:
        raise HTTPException(status_code=404, detail="call not found")
    return {"id": str(c.id)}


@router.get("/{call_id}", response_model=CallDetail)
def get_call(call_id: uuid.UUID, db: Session = Depends(get_db), _=Depends(require_role(_ADMIN))) -> CallDetail:
    c = db.get(LlmCall, call_id)
    if c is None:
        raise HTTPException(status_code=404, detail="call not found")
    pt = db.get(PromptText, c.system_hash) if c.system_hash else None
    siblings = []
    if c.run_id is not None:
        siblings = [
            {"id": str(x.id), "agent": x.agent, "model": x.model, "rank": x.rank, "status": x.status}
            for x in db.scalars(select(LlmCall).where(LlmCall.run_id == c.run_id).order_by(asc(LlmCall.ts))).all()
        ]
    return CallDetail(
        **_row(c, fx.current_rate()), step_id=c.step_id, response_model=c.response_model, settings=c.settings,
        system_hash=c.system_hash, system_prompt=pt.text if pt else None, system_first_seen=pt.first_seen if pt else None,
        user_text=c.user_text, user_chars=c.user_chars, context_refs=c.context_refs, output_text=c.output_text,
        output_chars=c.output_chars, raw_purged_at=c.raw_purged_at, error_message=c.error_message,
        cache_tokens=c.cache_tokens, run_calls=siblings,
    )
