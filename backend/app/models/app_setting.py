"""운영 중에 화면에서 바꾸는 설정 (재시작 없이 바로 적용) + 환율 저장값.

- app_settings: 키·값(JSON) 한 줄씩. 지금 쓰는 키
  - llm_model_chains: 작업 종류별 AI 모델 1·2순위 (관리자 화면 「AI 모델 설정」)
  - llm_user_models: 사용자가 질문 화면에서 고를 수 있는 모델 (관리자가 허용한 것만)
- fx_rates: 한국은행 ECOS 원/달러 매매기준율 (기준일마다 1행). 화면 비용(원) 계산과 "환율 기준일" 표시에 씀.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, Date, DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("users.id", ondelete="SET NULL"), default=None)


class FxRate(Base):
    __tablename__ = "fx_rates"

    rate_date: Mapped[date] = mapped_column(Date, primary_key=True)          # 환율 기준일 (ECOS TIME)
    usd_krw: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)  # 원/미국달러 매매기준율
    source: Mapped[str] = mapped_column(String(60), nullable=False, default="한국은행 ECOS 731Y001")
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
