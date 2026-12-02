import axios from 'axios';

export const api = axios.create({
  baseURL: '/api',
  timeout: 15000,
});

// 모든 요청에 JWT 자동 첨부 (있으면)
api.interceptors.request.use((cfg) => {
  const t = localStorage.getItem('noahub_token');
  if (t) {
    cfg.headers = cfg.headers ?? {};
    cfg.headers.Authorization = `Bearer ${t}`;
  }
  return cfg;
});

// 401 응답 시 자동 로그아웃 + 로그인 페이지 이동.
// (auth/login 자체의 401/423 은 폼 에러로 표시해야 하므로 제외)
api.interceptors.response.use(
  (r) => r,
  (err) => {
    const status = err?.response?.status;
    const url = err?.config?.url ?? '';
    const isLoginCall = url.includes('/auth/login');
    if (status === 401 && !isLoginCall) {
      // 토큰을 실제로 갖고 있었을 때만 '세션 만료' — 처음 온 사람(토큰 없음)은 이유 없이 로그인 화면으로
      const hadToken = !!localStorage.getItem('noahub_token');
      localStorage.removeItem('noahub_token');
      localStorage.removeItem('noahub_user');
      localStorage.removeItem('noahub_expires');
      if (location.pathname !== '/login') {
        location.href = hadToken ? '/login?reason=expired' : '/login';
      }
    }
    return Promise.reject(err);
  },
);

export type AlertChannel = 'in_app' | 'slack' | 'email';
export type InterfaceCategory = 'INTERNAL_CORE' | 'EXTERNAL_PARTNER' | 'EXTERNAL_REGULATOR';
export type InterfaceDirection = 'OUTBOUND' | 'INBOUND';

export interface InterfaceItem {
  id: number;
  name: string;
  description?: string | null;
  organization?: string | null;
  category?: InterfaceCategory;
  direction?: InterfaceDirection;
  protocol: 'REST' | 'SOAP' | 'FTP' | 'MQ' | 'BATCH';
  endpoint: string;
  method: string;
  headers?: Record<string, string> | null;
  request_template?: Record<string, unknown> | null;
  auth_type: 'NONE' | 'BASIC' | 'API_KEY' | 'OAUTH2' | 'BEARER';
  schedule_cron?: string | null;
  enabled: boolean;
  has_secret?: boolean;
  response_ms_threshold?: number | null;
  failure_rate_threshold?: number | null;
  muted_until?: string | null;
  alert_channels?: AlertChannel[] | null;
  // 호출 안정성
  timeout_seconds?: number | null;
  retry_max?: number;
  retry_backoff_seconds?: number;
  // 인증 키 만료일 (선택). 임박 시 자동 알림.
  auth_secret_expires_at?: string | null;
  created_at: string;
  updated_at: string;
  deleted_at?: string | null;
}

export interface CallLogItem {
  id: number;
  interface_id: number;
  status: string;
  http_status: number | null;
  duration_ms: number;
  error_message: string | null;
  error_type?: string | null;
  error_trace?: string | null;
  triggered_by: string;
  called_at: string;
  request?: Record<string, unknown> | null;
  response?: Record<string, unknown> | null;
  parent_log_id?: number | null;
  retry_count?: number;
  is_reprocessed?: boolean;
  attempt_count?: number;  // 자동 재시도 시도 횟수 (1=재시도 없음)
}

export interface BulkRetryRequest {
  interface_id?: number | null;
  status?: string | null;
  since?: string | null;
  until?: string | null;
  only_failed?: boolean;
  skip_already_reprocessed?: boolean;
  max_count?: number;
}

export interface BulkRetryResponse {
  submitted: number;
  skipped: number;
  new_log_ids: number[];
}

export interface IncidentItem {
  id: number;
  interface_id: number;
  type: string;
  severity: string;
  summary: string;
  root_cause: string | null;
  resolution: string | null;
  detected_at: string;
  resolved_at: string | null;
  related_log_count?: number;
  last_call_at?: string | null;  // 묶인 호출 중 가장 최근 발생
}

