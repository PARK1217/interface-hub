<template>
  <div>
    <div class="d-flex align-center flex-wrap ga-2 mb-2">
      <h2 class="text-h5">AI 호출 기록</h2>
      <v-chip size="small" color="grey" variant="tonal" prepend-icon="mdi-shield-lock-outline">ADMIN 만</v-chip>
      <v-spacer />
      <v-btn variant="tonal" prepend-icon="mdi-refresh" :loading="loading" @click="load">새로고침</v-btn>
    </div>
    <div class="text-body-2 text-medium-emphasis mb-4">
      AI 를 부른 한 번 한 번(실패한 시도·2순위 시도 포함)을 끝까지 따라가 봅니다. 보낸 글·받은 글 원문은 데모 계정·관리자 본인·
      시험 호출만 개인정보를 가려 {{ keepDays }}일 보관하고, 다른 계정의 실제 업무 질문은 숫자·구조만 남깁니다.
    </div>

    <v-card>
      <v-card-title class="d-flex align-center flex-wrap ga-2">
        <v-btn-toggle v-model="f.period" density="compact" mandatory color="primary" variant="outlined">
          <v-btn value="today">오늘</v-btn>
          <v-btn value="7d">7일</v-btn>
          <v-btn value="30d">30일</v-btn>
          <v-btn value="all">전체</v-btn>
        </v-btn-toggle>
        <v-select v-model="f.feature" :items="featureItems" label="기능" density="compact" variant="outlined"
                  clearable hide-details style="max-width: 160px" />
        <v-select v-model="f.owner_type" :items="ownerItems" label="사용자 구분" density="compact" variant="outlined"
                  clearable hide-details style="max-width: 150px" />
        <v-text-field v-model="f.model" label="모델" density="compact" variant="outlined" clearable hide-details
                      style="max-width: 190px" />
        <v-select v-model="f.status" :items="statusItems" label="결과" density="compact" variant="outlined"
                  clearable hide-details style="max-width: 130px" />
        <v-checkbox v-model="f.fallback" label="2순위 시도만" density="compact" hide-details />
      </v-card-title>
      <v-data-table-server
        :headers="headers"
        :items="items"
        :items-length="total"
        :loading="loading"
        :items-per-page="perPage"
        :page="page"
        density="compact"
        hover
        @update:options="onOptions"
        @click:row="onRow"
      >
        <template #item.ts="{ item }"><span class="text-caption">{{ formatDateTime(item.ts) }}</span></template>
        <template #item.feature="{ item }">
          {{ featureName(item.feature) }}
          <span v-if="item.agent && item.feature !== 'model_check'" class="text-caption text-medium-emphasis">
            · {{ agentName(item.agent) }}
          </span>
        </template>
        <template #item.owner_type="{ item }">{{ ownerName(item.owner_type) }}</template>
        <template #item.model="{ item }">
          <code>{{ item.model }}</code>
          <v-chip v-if="item.rank > 1" size="x-small" color="orange" variant="tonal" class="ml-1">{{ item.rank }}순위</v-chip>
        </template>
        <template #item.tokens="{ item }">
          <span v-if="item.input_tokens != null">{{ num(item.input_tokens) }} / {{ num(item.output_tokens) }}</span>
          <span v-else class="text-caption text-medium-emphasis">-</span>
        </template>
        <template #item.cost="{ item }">{{ costText(item) }}</template>
        <template #item.latency_ms="{ item }">{{ item.latency_ms ?? '-' }} ms</template>
        <template #item.status="{ item }">
          <v-chip size="small" :color="item.status === 'ok' ? 'success' : 'error'" variant="tonal">
            {{ item.status === 'ok' ? '성공' : errorName(item.error_code) }}
          </v-chip>
          <v-icon v-if="item.raw_kept" size="x-small" icon="mdi-text-box-outline" class="ml-1" title="원문 있음" />
        </template>
      </v-data-table-server>
    </v-card>

    <!-- 호출 상세 -->
    <v-dialog v-model="detailOpen" max-width="1100" scrollable>
      <v-card v-if="d">
        <v-card-title class="d-flex align-center flex-wrap ga-2">
          <span>AI 호출</span>
          <v-chip size="small" :color="d.status === 'ok' ? 'success' : 'error'" variant="tonal">
            {{ d.status === 'ok' ? '성공' : errorName(d.error_code) }}
          </v-chip>
          <v-chip size="small" variant="outlined"><code>{{ d.provider }} · {{ d.model }}</code> · {{ d.rank }}순위</v-chip>
          <v-spacer />
          <template v-if="d.run_calls.length > 1">
            <v-btn size="small" variant="text" prepend-icon="mdi-chevron-left" :disabled="runIdx <= 0"
                   @click="open(d.run_calls[runIdx - 1].id)">앞 호출</v-btn>
            <span class="text-caption">{{ runIdx + 1 }} / {{ d.run_calls.length }}</span>
            <v-btn size="small" variant="text" append-icon="mdi-chevron-right" :disabled="runIdx >= d.run_calls.length - 1"
                   @click="open(d.run_calls[runIdx + 1].id)">뒤 호출</v-btn>
          </template>
        </v-card-title>
        <v-card-text>
          <!-- 1. 언제·누가·어디서 -->
          <div class="section-title">언제 · 누가 · 어디서</div>
          <dl class="kv">
            <dt>시각</dt><dd>{{ formatDateTime(d.ts) }}</dd>
            <dt>사용자 구분</dt><dd>{{ ownerName(d.owner_type) }}</dd>
            <dt>기능</dt><dd>{{ featureName(d.feature) }}<span v-if="d.agent"> · {{ agentName(d.agent) }}</span></dd>
            <dt>실행 id</dt>
            <dd>
              <template v-if="d.run_id">
                <code>{{ d.run_id }}</code>
                <v-btn size="x-small" variant="text" :to="`/agent-runs?run=${d.run_id}`">실행 흐름 보기</v-btn>
              </template>
              <span v-else class="text-medium-emphasis">없음 (시험 호출)</span>
            </dd>
          </dl>

          <!-- 2. 보낸 것 -->
          <div class="section-title">보낸 것</div>
          <dl class="kv">
            <dt>모델 · 설정</dt>
            <dd><code>{{ d.provider }} · {{ d.model }}</code> <span class="text-caption">{{ settingsText(d.settings) }}</span></dd>
            <dt>시스템 프롬프트</dt>
            <dd>
              <template v-if="d.system_prompt">
                <v-chip size="x-small" variant="outlined" class="mr-1">v{{ d.system_hash?.slice(0, 8) }}</v-chip>
                <span class="text-caption text-medium-emphasis">처음 쓴 때 {{ formatDateTime(d.system_first_seen!) }}</span>
                <LongText :text="d.system_prompt" />
              </template>
              <span v-else class="text-medium-emphasis">없음</span>
            </dd>
            <dt>사용자 프롬프트</dt>
            <dd>
              <LongText v-if="d.user_text" :text="d.user_text" />
              <span v-else class="text-medium-emphasis">{{ rawMissing(d, d.user_chars) }}</span>
            </dd>
            <dt>함께 보낸 근거</dt>
            <dd>
              <span v-if="!d.context_refs?.tools?.length" class="text-medium-emphasis">없음</span>
              <v-chip v-for="t in d.context_refs?.tools ?? []" :key="t.tool" size="x-small" variant="tonal"
                      :color="t.error ? 'error' : undefined" class="mr-1">
                {{ t.tool }}{{ t.chars != null ? ` · ${num(t.chars)}자` : '' }}{{ t.error ? ' · 실패' : '' }}
              </v-chip>
            </dd>
          </dl>

          <!-- 3. 받은 것 -->
          <div class="section-title">받은 것</div>
          <dl class="kv">
            <dt>출력</dt>
            <dd>
              <LongText v-if="d.output_text" :text="d.output_text" />
              <span v-else class="text-medium-emphasis">{{ rawMissing(d, d.output_chars) }}</span>
              <v-chip v-if="d.truncated" size="x-small" color="warning" variant="tonal" class="ml-1">64KB 넘어 잘림</v-chip>
            </dd>
            <dt v-if="d.response_model && d.response_model !== d.model">응답 모델</dt>
            <dd v-if="d.response_model && d.response_model !== d.model"><code>{{ d.response_model }}</code></dd>
          </dl>

          <!-- 4. 출처 -->
          <div class="section-title">출처</div>
          <div class="mb-3">
            <span v-if="!d.context_refs?.sources?.length" class="text-medium-emphasis text-body-2">없음</span>
            <v-chip v-for="s in d.context_refs?.sources ?? []" :key="s.incident_id" size="small" variant="outlined"
                    class="mr-1" :to="`/incidents?focus=${s.incident_id}`">
              장애 #{{ s.incident_id }} · 유사도 {{ s.score?.toFixed(2) }}
            </v-chip>
          </div>

          <!-- 5. 결과 -->
          <div class="section-title">결과</div>
          <dl class="kv">
            <dt>토큰 (입/출/캐시)</dt>
            <dd>{{ d.input_tokens ?? '-' }} / {{ d.output_tokens ?? '-' }} / {{ d.cache_tokens ?? 0 }}</dd>
            <dt>비용</dt><dd>{{ costText(d) }}</dd>
            <dt>걸린 시간</dt><dd>{{ d.latency_ms ?? '-' }} ms</dd>
            <template v-if="d.status === 'error'">
              <dt>오류</dt>
              <dd class="text-error">{{ errorName(d.error_code) }}<LongText v-if="d.error_message" :text="d.error_message" /></dd>
            </template>
            <dt v-if="d.rank > 1">대체</dt>
            <dd v-if="d.rank > 1">앞 순위 모델이 실패해 {{ d.rank }}순위로 시도한 호출</dd>
          </dl>
        </v-card-text>
        <v-card-actions><v-spacer /><v-btn @click="detailOpen = false">닫기</v-btn></v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'LlmCalls' });

