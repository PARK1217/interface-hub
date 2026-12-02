"""관리자 화면 「AI 모델 설정」 — 작업 종류별 1·2순위 · 키 상태(시험 호출) · 사용자에게 보여 줄 모델.

권한
- 보기·상태 확인(10분 기억된 결과 또는 새 시험 호출): ADMIN 역할 (공개 데모 관리자 포함)
- 저장·「다시 확인」(기억 무시): ADMIN + .env AI_SETTINGS_ADMINS 에 있는 계정 (공개 데모 계정 제외)
- 키 값은 내보내지 않음 (있음/없음만)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents import model_settings as ms
from app.api.deps import get_db, require_role
from app.models import User, UserRole
from app.services.ai.llm import key_configured
from app.services.audit import record_audit

router = APIRouter(prefix="/admin/ai-models", tags=["ai-models"])

_ADMIN = [UserRole.ADMIN]


class CheckIn(BaseModel):
    provider: str
    model: str
    force: bool = False


class ChainsIn(BaseModel):
    chains: dict | None = None     # {"fast": [{provider, model}, ...], ...} · null 이면 기본 순서로 되돌림


class UserModelsIn(BaseModel):
    models: list[dict]


def _view(user: User) -> dict:
    chains = ms.admin_chains()
    levels = []
    for lv in ms.CHAIN_LEVELS:
        effective = ms.candidate_models(lv)
        levels.append({
            "level": lv,
            "label": ms.LEVEL_LABELS[lv],
            "agents": ms.LEVEL_AGENTS[lv],
            "saved": [r.to_dict() for r in chains.get(lv, [])] or None,
            "effective": [r.to_dict() for r in effective],
            "default_chain": [r.to_dict() for r in ms.fallback_candidates(lv)],
            "checks": [ms.cached_check(r) for r in effective[: ms.MAX_CHAIN_LENGTH]],
        })
    users = ms.user_models()
    return {
        "levels": levels,
        "catalog": ms.catalog(),
        "providers": [{"provider": p, "key_configured": key_configured(p)} for p in ms.providers()],
        "user_models": [{**ms.user_model_view(m), "demo": ms.is_demo_model(m), "check": ms.cached_check(m),
                         "custom_label": m.key in ms.user_labels()} for m in users],
        "updated_at": ms.updated_at().isoformat() if ms.updated_at() else None,
        "can_edit": ms.can_edit(user),
        "is_demo_account": ms.is_demo_user(user),
        "demo_daily_budget_usd": ms.daily_budget_usd(),
        "demo_max_input_per_1m_usd": ms.demo_max_input_price(),
    }


def _require_editor(user: User) -> None:
    if not ms.can_edit(user):
        raise HTTPException(
            status_code=403,
            detail="AI 모델 설정은 지정된 관리자 계정만 바꿀 수 있어요 (공개 데모 계정은 보기만 — .env AI_SETTINGS_ADMINS).",
        )


@router.get("")
async def get_models(user: User = Depends(require_role(_ADMIN))) -> dict:
    await ms.refresh()
    return _view(user)


@router.post("/check")
async def check(payload: CheckIn, user: User = Depends(require_role(_ADMIN))) -> dict:
    """모델 1개 시험 호출. force(기억 무시)는 설정을 바꿀 수 있는 계정만 — 공개 계정이 비용을 계속 쓰지 못하게."""
    ref = ms.parse_model_ref({"provider": payload.provider, "model": payload.model})
    if isinstance(ref, str):
        raise HTTPException(status_code=400, detail=ref)
    return await ms.check_model(ref, force=payload.force and ms.can_edit(user))


async def _verify(refs: list[ms.ModelRef]) -> list[str]:
    failed = []
    for r in refs:
        c = await ms.check_model(r)
        if not c["ok"]:
            failed.append(f"{r.provider}:{r.model} — {c['reason']}")
    return failed


@router.put("")
async def save_chains(payload: ChainsIn, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_role(_ADMIN))) -> dict:
    """작업 종류별 1·2순위 저장. 저장 전 모델마다 시험 호출(10분 기억 사용) — 하나라도 실패면 저장하지 않음."""
    _require_editor(user)
    before = {lv: [r.key for r in refs] for lv, refs in ms.admin_chains().items()}
    if not payload.chains:
        ms.save_chains(db, None, user.id)
        record_audit(db, actor=user, action="ai_models.reset", resource_type="app_settings",
                     resource_id=ms.CHAINS_KEY, before=before, after=None, request=request)
        return _view(user)
    parsed = ms.parse_chains(payload.chains)
    if isinstance(parsed, str):
        raise HTTPException(status_code=400, detail=parsed)
    failed = await _verify([r for refs in parsed.values() for r in refs])
    if failed:
        raise HTTPException(status_code=400, detail=f"쓸 수 없는 모델이 있어 저장하지 않았어요: {' / '.join(failed)}")
    ms.save_chains(db, parsed, user.id)
    record_audit(db, actor=user, action="ai_models.update", resource_type="app_settings", resource_id=ms.CHAINS_KEY,
                 before=before, after={lv: [r.key for r in refs] for lv, refs in parsed.items()}, request=request)
    return _view(user)


@router.put("/user-models")
async def save_user_models(payload: UserModelsIn, request: Request, db: Session = Depends(get_db),
                           user: User = Depends(require_role(_ADMIN))) -> dict:
    """사용자가 질문 화면에서 고를 수 있는 모델. 확인된 모델만 저장."""
    _require_editor(user)
    parsed = ms.parse_user_models(payload.models)
    if isinstance(parsed, str):
        raise HTTPException(status_code=400, detail=parsed)
    failed = await _verify(parsed)
    if failed:
        raise HTTPException(status_code=400, detail=f"쓸 수 없는 모델이 있어 저장하지 않았어요: {' / '.join(failed)}")
    before = [r.key for r in ms.user_models()]
    ms.save_user_models(db, parsed, user.id, labels=ms.parse_user_labels(payload.models))
    record_audit(db, actor=user, action="ai_models.user_models", resource_type="app_settings",
                 resource_id=ms.USER_MODELS_KEY, before={"models": before},
                 after={"models": [r.key for r in parsed]}, request=request)
    return _view(user)