export interface SlaReportRow {
  interface_id: number;
  interface_name: string;
  uptime_pct: number;
  avg_response_ms: number;
  target_uptime: number;
  target_response_ms: number;
  meets_uptime: boolean;
  meets_response: boolean;
  deleted_at?: string | null;
}

export const Interfaces = {
  list: (params: Record<string, unknown> = {}) => api.get<InterfaceItem[]>('/interfaces', { params }),
  create: (payload: Partial<InterfaceItem> & { auth_secret?: string }) =>
    api.post<InterfaceItem>('/interfaces', payload),
  update: (id: number, payload: Partial<InterfaceItem> & { auth_secret?: string; secret_change_reason?: string }) =>
    api.patch<InterfaceItem>(`/interfaces/${id}`, payload),
  remove: (id: number) => api.delete(`/interfaces/${id}`),
  restore: (id: number) => api.post<InterfaceItem>(`/interfaces/${id}/restore`),
  execute: (id: number) => api.post<CallLogItem>(`/interfaces/${id}/execute`),
  cronPreview: (expression: string, count = 3) =>
    api.get<{ valid: boolean; error?: string; next_runs?: string[] }>(
      '/interfaces/cron-preview',
      { params: { expression, count } },
    ),
  revealSecret: (id: number, reason: string) =>
    api.post<{ interface_id: number; interface_name: string; auth_type: string; secret: string }>(
      `/interfaces/${id}/reveal-secret`,
      { reason },
    ),
  mute: (id: number, minutes: number) =>
    api.post<InterfaceItem>(`/interfaces/${id}/mute`, null, { params: { minutes } }),
  unmute: (id: number) => api.post<InterfaceItem>(`/interfaces/${id}/unmute`),
};

export interface HeatmapCell {
  hour: number;
  count: number;
  failure_rate: number;
}

export interface HeatmapRow {
  interface_id: number;
  interface_name: string;
  protocol: string;
  organization: string | null;
  cells: HeatmapCell[];
  deleted_at?: string | null;
}

export const CallLogs = {
  search: (params: Record<string, unknown> = {}) => api.get<CallLogItem[]>('/call-logs', { params }),
  stats: (params: Record<string, unknown> = {}) => api.get('/call-logs/stats', { params }),
  timeseries: (params: Record<string, unknown> = {}) => api.get('/call-logs/timeseries', { params }),
  heatmap: (params: Record<string, unknown> = {}) =>
    api.get<HeatmapRow[]>('/call-logs/heatmap', { params }),
  retry: (id: number) => api.post<CallLogItem>(`/call-logs/${id}/retry`),
  bulkRetry: (payload: BulkRetryRequest) =>
    api.post<BulkRetryResponse>('/call-logs/bulk-retry', payload),
  chain: (id: number) => api.get<CallLogItem[]>(`/call-logs/${id}/chain`),
};

export const Incidents = {
  list: (params: Record<string, unknown> = {}) => api.get<IncidentItem[]>('/incidents', { params }),
  resolve: (id: number, resolution?: string) =>
    api.post<IncidentItem>(`/incidents/${id}/resolve`, null, { params: { resolution } }),
  relatedLogs: (id: number, limit = 200) =>
    api.get<CallLogItem[]>(`/incidents/${id}/related-logs`, { params: { limit } }),
  retryRelated: (id: number, mode: 'latest' | 'all' = 'latest') =>
    api.post<BulkRetryResponse>(`/incidents/${id}/retry-related`, { mode }),
};

export interface SlaTrendPoint {
  period: string;
  interface_id: number;
  interface_name: string;
  uptime_pct: number;
  avg_response_ms: number;
  target_uptime: number;
  target_response_ms: number;
  meets_uptime: boolean;
  meets_response: boolean;
  total_calls: number;
  deleted_at?: string | null;
}