import { computed, defineComponent, h, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { LlmCalls, type LlmCallDetail, type LlmCallRow } from '@/api/client';
import { formatDateTime } from '@/utils/format';

// 긴 글: 접어 두고 펼치기 + 복사
const LongText = defineComponent({
  props: { text: { type: String, required: true } },
  setup(props) {
    const open = ref(false);
    const copied = ref(false);
    const copy = async () => {
      try {
        await navigator.clipboard.writeText(props.text);
        copied.value = true;
        setTimeout(() => (copied.value = false), 1500);
      } catch {
        /* 클립보드를 못 쓰는 환경 */
      }
    };
    return () =>
      h('div', { class: 'long-text' }, [
        h('pre', { class: open.value ? 'open' : '' }, props.text),
        h('div', { class: 'long-actions' }, [
          props.text.length > 300
            ? h('button', { type: 'button', onClick: () => (open.value = !open.value) }, open.value ? '접기' : `펼치기 (${props.text.length.toLocaleString()}자)`)
            : null,
          h('button', { type: 'button', onClick: copy }, copied.value ? '복사됨' : '복사'),
        ]),
      ]);
  },
});

const route = useRoute();
const router = useRouter();

const f = reactive<{ period: string; feature: string | null; owner_type: string | null; model: string | null; status: string | null; fallback: boolean }>({
  period: '7d', feature: null, owner_type: null, model: null, status: null, fallback: false,
});
const items = ref<LlmCallRow[]>([]);
const total = ref(0);
const keepDays = ref(30);
const loading = ref(false);
const page = ref(1);
const perPage = ref(25);
const detailOpen = ref(false);
const d = ref<LlmCallDetail | null>(null);
const runIdx = computed(() => (d.value ? d.value.run_calls.findIndex((x) => x.id === d.value!.id) : -1));

const FEATURES: Record<string, string> = { chat: 'AI 분석(채팅)', incident: '장애 원인 분석', model_check: '시험 호출' };
const OWNERS: Record<string, string> = { admin: '관리자', member: '회원', demo: '데모', system: '시스템' };
const AGENTS: Record<string, string> = {
  router: '안내', stats_agent: '통계 분석', config_agent: '설정 점검', case_agent: '장애 사례 검색', rca_agent: '원인 분석',
};
const ERRORS: Record<string, string> = {
  no_credit: '크레딧 없음', quota: '한도 소진', rate_limited: '요청 몰림', timeout: '시간 초과', no_model: '모델 없음',
  bad_key: '키 틀림', no_key: '키 없음', empty: '빈 답', error: '오류',
};
const featureItems = Object.entries(FEATURES).map(([value, title]) => ({ value, title }));
const ownerItems = Object.entries(OWNERS).map(([value, title]) => ({ value, title }));
const statusItems = [{ value: 'ok', title: '성공' }, { value: 'error', title: '실패' }];
const headers = [
  { title: '시각', key: 'ts', width: 160, sortable: false },
  { title: '기능', key: 'feature', sortable: false },
  { title: '사용자', key: 'owner_type', sortable: false },
  { title: '모델', key: 'model', sortable: false },
  { title: '토큰 (입/출)', key: 'tokens', align: 'end' as const, sortable: false },
  { title: '비용', key: 'cost', align: 'end' as const, sortable: false },
  { title: '시간', key: 'latency_ms', align: 'end' as const, sortable: false },
  { title: '결과', key: 'status', sortable: false },
];

const featureName = (k: string) => FEATURES[k] ?? k;
const ownerName = (k: string | null) => (k ? (OWNERS[k] ?? k) : '-');
const agentName = (k: string) => AGENTS[k] ?? k;
const errorName = (k: string | null) => (k ? (ERRORS[k] ?? k) : '실패');
const num = (n: number | null | undefined) => (n ?? 0).toLocaleString('ko-KR');
function costText(c: LlmCallRow) {
  if (c.cost_usd == null) return c.input_tokens == null ? '-' : '단가 없음';
  const usd = c.cost_usd === 0 ? '$0' : `$${c.cost_usd.toLocaleString('en-US', { maximumSignificantDigits: 3 })}`;
  return c.cost_krw != null ? `${usd} · ₩${Number(c.cost_krw).toLocaleString('ko-KR')}` : usd;
}
function settingsText(s: Record<string, unknown> | null) {
  if (!s) return '';
  const parts = [];
  if (s.max_tokens != null) parts.push(`최대 토큰 ${s.max_tokens}`);
  if (s.timeout_s != null) parts.push(`제한 ${s.timeout_s}초`);
  if (s.temperature != null) parts.push(`온도 ${s.temperature}`);
  return parts.join(' · ');
}
function rawMissing(c: LlmCallDetail, chars: number | null) {
  const size = chars != null ? ` (${chars.toLocaleString()}자)` : '';
  if (c.raw_purged_at) return `원문 보관 기간(${keepDays.value}일)이 지나 지움${size}`;
  if (!c.raw_kept) return `원문을 남기지 않는 호출 — 회원의 실제 사용은 숫자·구조만${size}`;
  return '없음';
}

async function load() {
  loading.value = true;
  try {
    const params: Record<string, unknown> = {
      period: f.period, limit: perPage.value, offset: (page.value - 1) * perPage.value,
      feature: f.feature || undefined, owner_type: f.owner_type || undefined, model: f.model || undefined,
      status: f.status || undefined, fallback: f.fallback || undefined,
    };
    const res = (await LlmCalls.list(params)).data;
    items.value = res.items;
    total.value = res.total;
    keepDays.value = res.raw_keep_days;
  } finally {
    loading.value = false;
  }
}
function onOptions(o: { page: number; itemsPerPage: number }) {
  page.value = o.page;
  perPage.value = o.itemsPerPage;
  load();
}
function onRow(_e: unknown, r: { item: LlmCallRow }) {
  open(r.item.id);
}
async function open(id: string) {
  d.value = (await LlmCalls.get(id)).data;
  detailOpen.value = true;
  if (route.query.call !== id) router.replace({ query: { ...route.query, call: id } });
}
watch(() => [f.period, f.feature, f.owner_type, f.model, f.status, f.fallback], () => {
  page.value = 1;
  load();
});
watch(detailOpen, (v) => {
  if (!v && route.query.call) {
    const q = { ...route.query };
    delete q.call;
    router.replace({ query: q });
  }
});
onMounted(() => {
  if (typeof route.query.call === 'string') open(route.query.call);
});
</script>

<style scoped>
.section-title {
  font-weight: 600;
  margin: 12px 0 6px;
  border-left: 3px solid rgb(var(--v-theme-primary));
  padding-left: 8px;
}
.kv {
  display: grid;
  grid-template-columns: 140px 1fr;
  gap: 6px 12px;
  margin-bottom: 8px;
}
.kv dt {
  color: rgba(0, 0, 0, 0.6);
  font-size: 13px;
}
.kv dd {
  margin: 0;
  min-width: 0;
}
:deep(.long-text pre) {
  white-space: pre-wrap;
  word-break: break-word;
  background: rgba(0, 0, 0, 0.04);
  padding: 8px;
  border-radius: 4px;
  font-size: 12px;
  max-height: 140px;
  overflow: hidden;
  margin: 4px 0 2px;
}
:deep(.long-text pre.open) {
  max-height: none;
}
:deep(.long-actions) {
  display: flex;
  gap: 12px;
  font-size: 12px;
}
:deep(.long-actions button) {
  color: rgb(var(--v-theme-primary));
}
</style>
