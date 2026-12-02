"""공통 LLM 어댑터 — 프로젝트의 모든 LLM 호출은 여기를 지납니다.

- get_chat_model(agent_id): agents.yaml 의 model_level(작업 종류)로 시도할 (제공사, 모델) 순서를 정하고
  LangChain 채팅 모델을 만들어 `.with_fallbacks()` 로 잇습니다. 순서는 app/agents/model_settings.py:
  관리자 1·2순위(화면 「AI 모델 설정」) → 둘 다 실패하면 기본 순서(.env AI_FALLBACK_CHAIN · AGENT_MODEL_*)의 나머지.
  사용자가 질문 화면에서 모델을 골랐으면 그 모델 하나만 시도합니다.
- 제공사는 OpenAI · Anthropic 두 곳 (2026-12 정리: Mistral · HuggingFace 삭제).
- ainvoke_llm(): 위 모델을 부르고, 기존 응답 형식(LLMResponse | LLMError + llm_attempts)으로 돌려줍니다.
  토큰·비용·걸린 시간은 콜백(app/agents/tracing.py)이 agent_steps 에 기록합니다.

설정은 `app.services.ai.llm.get_settings` 를 통해 읽습니다 (스모크 스크립트가 그 함수를 바꿔 끼워 테스트).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable, RunnableLambda

from app.agents.config import agent_config
from app.agents.model_settings import ModelRef, candidate_models
from app.services.ai import llm as legacy
from app.services.ai.llm import EmptyResponseError, LLMError, LLMResponse, error_from_exception

log = logging.getLogger("noahub.agents.llm")

LLM_TIMEOUT_SECONDS = 60.0


# ---------- 모델 이름 정하기 ---------------------------------------------------

def _parse_level_spec(value: str) -> dict[str, str]:
    """"openai:gpt-6-luna,anthropic:claude-haiku-5-5" → {provider: model}. 이름만 있으면 {"*": name}."""
    out: dict[str, str] = {}
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            p, m = part.split(":", 1)
            out[p.strip().lower()] = m.strip()
        else:
            out["*"] = part
    return out


def model_name_for(provider: str, level: str | None) -> str | None:
    """수준별 모델 → 없으면 AI_MODEL → 제공사 기본 모델 (전환 전과 같은 순서)."""
    s = legacy.get_settings()
    spec = _parse_level_spec(getattr(s, f"agent_model_{level}", "") or "") if level else {}
    own_model = s.ai_model if provider == (s.ai_provider or "").lower() else None  # AI_MODEL 은 AI_PROVIDER 것만
    return spec.get(provider) or spec.get("*") or own_model or legacy._DEFAULT_MODELS.get(provider)


# ---------- 제공사별 LangChain 채팅 모델 ------------------------------------------

def build_chat_model(provider: str, model: str, *, max_tokens: int | None = None,
                     timeout: float = LLM_TIMEOUT_SECONDS) -> BaseChatModel:
    """제공사 1곳의 LangChain 채팅 모델. 재시도 0회·타임아웃 60초 (전환 전과 같음)."""
    s = legacy.get_settings()
    key = legacy._get_key(provider)
    common = {"max_retries": 0, "timeout": timeout, "max_tokens": max_tokens or s.ai_max_tokens}
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=model, api_key=key, **common)
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model, api_key=key, **common)
    raise ValueError(f"지원하지 않는 제공사: {provider} (openai · anthropic 만)")


def message_text(msg: Any) -> str:
    text = getattr(msg, "text", None)
    if not isinstance(text, str) and callable(text):  # langchain-core 0.x 호환 (1.x 는 str 속성)
        text = text()
    if text is None:
        text = msg.content if isinstance(getattr(msg, "content", None), str) else ""
    return (text or "").strip()


def _ensure_text(msg: AIMessage) -> AIMessage:
    """빈 답이면 예외 → .with_fallbacks 가 다음 제공사로 넘어감 (전환 전 체인 동작과 같음)."""
    if not message_text(msg):
        raise EmptyResponseError("empty response")
    return msg


def _tagged(model: BaseChatModel, provider: str, model_name: str | None, idx: int = 0,
            settings: dict | None = None, feature: str | None = None) -> Runnable:
    """콜백이 어느 후보 호출인지 알 수 있게 metadata 를 붙임 (같은 회사 모델 두 개도 구분, 가짜 모델 테스트에서도 동작).
    settings: AI 호출 기록에 남길 설정 (최대 토큰·타임아웃·온도)."""
    if settings is None:
        settings = {"max_tokens": legacy.get_settings().ai_max_tokens, "timeout_s": LLM_TIMEOUT_SECONDS,
                    "max_retries": 0, "temperature": "제공사 기본값"}
    md = {"agent_provider": provider, "agent_model": model_name, "agent_candidate": idx, "agent_settings": settings}
    if feature:
        md["agent_feature"] = feature
    return model.with_config(metadata=md)


@dataclass
class ChatPlan:
    """에이전트 1개의 LLM 호출 계획."""

    agent_id: str
    level: str | None
    candidates: list[ModelRef]                                  # 시도할 (제공사, 모델) 순서
    skipped: dict[int, LLMError] = field(default_factory=dict)   # 호출 전에 알 수 있는 설정 오류 (후보 번호별)
    runnable: Runnable | None = None

    @property
    def chain(self) -> list[str]:
        return [c.provider for c in self.candidates]


def get_chat_model(agent_id: str, *, candidates: list[ModelRef] | None = None,
                   user_kind: str | None = None) -> ChatPlan:
    """agent_id 에 맞는 채팅 모델 (대체 포함). candidates 를 주면 그 순서만 (사용자가 고른 모델 등).
    호출 가능한 후보가 없으면 runnable=None."""
    level = agent_config(agent_id).get("model_level")
    if candidates is None:
        candidates = candidate_models(level, user_kind=user_kind)
    plan = ChatPlan(agent_id=agent_id, level=level, candidates=list(candidates))
    runnables: list[Runnable] = []
    for i, ref in enumerate(plan.candidates):
        err = legacy.not_configured_error(ref.provider)
        if err is not None:
            plan.skipped[i] = err
            continue
        try:
            runnables.append(_tagged(build_chat_model(ref.provider, ref.model), ref.provider, ref.model, i)
                             | RunnableLambda(_ensure_text))
        except Exception as e:  # noqa: BLE001 — 잘못된 설정값 등
            plan.skipped[i] = error_from_exception(e, ref.provider, ref.model)
    if runnables:
        plan.runnable = runnables[0].with_fallbacks(runnables[1:]) if len(runnables) > 1 else runnables[0]
    return plan


def _attempt(err: LLMError, model: str | None = None) -> dict:
    return {"provider": err.provider, "model": model, "kind": err.kind, "status": err.status, "title": err.title}


async def ainvoke_llm(
    agent_id: str, prompt: str, *, system: str | None = None, tracker: Any = None,
    candidates: list[ModelRef] | None = None, user_kind: str | None = None,
) -> tuple[LLMResponse | LLMError, list[dict]]:
    """에이전트의 LLM 호출 1회 (모델 대체 포함).

    반환: (최종 결과, 실패한 모델 시도 목록) — 전환 전 RagService._call_llm 과 같은 형식 (+ model 칸).
    tracker: tracing.LLMCallTracker (토큰·비용 기록 + 후보별 성공/실패 수집).
    candidates: 시도할 모델 (없으면 관리자 1·2순위 → 기본 순서). user_kind="demo" 면 데모 허용 모델만.
    """
    from app.agents.tracing import LLMCallTracker

    plan = get_chat_model(agent_id, candidates=candidates, user_kind=user_kind)
    if not plan.candidates:
        return LLMError(
            kind="not_configured", provider="fallback",
            title="AI 분석기 비활성화",
            detail=("데모 계정이 쓸 수 있는 모델이 없습니다." if user_kind == "demo"
                    else "설정된 AI 키(OpenAI · Anthropic)가 하나도 없습니다."),
            suggestion="backend/.env 에 OPENAI_API_KEY 또는 ANTHROPIC_API_KEY 를 설정하세요.",
        ), []

    tracker = tracker or LLMCallTracker(None, agent_id=agent_id)
    final_exc: BaseException | None = None
    if plan.runnable is not None:
        messages: list[BaseMessage] = []
        if system:
            messages.append(SystemMessage(content=system))
        messages.append(HumanMessage(content=prompt))
        try:
            await plan.runnable.ainvoke(messages, config={"callbacks": [tracker], "run_name": f"{agent_id}.llm"})
        except Exception as e:  # noqa: BLE001 — 아래에서 후보별로 분류
            final_exc = e

    attempts: list[dict] = []
    last_err: LLMError | None = None
    n = len(plan.candidates)
    for i, ref in enumerate(plan.candidates):
        if i in plan.skipped:
            last_err = plan.skipped[i]
            attempts.append(_attempt(last_err, ref.model))
            continue
        call = tracker.result_for(i)
        if call is None:  # 콜백이 오지 않음 — 호출 전에 실패했거나, 앞 후보에서 이미 끝남
            later_ran = any(tracker.result_for(j) is not None for j in range(i + 1, n))
            if later_ran or (final_exc is not None and last_err is None):
                last_err = (error_from_exception(final_exc, ref.provider, ref.model)
                            if final_exc is not None and not later_ran
                            else LLMError(kind="unknown", provider=ref.provider, title="호출 전 실패",
                                          detail=f"{ref.provider} {ref.model} 호출이 시작되지 못했습니다.",
                                          suggestion="모델 이름·설정값을 확인하세요."))
                attempts.append(_attempt(last_err, ref.model))
            continue
        if call.ok:
            # 응답·ai_query_logs 의 model 은 요청한 이름 (스냅샷 이름은 agent_steps.model 에만)
            return LLMResponse(provider=ref.provider, model=ref.model, content=call.text), attempts
        last_err = error_from_exception(call.error, ref.provider, call.model or ref.model)
        attempts.append(_attempt(last_err, ref.model))
    return last_err or LLMError(
        kind="unknown", provider="fallback",
        title="모든 모델 실패", detail="시도한 모델이 모두 실패했습니다.",
        suggestion="관리자 화면 「AI 모델 설정」에서 모델 상태를 확인하세요.",
    ), attempts


async def chat_once(provider: str, prompt: str, *, system: str | None = None) -> LLMResponse | LLMError:
    """제공사 1곳만 호출 (대체 없음). services.ai.llm.chat() 의 구현."""
    from app.agents.tracing import LLMCallTracker

    err = legacy.not_configured_error(provider)
    if err is not None:
        return err
    s = legacy.get_settings()
    model = s.ai_model or legacy._DEFAULT_MODELS.get(provider)
    tracker = LLMCallTracker(None, agent_id=None)
    messages: list[BaseMessage] = [SystemMessage(content=system)] if system else []
    messages.append(HumanMessage(content=prompt))
    try:
        runnable = _tagged(build_chat_model(provider, model), provider, model) | RunnableLambda(_ensure_text)
        msg = await runnable.ainvoke(messages, config={"callbacks": [tracker]})
    except Exception as e:  # noqa: BLE001
        return error_from_exception(e, provider, model)
    return LLMResponse(provider=provider, model=model, content=message_text(msg))
