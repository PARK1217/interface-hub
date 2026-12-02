<template>
  <div>
    <div class="d-flex align-center mb-4">
      <h2 class="text-h5">장애 이력</h2>
      <v-spacer />
      <v-chip class="mr-3" size="small" color="error" variant="tonal">미해결 {{ unresolvedCount }}</v-chip>
      <v-chip class="mr-3" size="small" color="success" variant="tonal">해결 {{ resolvedCount }}</v-chip>
      <v-switch
        v-model="unresolvedOnly"
        hide-details
        color="error"
        label="미해결만 보기"
        density="compact"
        @update:model-value="(v) => load(!!v)"
      />
    </div>

    <v-alert type="info" variant="tonal" density="compact" class="mb-4">
      같은 원인의 반복 실패는 <strong>하나의 장애</strong>로 묶어 표시 — 알림 폭주 방지.
      각 행의 <strong>"관련 호출"</strong> 칩을 누르면 그 장애를 일으킨 호출들을 볼 수 있습니다.
    </v-alert>

    <v-alert
      v-if="focusedId"
      :type="focusedRowExists ? 'info' : 'warning'"
      variant="tonal"
      density="compact"
      class="mb-3"
      closable
      @click:close="clearFocus"
    >
      <template v-if="focusedRowExists">
        장애 <strong>#{{ focusedId }}</strong> 가 목록에서 파란 테두리로 강조되어 있습니다.
        관련 호출 로그를 보려면 해당 행의 <strong>"관련 호출"</strong> 칩을 클릭하세요.
      </template>
      <template v-else>
        장애 <strong>#{{ focusedId }}</strong> 를 현재 목록에서 찾지 못했습니다.
        데이터가 갱신됐거나 필터 조건에 맞지 않을 수 있어요 —
        <a href="#" class="text-decoration-underline" @click.prevent="reloadAll">목록 새로고침</a>
        후에도 보이지 않으면 다른 검색 조건으로 찾아보세요.
      </template>
    </v-alert>

    <v-card>
      <v-data-table
        :headers="headers"
        :items="rows"
        :loading="loading"
        density="comfortable"
        :row-props="rowProps"
      >
        <template #item.state="{ item }">
          <v-chip
            v-if="item.resolved_at"
            size="small"
            color="success"
            variant="flat"
            prepend-icon="mdi-check"
          >
            해결됨
          </v-chip>
          <v-chip v-else size="small" color="error" variant="flat" prepend-icon="mdi-alert">
            미해결
          </v-chip>
        </template>
        <template #item.severity="{ item }">
          <v-chip size="small" :color="sevColor(item.severity)">{{ sevLabel(item.severity) }}</v-chip>
        </template>
        <template #item.type="{ item }">
          <v-chip size="small" variant="outlined">{{ item.type }}</v-chip>
        </template>
        <template #item.detected_at="{ item }">
          <div class="text-caption" style="line-height: 1.4">
            <div>
              <v-icon icon="mdi-clock-start" size="x-small" class="mr-1" color="grey" />
              <span :title="`첫 감지: ${fmt(item.detected_at)}`">{{ fmt(item.detected_at) }}</span>
            </div>
            <div v-if="item.last_call_at && item.last_call_at !== item.detected_at" class="mt-1">
              <v-icon icon="mdi-clock-end" size="x-small" class="mr-1" :color="item.resolved_at ? 'grey' : 'error'" />
              <span :title="`최근 발생: ${fmt(item.last_call_at)}`">
                {{ sameDay(item.detected_at, item.last_call_at) ? fmtTimeOnly(item.last_call_at) : fmt(item.last_call_at) }}
              </span>
              <span v-if="!item.resolved_at" class="text-error ml-1">진행중</span>
            </div>
          </div>
        </template>
        <template #item.resolved_at="{ item }">
          <span v-if="item.resolved_at" class="text-caption">{{ fmt(item.resolved_at) }}</span>
          <span v-else class="text-caption text-medium-emphasis">—</span>
        </template>
        <template #item.related_log_count="{ item }">
          <v-chip
            v-if="(item.related_log_count ?? 0) > 0"
            size="small"
            color="info"
            variant="tonal"
            prepend-icon="mdi-file-document-multiple-outline"
            style="cursor: pointer"
            @click="openRelated(item)"
          >
            {{ item.related_log_count }}건
          </v-chip>
          <span v-else class="text-caption text-medium-emphasis">0건</span>
        </template>
        <template #item.actions="{ item }">
          <v-btn
            v-if="auth.canMutate"
            class="mr-1"
            color="deep-orange"
            size="small"
            variant="text"
            prepend-icon="mdi-stethoscope"
            :loading="rcaLoadingId === item.id"
            title="장애 원인 분석 에이전트 — 최근 호출 로그·재시도·SLA·이상 점수·과거 사례로 원인 가설 제안 (실행은 하지 않음)"
            @click="analyze(item)"
          >
            원인 분석
          </v-btn>
          <v-btn
            v-if="!item.resolved_at && auth.canMutate"
            color="success"
            size="small"
            variant="tonal"
            prepend-icon="mdi-check-bold"
            @click="resolve(item.id)"
          >
            해결로 표시
          </v-btn>
        </template>
      </v-data-table>
    </v-card>

    <!-- Related logs dialog -->
    <v-dialog v-model="relatedDialog" max-width="1100" scrollable>
      <v-card v-if="relatedTarget">
        <v-card-title class="d-flex align-center">
          <span>관련 호출 로그</span>
          <v-chip class="ml-3" size="small" :color="sevColor(relatedTarget.severity)">{{ sevLabel(relatedTarget.severity) }}</v-chip>
          <v-chip class="ml-2" size="small" variant="outlined">{{ relatedTarget.type }}</v-chip>
          <v-chip class="ml-2" size="small" color="info">incident #{{ relatedTarget.id }}</v-chip>
          <v-spacer />
          <v-chip variant="tonal" size="small">{{ relatedLogs.length }}건 · 재처리 가능 {{ retryableCount }}건</v-chip>
        </v-card-title>
        <v-card-subtitle>{{ relatedTarget.summary }}</v-card-subtitle>

        <div class="px-4 pt-2">
          <v-alert v-if="retryableCount > 0" type="warning" variant="tonal" density="compact">
            <strong>같은 업무 호출이 시스템 재시도로 여러 번 들어왔다면</strong>
            "최신 1건만" 으로 시작하시는 것이 안전합니다 (외부 기관 중복 청구·발송 방지).
            각 호출이 서로 다른 고객의 별개 요청이라면 "전체 재처리" 를 사용하세요.
          </v-alert>
        </div>

        <v-card-text>
          <v-data-table
            :headers="relatedHeaders"
            :items="relatedLogs"
            :loading="relatedLoading"
            density="compact"
            :items-per-page="20"
          >
            <template #item.called_at="{ item }">
              <span class="text-caption">{{ fmt(item.called_at) }}</span>
            </template>
            <template #item.status="{ item }">
              <v-chip size="x-small" :color="item.status === 'SUCCESS' ? 'success' : 'error'">{{ item.status }}</v-chip>
            </template>
            <template #item.duration_ms="{ item }">{{ item.duration_ms }} ms</template>
            <template #item.is_reprocessed="{ item }">
              <v-icon
                v-if="item.is_reprocessed"
                size="small"
                color="grey"
                icon="mdi-check"
                title="이미 재처리됨"
              />
            </template>
          </v-data-table>
        </v-card-text>

        <v-card-actions>
          <v-btn
            v-if="retryableCount > 0 && auth.canMutate"
            color="warning"
            variant="tonal"
            prepend-icon="mdi-restart"
            :loading="retryingMode === 'latest'"
            @click="retryRelated('latest')"
          >
            최신 1건만 재처리
          </v-btn>
          <v-btn
            v-if="retryableCount > 1 && auth.canMutate"
            color="warning"
            variant="elevated"
            prepend-icon="mdi-restart"
            :loading="retryingMode === 'all'"
            @click="retryRelated('all')"
          >
            전체 {{ retryableCount }}건 재처리
          </v-btn>
          <v-spacer />
          <v-btn @click="relatedDialog = false">닫기</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <!-- 원인 분석 결과 -->
    <v-dialog v-model="rcaDialog" max-width="900" scrollable>
      <v-card v-if="rcaTarget">
        <v-card-title class="d-flex align-center flex-wrap ga-2">
          <v-icon icon="mdi-stethoscope" color="deep-orange" />
          <span>장애 원인 분석</span>
          <v-chip size="small" color="info">incident #{{ rcaTarget.id }}</v-chip>
          <v-spacer />
          <v-chip v-if="rcaResult" size="small" :color="rcaResult.mode === 'llm' ? 'primary' : 'grey'" variant="tonal">
            {{ rcaResult.mode === 'llm' ? `${rcaResult.provider} · ${rcaResult.model}` : 'Fallback (근거 요약)' }}
          </v-chip>
        </v-card-title>
        <v-card-subtitle>{{ rcaTarget.summary }}</v-card-subtitle>
        <v-card-text>
          <v-progress-linear v-if="!rcaResult" indeterminate color="deep-orange" />
          <template v-else>
            <v-alert v-if="rcaResult.llm_error" type="warning" variant="tonal" density="compact" class="mb-3">
              <strong>{{ rcaResult.llm_error.title }}</strong> — {{ rcaResult.llm_error.detail }}
              <!-- 모든 모델이 실패 → 관리자가 허용한 다른 모델로 다시 분석 (그 모델 하나만 시도) -->
              <div v-if="rcaResult.retry_models?.length" class="mt-2 d-flex flex-wrap align-center ga-2">
                <span class="text-caption">다른 모델로 다시 분석:</span>
                <v-btn
                  v-for="m in rcaResult.retry_models"
                  :key="`${m.provider}:${m.model}`"
                  size="small"
                  variant="outlined"
                  prepend-icon="mdi-refresh"
                  @click="rcaTarget && analyze(rcaTarget, m)"
                >
                  {{ m.label }}<span class="ml-1 text-caption" style="opacity: 0.7">· {{ m.model }}</span>
                </v-btn>
              </div>
            </v-alert>
            <div class="ai-answer-md" v-html="rcaHtml" @click="onAnswerClick" />
            <div class="text-caption text-medium-emphasis mt-3">
              에이전트는 원인 가설과 점검 순서만 제안합니다. 재처리·음소거·해결 처리는 이 화면의 기존 버튼으로 운영자가 직접 실행하세요.
            </div>
          </template>
        </v-card-text>
        <v-card-actions>
          <v-btn
            v-if="rcaResult?.run_id && auth.canViewAgentRuns"
            variant="text"
            prepend-icon="mdi-timeline-text-outline"
            :to="`/agent-runs?run=${rcaResult.run_id}`"
          >
            실행 기록 보기
          </v-btn>
          <v-spacer />
          <v-btn @click="rcaDialog = false">닫기</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <v-snackbar v-model="snack.show" :color="snack.color" timeout="2500">{{ snack.text }}</v-snackbar>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { marked } from 'marked';
