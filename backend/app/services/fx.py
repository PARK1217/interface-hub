"""원/달러 환율 — 한국은행 ECOS (통계 731Y001 주요국 통화의 대원화환율 · 일 · 항목 0000001 원/미국달러 매매기준율).

- 하루 두 번(09:30 · 17:30 KST)과 서버 시작 때 최근 10일 범위를 조회해 마지막 행을 fx_rates 에 저장
  (주말·공휴일은 행이 없으니 범위 조회로 해결). TIME 이 환율 기준일.
- 화면·비용 계산은 저장값을 씀. 순서: 마지막 저장값 → .env USD_KRW_RATE 고정값 → 없음(달러 표시).
- 키(ECOS_API_KEY)는 주소에 들어가므로 오류를 남길 때 주소를 쓰지 않음 (키 값 출력 금지).
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.time import now_kst

log = logging.getLogger("noahub.fx")

ECOS_URL = "https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/20/731Y001/D/{start}/{end}/0000001"
SOURCE = "한국은행 ECOS"
_CACHE_SECONDS = 600

_cache: dict[str, Any] = {"value": None, "t": None}  # t=None: 아직 읽지 않음 (0 을 쓰면 막 켜진 서버에서 10분 동안 안 읽힘)


def parse_ecos(data: dict[str, Any]) -> tuple[date, Decimal] | None:
    """ECOS 응답 → (기준일, 환율). 행이 없거나 형식이 다르면 None."""
    rows = ((data or {}).get("StatisticSearch") or {}).get("row") or []
    rows = [r for r in rows if r.get("TIME") and r.get("DATA_VALUE") not in (None, "")]
    if not rows:
        return None
    last = sorted(rows, key=lambda r: r["TIME"])[-1]
    try:
        return datetime.strptime(last["TIME"], "%Y%m%d").date(), Decimal(str(last["DATA_VALUE"]).replace(",", ""))
    except (ValueError, ArithmeticError):
        return None


async def fetch_ecos() -> tuple[date, Decimal] | None:
    """ECOS 에서 최근 10일 범위 조회 → 마지막 행. 키가 없거나 실패하면 None."""
    key = get_settings().ecos_api_key
    if not key:
        return None
    today = now_kst().date()
    url = ECOS_URL.format(key=key, start=(today - timedelta(days=10)).strftime("%Y%m%d"), end=today.strftime("%Y%m%d"))
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            r = await client.get(url)
            r.raise_for_status()
            parsed = parse_ecos(r.json())
    except Exception as e:  # noqa: BLE001 — 주소(키 포함)는 남기지 않음
        status = getattr(getattr(e, "response", None), "status_code", None)
        log.warning("ECOS 환율 조회 실패: %s%s", type(e).__name__, f" (HTTP {status})" if status else "")
        return None
    if parsed is None:
        log.warning("ECOS 환율 응답에 값이 없음 (키·통계 코드 확인)")
    return parsed


def save_rate(db, rate_date: date, usd_krw: Decimal) -> None:
    from app.models import FxRate

    row = db.get(FxRate, rate_date)
    if row is None:
        db.add(FxRate(rate_date=rate_date, usd_krw=usd_krw, source=f"{SOURCE} 731Y001", fetched_at=now_kst()))
    else:
        row.usd_krw = usd_krw
        row.fetched_at = now_kst()
    db.commit()
    _cache["t"] = None


async def refresh_rate() -> bool:
    """ECOS 조회 → 저장. 성공 여부."""
    import asyncio

    from app.core import database

    got = await fetch_ecos()
    if got is None:
        return False

    def _save():
        with database.SessionLocal() as db:
            save_rate(db, *got)

    await asyncio.to_thread(_save)
    log.info("환율 저장: %s 기준 %s 원/달러", got[0].isoformat(), got[1])
    return True


def _latest_saved() -> dict[str, Any] | None:
    from sqlalchemy import desc, select

    from app.core import database
    from app.models import FxRate

    try:
        with database.SessionLocal() as db:
            row = db.scalars(select(FxRate).order_by(desc(FxRate.rate_date)).limit(1)).first()
            if row is None:
                return None
            return {"rate": float(row.usd_krw), "date": row.rate_date.isoformat(), "source": row.source}
    except Exception as e:  # noqa: BLE001 — 테이블이 없거나 DB 문제 → 다음 대체로
        log.warning("저장된 환율 읽기 실패: %s", type(e).__name__)
        return None


def saved_rate() -> dict[str, Any] | None:
    """마지막 저장값(ECOS). 10분 기억."""
    if _cache["t"] is None or time.monotonic() - _cache["t"] >= _CACHE_SECONDS:
        _cache.update(value=_latest_saved(), t=time.monotonic())
    return _cache["value"]


def current_rate() -> dict[str, Any] | None:
    """화면·비용 계산용 환율: {rate, date(기준일|None), source}. 없으면 None (달러로 표시).
    순서: 마지막 저장값(ECOS) → .env USD_KRW_RATE."""
    saved = saved_rate()
    if saved is not None:
        return saved
    env = get_settings().usd_krw_rate
    return {"rate": float(env), "date": None, "source": ".env USD_KRW_RATE 고정값"} if env is not None else None


def current_rate_value() -> float | None:
    r = current_rate()
    return r["rate"] if r else None


def clear_cache() -> None:
    _cache.update(value=None, t=None)
