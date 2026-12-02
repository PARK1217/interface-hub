from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.routes import (
    agent_runs,
    ai,
    ai_models,
    alert_rules,
    audit_logs,
    auth,
    call_logs,
    executions,
    incidents,
    interfaces,
    llm_calls,
    monitoring,
    performance,
    sla,
    users,
)
from app.core.config import get_settings
from app.core.database import init_db
from app.services.scheduler import start_scheduler, stop_scheduler

settings = get_settings()
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
log = logging.getLogger("noahub")


def _warm_llm_imports() -> None:
    """langchain_openai · langchain_anthropic 은 처음 import 할 때 수 초 걸림 (느린 디스크에선 더)."""
    try:
        import langchain_anthropic  # noqa: F401
        import langchain_openai  # noqa: F401
    except Exception:  # noqa: BLE001 — 실패해도 요청 때 다시 import
        log.exception("LLM SDK 미리 불러오기 실패")


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    log.info("noahub starting up — env=%s", settings.app_env)
    init_db()
    start_scheduler()
    # AI 모델 설정(관리자 1·2순위 · 사용자 모델) 읽기 + 환율 첫 조회 (실패해도 기동은 계속)
    from app.agents import model_settings
    from app.services import fx

    await model_settings.refresh(force=True)
    fx_task = asyncio.create_task(fx.refresh_rate())
    # 제공사 SDK 를 미리 불러 둠 — 첫 AI 요청(시험 호출 포함)에서 import 가 이벤트 루프를 막지 않게
    warm_task = asyncio.create_task(asyncio.to_thread(_warm_llm_imports))
    demo_task: asyncio.Task | None = None
    if settings.demo_traffic_enabled:
        from app.services.demo_traffic import run_forever

        demo_task = asyncio.create_task(run_forever())
        log.info("demo traffic generator enabled")
    try:
        yield
    finally:
        if demo_task:
            demo_task.cancel()
        fx_task.cancel()
        warm_task.cancel()
        stop_scheduler()
        log.info("noahub shut down")


app = FastAPI(
    title="Interface Hub",
    description="보험사 외부 인터페이스 통합 관제 플랫폼",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api")
app.include_router(users.router, prefix="/api")
app.include_router(interfaces.router, prefix="/api")
app.include_router(executions.router, prefix="/api")
app.include_router(call_logs.router, prefix="/api")
app.include_router(incidents.router, prefix="/api")
app.include_router(sla.router, prefix="/api")
app.include_router(performance.router, prefix="/api")
app.include_router(audit_logs.router, prefix="/api")
app.include_router(alert_rules.router, prefix="/api")
app.include_router(ai.router, prefix="/api")
app.include_router(agent_runs.router, prefix="/api")
app.include_router(ai_models.router, prefix="/api")
app.include_router(llm_calls.router, prefix="/api")
app.include_router(monitoring.router)  # /ws/...

# 문서 (개발/기획) 정적 서빙 — 로그인 페이지에서 링크로 노출.
# docker-compose 볼륨 `./file:/docs:ro` 로 마운트. 컨테이너 밖에서 실행 시
# 리포 루트의 file/ 폴더를 사용.
_DOCS_DIR = "/docs" if os.path.isdir("/docs") else os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "file")
)
if os.path.isdir(_DOCS_DIR):
    app.mount("/api/docs-file", StaticFiles(directory=_DOCS_DIR), name="docs-file")


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.app_env}
