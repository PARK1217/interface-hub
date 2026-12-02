import { createRouter, createWebHistory } from 'vue-router';
import { useAuthStore } from '@/stores/auth';

const routes = [
  { path: '/login', component: () => import('@/views/Login.vue'), meta: { public: true, title: '로그인' } },
  // /demo — 관리자 데모 계정으로 바로 로그인 (/demo?as=operator · viewer 도 가능)
  { path: '/demo', component: () => import('@/views/DemoEntry.vue'), meta: { public: true, title: '데모' } },
  { path: '/', redirect: '/dashboard' },
  { path: '/dashboard', component: () => import('@/views/Dashboard.vue'), meta: { title: '대시보드' } },
  { path: '/topology', component: () => import('@/views/Topology.vue'), meta: { title: '토폴로지' } },
  { path: '/interfaces', component: () => import('@/views/Interfaces.vue'), meta: { title: '인터페이스' } },
  { path: '/logs', component: () => import('@/views/Logs.vue'), meta: { title: '호출 로그' } },
  { path: '/incidents', component: () => import('@/views/Incidents.vue'), meta: { title: '장애' } },
  { path: '/performance', component: () => import('@/views/Performance.vue'), meta: { title: '성능 관리' } },
  { path: '/retry-analytics', component: () => import('@/views/RetryAnalytics.vue'), meta: { title: '자동 복구 분석' } },
  { path: '/sla', component: () => import('@/views/Sla.vue'), meta: { title: 'SLA' } },
  { path: '/ai', component: () => import('@/views/AiAssistant.vue'), meta: { title: 'AI 분석' } },
  {
    path: '/alert-rules',
    component: () => import('@/views/AlertRules.vue'),
    meta: { title: '알림 룰', adminOnly: true },
  },
  {
    path: '/audit-logs',
    component: () => import('@/views/AuditLogs.vue'),
    meta: { title: '감사 로그', auditorOnly: true },
  },
  {
    path: '/agent-runs',
    component: () => import('@/views/AgentRuns.vue'),
    // 다른 사용자의 질문 요약이 보이므로 감사 로그와 같은 권한 (OPERATOR 차단)
    meta: { title: '에이전트 실행 기록', auditorOnly: true },
  },
  {
    path: '/llm-calls',
    component: () => import('@/views/LlmCalls.vue'),
    // AI 호출 하나하나(보낸 것·받은 것·출처·결과) — 관리자만 (서버도 ADMIN 만 허용)
    meta: { title: 'AI 호출 기록', adminOnly: true },
  },
  {
    path: '/ai-models',
    component: () => import('@/views/AiModels.vue'),
    // 보기는 ADMIN 역할 전체, 저장은 서버가 AI_SETTINGS_ADMINS 계정만 허용
    meta: { title: 'AI 모델 설정', adminOnly: true },
  },
  {
    path: '/users',
    component: () => import('@/views/Users.vue'),
    meta: { title: '사용자 관리', adminOnly: true },
  },
];

const router = createRouter({
  history: createWebHistory(),
  routes,
});

// 인증 가드 — public 라우트가 아닌데 토큰 없으면 /login 으로
router.beforeEach((to) => {
  const auth = useAuthStore();
  if (to.meta?.public) return true;
  // 토큰이 있었는데 만료 시각이 지났으면 → 껍데기를 그리지 않고 바로 '세션 만료' 안내
  if (auth.token && auth.expiresAt && Date.parse(auth.expiresAt) <= Date.now()) {
    auth.clearLocal();
    return { path: '/login', query: { reason: 'expired', next: to.fullPath } };
  }
  // 토큰이 없으면 이유 없이 로그인 화면으로 (처음 온 사람)
  if (!auth.isAuthenticated) {
    return { path: '/login', query: { next: to.fullPath } };
  }
  // 감사관 전용 라우트 (감사 로그 등) — OPERATOR 는 차단
  if (to.meta?.auditorOnly && auth.role === 'OPERATOR') {
    return { path: '/dashboard' };
  }
  // ADMIN 전용 (사용자 관리 등) — OPERATOR/VIEWER 차단
  if (to.meta?.adminOnly && auth.role !== 'ADMIN') {
    return { path: '/dashboard' };
  }
  return true;
});

export default router;