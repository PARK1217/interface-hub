"""LangGraph 상태."""

from __future__ import annotations

from typing import Any, TypedDict

from app.agents.tracing import StepRecord, Tracer


class AgentState(TypedDict, total=False):
    # 입력
    entry: str                     # chat | incident
    question: str
    top_k: int
    incident_id: int | None
    actor_user_id: int | None
    actor_username: str | None
    user_kind: str | None          # admin | member | demo (공개 데모 계정)
    model_choice: Any              # 사용자가 고른 모델 (model_settings.ModelRef) — 없으면 관리자 1순위
    tracer: Tracer
    # 가드
    rule_intent: str
    qhash: str
    cache_key: str                 # 답변 캐시 키 = qhash + 모델 꼬리표
    provider: str
    model: str | None
    guard: str | None              # short_question | repeat_failure | cache — 걸린 가드
    hit_cache: bool
    # 라우터
    intent: str
    route: str                     # 일한 에이전트 id (guard 에 걸리면 "guard")
    route_method: str
    router_step: StepRecord
    # 결과
    response: dict[str, Any]
    cacheable: bool                # LLM 성공 답만 캐시 (전환 전과 같음)
    error: str | None
