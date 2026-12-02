"""에이전트 실행 기록 (백오피스) — 요청 목록 · 실행 흐름 · 단계별 펼쳐 보기 · 에이전트/모델별 사용량.

권한: 감사 로그와 같음 (ADMIN · VIEWER). 다른 사용자의 질문 요약이 보이기 때문에 OPERATOR 는 제외.
토큰 수·비용($·원)은 관리자(ADMIN)에게만 — VIEWER 응답에서는 빼고(None), 사용량 합계 API 는 ADMIN 전용 (12/02 사용자 결정).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, desc, func, select
from sqlalchemy.orm import Session

from app.agents.tracing import cost_usd
from app.api.deps import get_db, require_role
from app.core.time import now_kst
from app.models import AgentRun, AgentStep, UserRole
from app.services import fx

router = APIRouter(prefix="/agent-runs", tags=["agent-runs"])

USER_KIND_LABELS = {"admin": "관리자", "member": "회원", "demo": "데모"}

_VIEW_ROLES = [UserRole.ADMIN, UserRole.VIEWER]
_COST_ROLES = [UserRole.ADMIN]  # 토큰·비용을 볼 수 있는 역할


def _is_admin(user) -> bool:
    return getattr(user, "role", None) == UserRole.ADMIN


def _hide_run_costs(r: RunOut) -> RunOut:
    return r.model_copy(update={"total_input_tokens": None, "total_output_tokens": None, "total_cost_krw": None,
                                "total_cost_usd": None, "unpriced_llm_calls": None})


def _hide_step_costs(s: StepOut) -> StepOut:
    return s.model_copy(update={"input_tokens": None, "output_tokens": None, "cost_krw": None, "cost_usd": None})

# 그래프 노드 → 한국어 이름 (README·화면 공용)
NODE_LABELS = {
    "guard": "앞단 가드",
    "router": "안내 에이전트",
    "stats_agent": "통계 분석",
    "config_agent": "설정 점검",
    "case_agent": "장애 사례 검색",
    "rca_agent": "장애 원인 분석",
    "clarify": "되묻기",
    "finalize": "마무리",
}


class RunOut(BaseModel):
    run_id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    entry: str
    user_ref: str | None
    user_kind: str | None = None      # admin | member | demo
    chosen_model: str | None = None   # 사용자가 고른 모델 (없으면 관리자 1순위)
    request_summary: str | None
    route: str | None
    status: str
    outcome: str | None
    total_input_tokens: int | None    # 관리자가 아니면 None (토큰·비용은 관리자만)
    total_output_tokens: int | None
    total_cost_krw: Decimal | None    # = 달러 비용 × 화면 기준 환율 (환율·단가가 없으면 None)
    duration_ms: int | None
    llm_calls: int = 0
    unpriced_llm_calls: int | None = 0  # 토큰은 있는데 단가표에 없는 모델의 호출 수 → "단가 없음"
    total_cost_usd: float | None = None  # 환율이 없어도 달러로 보여 줌. 단가 모르는 호출이 있으면 None
    error: str | None


class StepOut(BaseModel):
    step_id: uuid.UUID
    parent_step_id: uuid.UUID | None
    seq: int
    kind: str
    name: str
    agent_id: str | None
    model: str | None
    input_summary: str | None
    output_summary: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_krw: Decimal | None
    cost_usd: float | None = None
    latency_ms: int | None
    started_at: datetime
    error: str | None


class RunDetail(BaseModel):
    run: RunOut
    steps: list[StepOut]
    path: list[str]               # 지나간 그래프 노드 (순서대로)


class UsageRow(BaseModel):
    agent_id: str | None = None
    model: str | None = None
    user_kind: str | None = None
    calls: int
    input_tokens: int
    output_tokens: int
    cost_krw: Decimal | None      # = cost_usd × 기준 환율. 환율이 없거나 단가를 모르면 None
    unpriced_calls: int           # 토큰은 있는데 단가표에 없는 모델의 호출 수 → "단가 없음"
    cost_usd: float | None = None  # 단가를 아는 호출만 합산. 전부 모르면 None


class FxOut(BaseModel):
    rate: float
    date: str | None              # 환율 기준일 (ECOS). .env 고정값이면 None
    source: str


class DemoBudgetOut(BaseModel):
    limit_usd: float | None
    used_usd: float               # 오늘(KST) 데모 계정 비용
    exceeded: bool


class UsageOut(BaseModel):
    period: str
    since: datetime
    runs: int
    rows: list[UsageRow]          # 에이전트 × 모델
    by_model: list[UsageRow] = []
    by_agent: list[UsageRow] = []
    by_user_kind: list[UsageRow] = []
    total_input_tokens: int
    total_output_tokens: int
    total_cost_krw: Decimal | None
    total_cost_usd: float = 0.0   # 단가를 아는 호출만 합산
    unpriced_calls: int = 0
    fx: FxOut | None = None       # 원화 계산에 쓴 환율 (없으면 달러로만 표시)
    demo_budget: DemoBudgetOut | None = None


def _llm_counts(db: Session, run_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int, float | None]]:
    """요청별 (LLM 호출 수, 단가 없는 호출 수, 달러 비용 — 단가 모르는 호출이 있으면 None)."""
    if not run_ids:
        return {}
    rows = db.execute(
        select(AgentStep.run_id, AgentStep.model, AgentStep.input_tokens, AgentStep.output_tokens, AgentStep.cost_usd)
        .where(AgentStep.run_id.in_(run_ids))
        .where(AgentStep.kind == "llm")
    ).all()
    out: dict[uuid.UUID, list] = {}
    for run_id, model, inp, outp, saved in rows:
        acc = out.setdefault(run_id, [0, 0, 0.0])
        acc[0] += 1
        usd = _step_usd(saved, model, inp, outp)
        if usd is None and inp is not None:
            acc[1] += 1
        acc[2] = None if usd is None or acc[2] is None else acc[2] + usd
    return {k: (v[0], v[1], v[2]) for k, v in out.items()}


def _step_usd(saved: Decimal | None, model: str | None, inp: int | None, outp: int | None) -> float | None:
    """저장된 달러 비용(2026-12 이후) → 없으면 단가표로 계산 (예전 기록)."""
    return float(saved) if saved is not None else cost_usd(model, inp, outp)


def _krw(usd: float | None, rate: dict | None) -> Decimal | None:
    if usd is None or rate is None:
        return None
    return Decimal(str(round(usd * rate["rate"], 2)))


def _run_out(r: AgentRun, counts: dict[uuid.UUID, tuple[int, int, float | None]], rate: dict | None) -> RunOut:
    dur = int((r.finished_at - r.started_at).total_seconds() * 1000) if r.finished_at and r.started_at else None
    calls, unpriced, usd = counts.get(r.run_id, (0, 0, 0.0))
    return RunOut(
        run_id=r.run_id, started_at=r.started_at, finished_at=r.finished_at, entry=r.entry, user_ref=r.user_ref,
        user_kind=r.user_kind, chosen_model=r.chosen_model,
        request_summary=r.request_summary, route=r.route, status=r.status, outcome=r.outcome,
        total_input_tokens=r.total_input_tokens, total_output_tokens=r.total_output_tokens,
        total_cost_krw=_krw(usd, rate), duration_ms=dur, llm_calls=calls, unpriced_llm_calls=unpriced,
        total_cost_usd=usd, error=r.error,
    )


@router.get("", response_model=list[RunOut])
def list_runs(
    route: str | None = None,
    status: str | None = None,
    entry: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user=Depends(require_role(_VIEW_ROLES)),
) -> list[RunOut]:
    """요청 목록 (최근 순)."""
    stmt = select(AgentRun)
    if route:
        stmt = stmt.where(AgentRun.route == route)
    if status:
        stmt = stmt.where(AgentRun.status == status)
    if entry:
        stmt = stmt.where(AgentRun.entry == entry)
    runs = db.scalars(stmt.order_by(desc(AgentRun.started_at)).limit(limit).offset(offset)).all()
    counts = _llm_counts(db, [r.run_id for r in runs])
    rate = fx.current_rate()
    out = [_run_out(r, counts, rate) for r in runs]
    return out if _is_admin(user) else [_hide_run_costs(r) for r in out]


def _since(period: str) -> datetime:
    now = now_kst()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        return midnight
    if period == "month":
        return midnight.replace(day=1)
    return now - timedelta(days=7 if period == "7d" else 30)


def _group(base: list[dict], keys: tuple[str, ...], rate: dict | None) -> list[UsageRow]:
    """(에이전트, 모델, 사용자 구분) 기본 행을 keys 기준으로 묶음. 비용은 단가를 아는 호출만 더함."""
    acc: dict[tuple, dict] = {}
    for r in base:
        k = tuple(r[x] for x in keys)
        g = acc.setdefault(k, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "usd": None, "unpriced": 0})
        g["calls"] += r["calls"]
        g["input_tokens"] += r["input_tokens"]
        g["output_tokens"] += r["output_tokens"]
        g["unpriced"] += r["unpriced"]
        if r["usd"] is not None:
            g["usd"] = (g["usd"] or 0.0) + r["usd"]
    out = [
        UsageRow(**dict(zip(keys, k, strict=True)), calls=g["calls"], input_tokens=g["input_tokens"],
                 output_tokens=g["output_tokens"], cost_usd=None if g["usd"] is None else round(g["usd"], 6),
                 cost_krw=_krw(g["usd"], rate), unpriced_calls=g["unpriced"])
        for k, g in acc.items()
    ]
    return sorted(out, key=lambda x: (-(x.cost_usd or 0), -x.input_tokens))


@router.get("/usage", response_model=UsageOut)
def usage(
    period: Literal["today", "month", "7d", "30d"] = "7d",
    db: Session = Depends(get_db),
    _=Depends(require_role(_COST_ROLES)),
) -> UsageOut:
    """LLM 토큰·비용 합계 (오늘 / 이번 달 / 7일 / 30일) — 에이전트×모델 · 모델별 · 기능별 · 사용자 구분별.
    비용(달러)은 단가표, 원화는 달러 × 기준 환율(ECOS → USD_KRW_RATE). 데모 하루 상한 대비 오늘 사용액도 함께."""
    since = _since(period)
    # 저장된 달러 비용(2026-12 이후)은 그대로 더하고, 없는 예전 기록만 단가표로 계산
    unsaved = AgentStep.cost_usd.is_(None)
    with_tokens = func.sum(case((unsaved & AgentStep.input_tokens.is_not(None), 1), else_=0))
    rows = db.execute(
        select(
            AgentStep.agent_id, AgentStep.model, AgentRun.user_kind, func.count(AgentStep.step_id),
            func.coalesce(func.sum(AgentStep.input_tokens), 0), func.coalesce(func.sum(AgentStep.output_tokens), 0),
            func.sum(AgentStep.cost_usd),
            func.coalesce(func.sum(case((unsaved, AgentStep.input_tokens), else_=0)), 0),
            func.coalesce(func.sum(case((unsaved, AgentStep.output_tokens), else_=0)), 0),
            with_tokens,
        )
        .join(AgentRun, AgentRun.run_id == AgentStep.run_id)
        .where(AgentStep.kind == "llm")
        .where(AgentStep.started_at >= since)
        .group_by(AgentStep.agent_id, AgentStep.model, AgentRun.user_kind)
    ).all()
    base = []
    for agent_id, model, kind, calls, tin, tout, saved, tin_old, tout_old, n_old in rows:
        old = cost_usd(model, int(tin_old), int(tout_old)) if int(n_old or 0) else 0.0
        if old is None:  # 예전 기록 중 단가를 모르는 호출
            usd = float(saved) if saved is not None else None
        else:
            usd = (float(saved) if saved is not None else 0.0) + old
        base.append({"agent_id": agent_id, "model": model, "user_kind": kind, "calls": int(calls),
                     "input_tokens": int(tin), "output_tokens": int(tout), "usd": usd,
                     "unpriced": int(n_old or 0) if old is None else 0})
    rate = fx.current_rate()
    from app.agents.model_settings import demo_budget_status

    runs = db.scalar(select(func.count(AgentRun.run_id)).where(AgentRun.started_at >= since)) or 0
    total_usd = sum(r["usd"] for r in base if r["usd"] is not None)
    return UsageOut(
        period=period, since=since, runs=int(runs),
        rows=_group(base, ("agent_id", "model"), rate),
        by_model=_group(base, ("model",), rate),
        by_agent=_group(base, ("agent_id",), rate),
        by_user_kind=_group(base, ("user_kind",), rate),
        total_input_tokens=sum(r["input_tokens"] for r in base),
        total_output_tokens=sum(r["output_tokens"] for r in base),
        total_cost_usd=round(total_usd, 6),
        total_cost_krw=_krw(total_usd, rate),
        unpriced_calls=sum(r["unpriced"] for r in base),
        fx=FxOut(**rate) if rate else None,
        demo_budget=DemoBudgetOut(**demo_budget_status(db)),
    )


def mermaid_ko() -> str:
    """LangGraph draw_mermaid() 결과에 한국어 노드 이름을 붙인 것."""
    from app.agents.graph import mermaid

    text = mermaid()
    for node, label in NODE_LABELS.items():
        text = text.replace(f"\t{node}({node})", f"\t{node}({label})")
    return text.replace("<p>__start__</p>", "<p>요청</p>").replace("<p>__end__</p>", "<p>응답</p>")


@router.get("/graph")
def graph_mermaid(_=Depends(require_role(_VIEW_ROLES))) -> dict:
    """에이전트 구성도 (mermaid) + 노드 이름."""
    return {"mermaid": mermaid_ko(), "labels": NODE_LABELS}


@router.get("/{run_id}", response_model=RunDetail)
def get_run(
    run_id: uuid.UUID,
    db: Session = Depends(get_db),
    user=Depends(require_role(_VIEW_ROLES)),
) -> RunDetail:
    """실행 흐름 + 단계별 펼쳐 보기."""
    run = db.get(AgentRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    steps = db.scalars(select(AgentStep).where(AgentStep.run_id == run_id).order_by(AgentStep.seq)).all()
    path: list[str] = ["__start__"]
    for s in steps:
        node = {"guard": "guard", "router": "router", "finalize": "finalize"}.get(s.kind)
        if s.kind == "agent":
            node = s.name
        if node and node not in path:
            path.append(node)
    path.append("__end__")
    counts = _llm_counts(db, [run.run_id])
    rate = fx.current_rate()
    step_out = []
    for s in steps:
        so = StepOut.model_validate(s, from_attributes=True)
        so.cost_krw = None
        if s.kind == "llm":
            so.cost_usd = _step_usd(s.cost_usd, s.model, s.input_tokens, s.output_tokens)
            so.cost_krw = _krw(so.cost_usd, rate)
        step_out.append(so)
    run_out = _run_out(run, counts, rate)
    if not _is_admin(user):
        run_out, step_out = _hide_run_costs(run_out), [_hide_step_costs(x) for x in step_out]
    return RunDetail(run=run_out, steps=step_out, path=path)