export interface SlaCalendarCell {
  date: string;
  interface_id: number;
  interface_name: string;
  uptime_pct: number;
  avg_response_ms: number;
  target_uptime: number;
  target_response_ms: number;
  meets: boolean;
  total_calls: number;
  deleted_at?: string | null;
}

export const Sla = {
  report: (days = 30) => api.get<SlaReportRow[]>('/sla/report', { params: { days } }),
  upsertTarget: (payload: { interface_id: number; uptime_target: number; response_ms_target: number }) =>
    api.post('/sla/targets', payload),
  trend: (bucket: 'month' | 'quarter' = 'month', months = 6) =>
    api.get<SlaTrendPoint[]>('/sla/trend', { params: { bucket, months } }),
  calendar: (days = 30) =>
    api.get<SlaCalendarCell[]>('/sla/calendar', { params: { days } }),
  exportXlsxUrl: (days = 30) => `/api/sla/export.xlsx?days=${days}`,
};

export interface PopularQuestion {
  question: string;
  count: number;
  last_asked_at: string;
}

export interface AiHistoryItem {
  id: number;
  question: string;
  mode: string;
  provider: string | null;
  cached: boolean;
  llm_error_kind: string | null;
  outcome: string;
  response_excerpt: string | null;
  asked_at: string;
}

export interface AiSuggestion {
  text: string;
  source: 'popular' | 'interface_template' | 'incident_recent';
  interface_id?: number | null;
}

// AI 분석 요청은 LLM 호출 시간 (백엔드 httpx timeout 60s) + 검색·캐시 + 네트워크
// 왕복까지 포함. 전역 axios timeout(15s)으로는 끊기기 일쑤라 별도 90초 적용.
// 90초 안에도 응답 없으면 백엔드 LLM timeout(kind='timeout') 응답이 정상 도착함.
const AI_ASK_TIMEOUT_MS = 90_000;

// 사용자가 고르는 AI 모델 (관리자가 허용한 것만) — 사용자 화면엔 쉬운 이름 + 실제 이름 (display: 「빠른 답 · gpt-6-luna」)
export interface ModelRefItem {
  provider: string;
  model: string;
}
export interface UserModelItem extends ModelRefItem {
  label: string;
  display: string;
}
export interface DemoBudget {
  limit_usd?: number | null; // 관리자 화면(실행 기록)에만
  used_usd?: number;
  exceeded: boolean;
}
export interface UserModels {
  default_label: string;
  models: UserModelItem[];
  user_kind: string | null;
  demo_budget: DemoBudget | null;
}

export const AI = {
  ask: (question: string, top_k = 3, model: ModelRefItem | null = null) =>
    api.post('/ai/ask', { question, top_k, model }, { timeout: AI_ASK_TIMEOUT_MS }),
  models: () => api.get<UserModels>('/ai/models'),
  anomaly: (interfaceId: number) => api.get(`/ai/anomaly/${interfaceId}`),
  status: () => api.get<{ configured: boolean; provider: string; model: string | null }>('/ai/status'),
  popular: (days = 14, limit = 10) =>
    api.get<PopularQuestion[]>('/ai/popular-questions', { params: { days, limit } }),
  myHistory: (limit = 20, include_failed = false) =>
    api.get<AiHistoryItem[]>('/ai/my-history', { params: { limit, include_failed } }),
  suggestions: (limit = 4) => api.get<AiSuggestion[]>('/ai/suggestions', { params: { limit } }),
  // 장애 원인 분석 에이전트 (읽기 전용 — 재처리·해결 처리는 하지 않음)
  rca: (incidentId: number, model: ModelRefItem | null = null) =>
    api.post<AiAnswer>('/ai/rca', { incident_id: incidentId, model }, { timeout: AI_ASK_TIMEOUT_MS }),
};

export interface AiAnswer {
  answer: string;
  mode: string;
  provider: string | null;
  model: string | null;
  intent: string;
  outcome: string;
  route: string | null;
  run_id: string | null;
  similar_cases: { incident_id: number; score: number; content: string; type: string }[];
  llm_error: { kind?: string; title: string; detail: string; suggestion: string } | null;
  // 모든 모델이 실패했을 때 — 다른 모델로 다시 물어보기 버튼 (관리자가 허용한 것만)
  retry_models?: UserModelItem[];
}