import DOMPurify from 'dompurify';
import {
  AI,
  Incidents,
  type AiAnswer,
  type CallLogItem,
  type IncidentItem,
  type ModelRefItem,
} from '@/api/client';
import { formatDateTime } from '@/utils/format';
import { useAuthStore } from '@/stores/auth';
import { useRoute, useRouter } from 'vue-router';

const auth = useAuthStore();
const route = useRoute();
const router = useRouter();

// AI 분석에서 ?focus=ID 로 들어왔을 때 해당 row 강조 + auto-open
const focusedId = ref<number | null>(null);
const focusedRowExists = computed(
  () => focusedId.value != null && rows.value.some((r) => r.id === focusedId.value),
);

function rowProps({ item }: { item: IncidentItem }) {
  if (item.id === focusedId.value) {
    return { class: 'incident-focused-row' };
  }
  return {};
}

function clearFocus() {
  focusedId.value = null;
  router.replace({ path: '/incidents' });
}

const headers = [
  { title: '상태', key: 'state', width: 110 },
  { title: '발생 기간', key: 'detected_at', width: 220 },
  { title: '인터페이스 ID', key: 'interface_id', width: 110 },
  { title: '유형', key: 'type' },
  { title: '심각도', key: 'severity' },
  { title: '요약', key: 'summary' },
  { title: '관련 호출', key: 'related_log_count', width: 110 },
  { title: '해결 시각', key: 'resolved_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const, width: 260 },
];

const relatedHeaders = [
  { title: '시각', key: 'called_at' },
  { title: '#', key: 'id', width: 80 },
  { title: '상태', key: 'status', width: 100 },
  { title: 'HTTP', key: 'http_status', width: 80 },
  { title: '소요', key: 'duration_ms', width: 80 },
  { title: '재처리됨', key: 'is_reprocessed', width: 80, sortable: false },
  { title: '에러', key: 'error_message' },
];

const rows = ref<IncidentItem[]>([]);

// --- 장애 원인 분석 에이전트 ---
const rcaDialog = ref(false);
const rcaTarget = ref<IncidentItem | null>(null);
const rcaResult = ref<AiAnswer | null>(null);
const rcaLoadingId = ref<number | null>(null);
const rcaHtml = computed(() =>
  rcaResult.value ? DOMPurify.sanitize(marked.parse(rcaResult.value.answer, { async: false, gfm: true, breaks: true }) as string) : '',
);

async function analyze(item: IncidentItem, model: ModelRefItem | null = null) {
  rcaTarget.value = item;
  rcaResult.value = null;
  rcaDialog.value = true;
  rcaLoadingId.value = item.id;
  try {
    const res = await AI.rca(item.id, model ? { provider: model.provider, model: model.model } : null);
    rcaResult.value = res.data;
  } catch {
    rcaDialog.value = false;
    snack.text = '원인 분석에 실패했습니다';
    snack.color = 'error';
    snack.show = true;
  } finally {
    rcaLoadingId.value = null;
  }
}

// 답변 속 [#ID](/incidents?focus=ID) 링크를 SPA 라우팅으로
function onAnswerClick(e: MouseEvent) {
  const a = (e.target as HTMLElement).closest('a');
  const href = a?.getAttribute('href');
  if (href && href.startsWith('/')) {
    e.preventDefault();
    rcaDialog.value = false;
    router.push(href);
  }
}
const loading = ref(false);
const unresolvedOnly = ref(false);
const snack = reactive({ show: false, text: '', color: 'success' });

const relatedDialog = ref(false);
const relatedTarget = ref<IncidentItem | null>(null);
const relatedLogs = ref<CallLogItem[]>([]);
const relatedLoading = ref(false);
const retryingMode = ref<'latest' | 'all' | null>(null);

const retryableCount = computed(
  () => relatedLogs.value.filter((r) => r.status !== 'SUCCESS' && !r.is_reprocessed).length,
);

const unresolvedCount = computed(() => rows.value.filter((r) => !r.resolved_at).length);
const resolvedCount = computed(() => rows.value.filter((r) => !!r.resolved_at).length);

function sevColor(s: string) {
  return ({ critical: 'error', warning: 'warning', info: 'info' } as Record<string, string>)[s] ?? 'grey';
}

// 알림 룰 페이지와 라벨 통일 (info=참고 / warning=주의 / critical=긴급)
function sevLabel(s: string): string {
  return ({ critical: '긴급', warning: '주의', info: '참고' } as Record<string, string>)[s] ?? s;
}

const fmt = formatDateTime;

// 같은 날(YYYY-MM-DD) 인지 — 같은 날이면 시각만 노출해 가독성 확보
function sameDay(a: string, b: string): boolean {
  return a.slice(0, 10) === b.slice(0, 10);
}
function fmtTimeOnly(iso: string): string {
  const d = new Date(iso);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

async function load(only?: boolean) {
  if (only !== undefined) unresolvedOnly.value = only;
  loading.value = true;
  try {
    rows.value = (await Incidents.list({ unresolved_only: unresolvedOnly.value })).data;
  } finally {
    loading.value = false;
  }
}

// AI 드릴다운에서 매칭 실패 시 — 미해결만 토글을 끄고 전체 다시 로드
async function reloadAll() {
  unresolvedOnly.value = false;
  await load();
}

async function resolve(id: number) {
  await Incidents.resolve(id, '운영자 수동 해결 처리');
  Object.assign(snack, { show: true, text: `#${id} 해결로 표시됨`, color: 'success' });
  await load();
}

async function openRelated(incident: IncidentItem) {
  relatedTarget.value = incident;
  relatedDialog.value = true;
  await refreshRelated();
}

async function refreshRelated() {
  if (!relatedTarget.value) return;
  relatedLoading.value = true;
  try {
    relatedLogs.value = (await Incidents.relatedLogs(relatedTarget.value.id)).data;
  } finally {
    relatedLoading.value = false;
  }
}

async function retryRelated(mode: 'latest' | 'all') {
  if (!relatedTarget.value) return;
  if (mode === 'all') {
    if (!confirm(`전체 ${retryableCount.value}건을 재처리합니다. 외부 기관에 ${retryableCount.value}회 호출됩니다. 진행할까요?`)) return;
  }
  retryingMode.value = mode;
  try {
    const res = await Incidents.retryRelated(relatedTarget.value.id, mode);
    Object.assign(snack, {
      show: true,
      text: `${mode === 'latest' ? '최신 1건' : '전체'} 재처리 → 성공 제출 ${res.data.submitted}건 / 스킵 ${res.data.skipped}건`,
      color: 'success',
    });
    await refreshRelated();
    await load();
  } catch (e: any) {
    Object.assign(snack, { show: true, text: e?.response?.data?.detail ?? '재처리 실패', color: 'error' });
  } finally {
    retryingMode.value = null;
  }
}

onMounted(async () => {
  // ?focus=ID 가 있으면 해당 행 강조 + 미해결만 필터 해제 (해결된 사례도 보이게).
  // ?unresolved=1 이면 종 아이콘 클릭으로 진입 → 미해결만 토글 ON.
  const fp = Number(route.query.focus);
  if (Number.isFinite(fp) && fp > 0) {
    focusedId.value = fp;
    unresolvedOnly.value = false;
  } else if (route.query.unresolved === '1') {
    unresolvedOnly.value = true;
  }
  await load();
});

// 라우트 쿼리 변화 감지 — focus / unresolved 처리.
// 같은 페이지에 머물러도 query 가 바뀌면 watch 가 트리거됨.
watch(
  () => route.query,
  async (q) => {
    const n = Number(q.focus);
    if (Number.isFinite(n) && n > 0) {
      if (n !== focusedId.value) {
        focusedId.value = n;
        unresolvedOnly.value = false;
        await load();
      }
      return;
    }
    // focus 사라짐 → 강조 해제
    if (focusedId.value !== null) focusedId.value = null;
    // 종 아이콘으로 진입 → 미해결만 토글 + 데이터 새로고침
    if (q.unresolved === '1') {
      unresolvedOnly.value = true;
      await load();
    }
  },
);
</script>

<style scoped>
:deep(.incident-focused-row) {
  background-color: rgba(33, 150, 243, 0.12);
  outline: 2px solid #2196f3;
}
</style>