"""AI 호출 기록 (공통 작업 8) — LLM 시도 1번 = 1줄 (실패·2순위 시도 포함). 기준 모양: Latent llm_calls + prompt_texts.

원문(보낸 사용자 프롬프트·받은 출력)은 데모 계정·관리자 본인·시스템(시험 호출) 호출만 가려서 30일 저장하고,
다른 계정의 실제 업무 질문은 숫자·구조만 남깁니다 (raw_kept=False → user_text·output_text NULL, 크기만).
시스템 프롬프트(우리가 쓴 지시문)는 모든 호출에서 버전(해시)별로 prompt_texts 에 한 번만 저장합니다.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class PromptText(Base):
    __tablename__ = "prompt_texts"

    hash: Mapped[str] = mapped_column(String(64), primary_key=True)      # sha256 hex
    agent: Mapped[str | None] = mapped_column(String(40), default=None)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class LlmCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # 연결 — 시험 호출은 실행이 없어 NULL
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("agent_runs.run_id", ondelete="SET NULL"), default=None, index=True)
    step_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, default=None, index=True)
    # 누가·무엇
    agent: Mapped[str | None] = mapped_column(String(40), default=None)
    feature: Mapped[str] = mapped_column(String(30), nullable=False)          # chat | incident | model_check
    owner_type: Mapped[str | None] = mapped_column(String(10), default=None)  # admin | member | demo | system
    # 모델
    provider: Mapped[str | None] = mapped_column(String(20), default=None)
    model: Mapped[str | None] = mapped_column(String(120), default=None)          # 요청한 모델
    response_model: Mapped[str | None] = mapped_column(String(120), default=None)  # 응답이 알려 준 이름(스냅샷)
    rank: Mapped[int] = mapped_column(Integer, nullable=False, default=1)         # 몇 순위 시도
    settings: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)   # max_tokens · timeout · 온도
    # 보낸 것
    system_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    raw_kept: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # 원문을 저장했는지
    user_text: Mapped[str | None] = mapped_column(Text, default=None)               # 가림 · 64KB · 30일
    user_chars: Mapped[int | None] = mapped_column(Integer, default=None)
    context_refs: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)  # 근거 도구·결과 크기·출처 장애
    # 받은 것
    output_text: Mapped[str | None] = mapped_column(Text, default=None)
    output_chars: Mapped[int | None] = mapped_column(Integer, default=None)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    # 결과
    status: Mapped[str] = mapped_column(String(10), nullable=False)               # ok | error
    error_code: Mapped[str | None] = mapped_column(String(20), default=None, index=True)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)         # 가림 · 2KB
    latency_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    input_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    output_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cache_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), default=None)

    __table_args__ = (Index("idx_llm_calls_ts", ts.desc()),)