export interface PercentileRow {
  interface_id: number;
  interface_name: string;
  protocol: string;
  organization: string | null;
  total_calls: number;
  failure_count: number;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  max_ms: number;
  avg_ms: number;
  throughput_per_min: number;
  deleted_at?: string | null;
}
export interface SlowCallRow {
  id: number;
  interface_id: number;
  interface_name: string;
  protocol: string;
  duration_ms: number;
  status: string;
  http_status: number | null;
  called_at: string;
}
export interface ThroughputPoint {
  bucket: string;
  tps: number;
  p95_ms: number;
}

export interface RetryEffectRow {
  interface_id: number;
  interface_name: string;
  organization: string | null;
  retry_max: number;
  retry_backoff_seconds: number;
  timeout_seconds: number | null;
  total_calls: number;
  single_attempt_calls: number;
  multi_attempt_calls: number;
  recovered_calls: number;
  failed_after_retry: number;
  avg_attempts: number;
  deleted_at?: string | null;
}

export interface RetryEffectSummary {
  days: number;
  total_calls: number;
  multi_attempt_calls: number;
  recovered_calls: number;
  failed_after_retry: number;
  recovery_rate: number;
  interfaces_with_retry: number;
  interfaces_total: number;
}

export const Performance = {
  percentiles: (days = 7) => api.get<PercentileRow[]>('/performance/percentiles', { params: { days } }),
  slowTop: (limit = 10, days = 7) =>
    api.get<SlowCallRow[]>('/performance/slow-top', { params: { limit, days } }),
  throughput: (bucket_minutes = 15, hours = 24) =>
    api.get<ThroughputPoint[]>('/performance/throughput', { params: { bucket_minutes, hours } }),
  retryEffects: (days = 7, only_with_policy = false) =>
    api.get<RetryEffectRow[]>('/performance/retry-effects', { params: { days, only_with_policy } }),
  retryEffectsSummary: (days = 7) =>
    api.get<RetryEffectSummary>('/performance/retry-effects/summary', { params: { days } }),
};

export interface UserItem {
  id: number;
  username: string;
  full_name: string | null;
  email: string | null;
  role: 'ADMIN' | 'OPERATOR' | 'VIEWER';
  last_login_at: string | null;
  disabled_at: string | null;
  failed_login_count: number;
  locked_until: string | null;
  must_change_password: boolean;
  created_at: string;
}

export const Users = {
  list: () => api.get<UserItem[]>('/users'),
  create: (payload: { username: string; password: string; full_name?: string; email?: string; role: string }) =>
    api.post<UserItem>('/users', payload),
  update: (id: number, payload: { full_name?: string; email?: string; role?: string }) =>
    api.patch<UserItem>(`/users/${id}`, payload),
  disable: (id: number) => api.post<UserItem>(`/users/${id}/disable`),
  enable: (id: number) => api.post<UserItem>(`/users/${id}/enable`),
  unlock: (id: number) => api.post<UserItem>(`/users/${id}/unlock`),
  forceLogout: (id: number) => api.post<UserItem>(`/users/${id}/force-logout`),
  resetPassword: (id: number) =>
    api.post<{ user_id: number; username: string; temp_password: string }>(`/users/${id}/reset-password`),
};

export const Auth = {
  changePassword: (current_password: string, new_password: string) =>
    api.post('/auth/change-password', { current_password, new_password }),
};

export interface AuditLogItem {
  id: number;
  actor_user_id: number | null;
  actor_username: string;
  actor_role: string | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  before_value: Record<string, unknown> | null;
  after_value: Record<string, unknown> | null;
  ip: string | null;
  user_agent: string | null;
  occurred_at: string;
}

