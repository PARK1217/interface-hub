from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # env_ignore_empty: .env.example 을 그대로 복사한 빈 값(AGENT_MAX_STEPS= 등)은 기본값으로
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore", env_ignore_empty=True)

    app_env: str = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+psycopg://noahub:noahub_pw@postgres:5432/noahub"
    redis_url: str = "redis://redis:6379/0"

    # 32-byte AES-GCM key (base64-encoded). Default is a dev key; rotate in production.
    secret_key: str = Field(default="TFpc0WGtwO1qZ22SZzL4fowraSc0F+BkO2E4J8q4YLY=")

    # Notifier (Phase 2)
    slack_webhook_url: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    alert_email_from: str = "alert@noahub.local"
    alert_email_to: str | None = None

    # AI 제공사 — OpenAI · Anthropic 두 곳만 (2026-12 정리: Mistral·HuggingFace·임베딩 설정 삭제)
    # AI_PROVIDER='fallback' 이면 LLM 을 부르지 않고 TF-IDF 검색·통계 표만 (키가 있어도).
    # 쓸 모델의 1·2순위는 관리자 화면 「AI 모델 설정」(app_settings) 이 우선이고, 아래 값은 그 설정이 없을 때의 기본값.
    ai_provider: str = "fallback"
    ai_model: str | None = None  # 비우면 제공사별 기본 모델 (openai gpt-6-luna / anthropic claude-haiku-5-5)
    ai_max_tokens: int = 2000

    # 제공사별 API 키 (값은 화면·로그·응답 어디에도 내보내지 않음 — 있음/없음만)
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # AI 응답 Redis 캐싱 TTL (초). 0 으로 두면 캐시 비활성.
    ai_cache_ttl_seconds: int = 3600  # 1시간

    # 기본 제공사 순서 (쉼표 구분, 관리자 설정이 없을 때). 예: "openai,anthropic".
    # 빈 값이면 ai_provider 를 앞에 두고 키가 있는 나머지를 openai → anthropic 순으로.
    ai_fallback_chain: str = ""

    # --- 에이전트 (LangGraph + LangChain) -------------------------------------
    # 제공사 순서는 위의 AI_PROVIDER / AI_FALLBACK_CHAIN 을 그대로 씀.
    agent_config_path: str = "config/agents.yaml"
    # 수준별 기본 모델 — "제공사:모델" 을 쉼표로 이은 목록 (예: "openai:gpt-6-luna,anthropic:claude-haiku-5-5").
    # 제공사 없이 이름만 쓰면 모든 제공사에 같은 이름. 비우면 AI_MODEL → 제공사 기본 모델 (전환 전과 같음).
    agent_model_fast: str = ""
    agent_model_balanced: str = ""
    agent_model_top: str = ""
    agent_max_steps: int = 8
    agent_recursion_limit: int = 25
    # 1: 키워드 규칙이 애매하면 LLM 으로 경로 분류 / 0: 규칙만 (전환 전과 같음 — 기본값)
    router_llm_fallback: bool = False
    # 라우터 LLM 분류의 전체 제한 시간(제공사 대체 포함). 넘으면 규칙 결과로 (프런트 90초 타임아웃 보호)
    router_llm_timeout_seconds: float = 8.0
    agent_trace_enabled: bool = True
    llm_price_path: str = "config/llm_prices.yaml"
    usd_krw_rate: float | None = None  # 환율 고정값 — 한국은행 ECOS 조회가 실패하고 저장값도 없을 때만 씀

    # 환율: 한국은행 ECOS (통계 731Y001 · 원/미국달러 매매기준율). 하루 한 번 받아 fx_rates 에 저장.
    # 키 값은 출력하지 않음. 비우면 저장값 → USD_KRW_RATE → 달러 표시 순서.
    ecos_api_key: str | None = None

    # 공개 데모 — 로그인 화면에 비밀번호가 공개된 계정 (쉼표 구분). 이 계정들의 AI 사용은 "데모"로 묶여
    # 싼 모델만 쓰고, 하루 비용 합이 AI_DAILY_BUDGET_USD 를 넘으면 LLM 을 부르지 않음.
    ai_demo_usernames: str = "admin,operator,viewer"
    # /demo 주소로 들어오면 공개 데모 계정으로 바로 로그인 (POST /api/auth/demo). 0 이면 끔
    demo_login_enabled: bool = True
    ai_daily_budget_usd: float | None = None  # 비우면 agents.yaml demo.daily_budget_usd → 1 (kitten 과 같은 순서)
    # AI 모델 설정을 바꿀 수 있는 계정 (쉼표 구분, ADMIN 역할 + 데모 계정이 아닐 것). 비우면 아무도 못 바꿈(보기만).
    ai_settings_admins: str = ""

    @field_validator("usd_krw_rate", "ai_daily_budget_usd", mode="before")
    @classmethod
    def _blank_rate_is_none(cls, v):
        # .env.example 을 그대로 복사하면 "USD_KRW_RATE=" (빈 문자열) → None 으로
        return None if v in ("", None) else v

    # Detection thresholds (defaults; per-interface overrides live in DB)
    default_response_ms_threshold: int = 3000
    default_failure_rate_threshold: float = 0.10  # 10%

    # Ingest API: if set, requires X-Ingest-Key header on POST /api/call-logs/ingest.
    # Leave blank for open ingest (development).
    ingest_api_key: str | None = None

    # JWT 인증
    # 토큰 서명 키. 운영에서는 별도 32바이트 시크릿 사용 권장 (지금은 SECRET_KEY 재사용).
    jwt_secret: str | None = None
    jwt_algorithm: str = "HS256"
    jwt_ttl_minutes: int = 240  # 4시간

    # 계정 lockout — 금감원 전자금융감독규정 권고
    # N회 연속 실패 시 M분간 잠금. 0 으로 두면 lockout 비활성.
    lockout_threshold: int = 5
    lockout_minutes: int = 30

    # 비밀번호 정책 — 금감원 권고 (8자 이상 + 3종 조합)
    password_min_length: int = 8
    password_require_complexity: bool = True  # 영문/숫자/특수문자 중 3종

    # 시연 모드 — 합성 트래픽 생성 + REST/SOAP 실행 시뮬레이션 (app/services/demo_traffic.py)
    demo_traffic_enabled: bool = False

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


@lru_cache
def get_settings() -> Settings:
    return Settings()