export interface AlertRulePayload {
  id: number;
  info_channels: AlertChannel[];
  warning_channels: AlertChannel[];
  critical_channels: AlertChannel[];
  quiet_hours_enabled: boolean;
  quiet_hours_start: number;
  quiet_hours_end: number;
  quiet_hours_skip_critical: boolean;
  weekend_silence: boolean;
}

export const AlertRules = {
  get: () => api.get<AlertRulePayload>('/alert-rules'),
  update: (payload: Partial<AlertRulePayload>) => api.put<AlertRulePayload>('/alert-rules', payload),
};

export const AuditLogs = {
  list: (params: Record<string, unknown> = {}) =>
    api.get<AuditLogItem[]>('/audit-logs', { params }),
  actions: () => api.get<string[]>('/audit-logs/actions'),
  resourceTypes: () => api.get<string[]>('/audit-logs/resource-types'),
  exportXlsxUrl: (params: Record<string, unknown> = {}) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== '') q.set(k, String(v));
    }
    const qs = q.toString();
    return `/api/audit-logs/export.xlsx${qs ? '?' + qs : ''}`;
  },
};

// ---------------------------------------------------------------------------
// 에이전트 실행 기록 (백오피스, ADMIN·VIEWER)
// ---------------------------------------------------------------------------
export interface AgentRunItem {
  run_id: string;
  started_at: string;
  finished_at: string | null;
  entry: string;
  user_ref: string | null;
  user_kind: string | null; // admin | member | demo
  chosen_model: string | null; // 사용자가 고른 모델 ("openai:gpt-6-luna"), 없으면 관리자 1순위
  request_summary: string | null;
  route: string | null;
  status: string;
  outcome: string | null;
  // 토큰·비용은 관리자(ADMIN)에게만 — 그 밖의 역할에는 null
  total_input_tokens: number | null;
  total_output_tokens: number | null;
  total_cost_krw: string | null; // = 달러 × 기준 환율 (환율·단가가 없으면 null)
  duration_ms: number | null;
  llm_calls: number;
  unpriced_llm_calls: number | null;
  total_cost_usd: number | null; // 환율이 없어도 달러로 표시. 단가 모르는 호출이 있으면 null
  error: string | null;
}

export interface AgentStepItem {
  step_id: string;
  parent_step_id: string | null;
  seq: number;
  kind: string;
  name: string;
  agent_id: string | null;
  model: string | null;
  input_summary: string | null;
  output_summary: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_krw: string | null;
  cost_usd: number | null;
  latency_ms: number | null;
  started_at: string;
  error: string | null;
}

export interface AgentUsageRow {
  agent_id?: string | null;
  model?: string | null;
  user_kind?: string | null;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_krw: string | null;
  unpriced_calls: number;
  cost_usd: number | null;
}

export interface FxInfo {
  rate: number;
  date: string | null; // 환율 기준일 (ECOS). .env 고정값이면 null
  source: string;
}

export type UsagePeriod = 'today' | 'month' | '7d' | '30d';

export interface AgentUsage {
  period: string;
  since: string;
  runs: number;
  rows: AgentUsageRow[];
  by_model: AgentUsageRow[];
  by_agent: AgentUsageRow[];
  by_user_kind: AgentUsageRow[];
  total_input_tokens: number;
  total_output_tokens: number;
  total_cost_krw: string | null;
  total_cost_usd: number;
  unpriced_calls: number;
  fx: FxInfo | null;
  demo_budget: DemoBudget | null;
}

export const AgentRuns = {
  list: (params: Record<string, unknown> = {}) => api.get<AgentRunItem[]>('/agent-runs', { params }),
  get: (runId: string) =>
    api.get<{ run: AgentRunItem; steps: AgentStepItem[]; path: string[] }>(`/agent-runs/${runId}`),
  usage: (period: UsagePeriod) => api.get<AgentUsage>('/agent-runs/usage', { params: { period } }),
  graph: () => api.get<{ mermaid: string; labels: Record<string, string> }>('/agent-runs/graph'),
};

// ---------------------------------------------------------------------------
// AI 모델 설정 (관리자) — 작업 종류별 1·2순위 · 키 상태 · 사용자에게 보여 줄 모델
// ---------------------------------------------------------------------------
export interface ModelCheck extends ModelRefItem {
  ok: boolean;
  kind: string; // ok | no_key | auth | credit | not_found | timeout | rate_limit | empty | error
  reason: string;
  detail?: string;
  latency_ms?: number;
  checked_at: string;
}
export interface ModelCatalogItem extends ModelRefItem {
  label: string; // 지금 쉬운 이름 (관리자 입력 → 없으면 기본값)
  default_label: string; // 자동 기본값 (luna·haiku·mini "빠른 답", 그 밖 "꼼꼼한 답")
  demo: boolean; // 입력 단가가 데모 기준 이하 (자동)
  input_per_1m_usd: number | null;
  output_per_1m_usd: number | null;
  key_configured: boolean;
}
export interface ModelLevel {
  level: 'fast' | 'balanced' | 'top';
  label: string;
  agents: string;
  saved: ModelRefItem[] | null;
  effective: ModelRefItem[];
  default_chain: ModelRefItem[];
  checks: (ModelCheck | null)[];
}
export interface AiModelsView {
  levels: ModelLevel[];
  catalog: ModelCatalogItem[];
  providers: { provider: string; key_configured: boolean }[];
  user_models: (UserModelItem & { demo: boolean; check: ModelCheck | null; custom_label: boolean })[];
  updated_at: string | null;
  can_edit: boolean;
  is_demo_account: boolean;
  demo_daily_budget_usd: number | null;
  demo_max_input_per_1m_usd: number;
}

export const AiModels = {
  get: () => api.get<AiModelsView>('/admin/ai-models'),
  check: (ref: ModelRefItem, force = false) =>
    api.post<ModelCheck>('/admin/ai-models/check', { ...ref, force }, { timeout: 60_000 }),
  save: (chains: Record<string, ModelRefItem[]> | null) =>
    api.put<AiModelsView>('/admin/ai-models', { chains }, { timeout: 120_000 }),
  saveUserModels: (models: (ModelRefItem & { label?: string })[]) =>
    api.put<AiModelsView>('/admin/ai-models/user-models', { models }, { timeout: 120_000 }),
};

// ---------------------------------------------------------------------------
// AI 호출 기록 (관리자) — 호출(시도) 1번씩
// ---------------------------------------------------------------------------
export interface LlmCallRow {
  id: string;
  ts: string;
  run_id: string | null;
  feature: string; // chat | incident | model_check
  agent: string | null;
  owner_type: string | null; // admin | member | demo | system
  provider: string | null;
  model: string | null;
  rank: number;
  status: 'ok' | 'error';
  error_code: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  cost_krw: string | null;
  latency_ms: number | null;
  raw_kept: boolean;
  truncated: boolean;
}
export interface LlmCallDetail extends LlmCallRow {
  step_id: string | null;
  response_model: string | null;
  settings: Record<string, unknown> | null;
  system_hash: string | null;
  system_prompt: string | null;
  system_first_seen: string | null;
  user_text: string | null;
  user_chars: number | null;
  context_refs: { tools?: { tool: string; chars: number | null; error: boolean }[]; sources?: { incident_id: number; score: number }[] } | null;
  output_text: string | null;
  output_chars: number | null;
  raw_purged_at: string | null;
  error_message: string | null;
  cache_tokens: number | null;
  run_calls: { id: string; agent: string | null; model: string | null; rank: number; status: string }[];
}
export const LlmCalls = {
  list: (params: Record<string, unknown> = {}) =>
    api.get<{ items: LlmCallRow[]; total: number; raw_keep_days: number }>('/llm-calls', { params }),
  get: (id: string) => api.get<LlmCallDetail>(`/llm-calls/${id}`),
  byStep: (stepId: string) => api.get<{ id: string }>(`/llm-calls/by-step/${stepId}`),
};
