<template>
  <div>
    <div class="d-flex align-center flex-wrap ga-2 mb-2">
      <h2 class="text-h5">AI 모델 설정</h2>
      <v-spacer />
      <v-chip
        v-for="p in view?.providers ?? []"
        :key="p.provider"
        size="small"
        variant="tonal"
        :color="p.key_configured ? 'success' : 'grey'"
        :prepend-icon="p.key_configured ? 'mdi-key-variant' : 'mdi-key-remove'"
      >
        {{ providerName(p.provider) }} 키 {{ p.key_configured ? '있음' : '없음' }}
      </v-chip>
    </div>
    <div class="text-body-2 text-medium-emphasis mb-4">
      작업 종류별로 1·2순위 모델을 고릅니다. 고르면 짧은 시험 호출로 키·크레딧·모델 이름을 바로 확인하고,
      확인된 모델만 저장돼요. 둘 다 실패하면 기본 순서의 나머지 모델이 자동으로 대신합니다. 저장하면 다음 요청부터 바로 적용돼요.
    </div>

    <v-alert v-if="view && !view.can_edit" type="info" variant="tonal" density="compact" class="mb-4">
      <template v-if="view.is_demo_account">
        공개 데모 계정이라 <strong>보기만</strong> 할 수 있어요. 상태 확인은 10분 동안 기억한 결과를 보여 줍니다.
      </template>
      <template v-else>
        이 계정은 설정을 바꿀 수 없어요. 서버 <code>.env</code> 의 <code>AI_SETTINGS_ADMINS</code> 에 있는 관리자 계정만 저장할 수 있습니다.
      </template>
    </v-alert>
    <v-alert v-if="loadError" type="error" variant="tonal" density="compact" class="mb-4">{{ loadError }}</v-alert>
    <v-progress-linear v-if="!view && !loadError" indeterminate color="primary" />

    <template v-if="view">
      <v-card v-for="lv in view.levels" :key="lv.level" class="mb-4">
        <v-card-title class="d-flex align-center flex-wrap ga-2">
          <span>{{ lv.label }}</span>
          <span class="text-caption text-medium-emphasis">{{ lv.agents }}</span>
          <v-spacer />
          <v-chip size="x-small" variant="tonal" :color="lv.saved ? 'primary' : 'grey'">
            {{ lv.saved ? '관리자 설정' : '기본 순서' }}
          </v-chip>
        </v-card-title>
        <v-card-text>
          <v-row dense>
            <v-col v-for="rank in [0, 1]" :key="rank" cols="12" md="6">
              <v-select
                v-model="draft[lv.level][rank]"
                :items="rank === 0 ? catalogItems : [{ value: '', title: '없음 (1순위만)' }, ...catalogItems]"
                item-title="title"
                item-value="value"
                :label="rank === 0 ? '1순위' : '2순위'"
                density="compact"
                variant="outlined"
                :disabled="!view.can_edit || saving"
                hide-details
                @update:model-value="(v: string) => onPick(lv.level, rank, v)"
              />
              <v-text-field
                v-if="draft[lv.level][rank] === CUSTOM"
                v-model="custom[lv.level][rank]"
                class="mt-2"
                label="직접 입력 (회사:모델 — 예: openai:gpt-6-luna)"
                density="compact"
                variant="outlined"
                hide-details
                @blur="checkCustom(lv.level, rank)"
                @keyup.enter="checkCustom(lv.level, rank)"
              />
              <div class="mt-1" style="min-height: 24px">
                <template v-if="refOf(lv.level, rank)">
                  <v-chip v-if="checking[keyOf(refOf(lv.level, rank)!)]" size="small" variant="tonal">
                    <v-progress-circular indeterminate size="12" width="2" class="mr-1" /> 시험 호출로 확인 중…
                  </v-chip>
                  <template v-else-if="checks[keyOf(refOf(lv.level, rank)!)]">
                    <v-chip
                      size="small"
                      variant="tonal"
                      :color="checks[keyOf(refOf(lv.level, rank)!)]!.ok ? 'success' : 'error'"
                      :title="checks[keyOf(refOf(lv.level, rank)!)]!.detail || ''"
                    >
                      {{ statusText(checks[keyOf(refOf(lv.level, rank)!)]!) }}
                    </v-chip>
                    <v-btn
                      v-if="view.can_edit"
                      size="x-small"
                      variant="text"
                      prepend-icon="mdi-refresh"
                      @click="runCheck(refOf(lv.level, rank)!, true)"
                    >
                      다시 확인
                    </v-btn>
                  </template>
                </template>
              </div>
            </v-col>
          </v-row>
          <div class="text-caption text-medium-emphasis mt-2">
            그다음 자동 대체: {{ fallbackText(lv) }}
          </div>
        </v-card-text>
      </v-card>

      <div class="d-flex align-center flex-wrap ga-2 mb-6">
        <span v-if="view.updated_at" class="text-caption text-medium-emphasis">
          마지막 저장 {{ formatDateTime(view.updated_at) }}
        </span>
        <v-spacer />
        <v-btn variant="text" :disabled="!view.can_edit || saving" @click="resetDefault">기본 순서로 되돌리기</v-btn>
        <v-btn color="primary" :loading="saving" :disabled="!view.can_edit || !chainsReady" @click="saveChains">
          저장
        </v-btn>
      </div>
      <div v-if="view.can_edit && !chainsReady" class="text-caption text-error mb-4 text-right">
        확인된 모델만 저장할 수 있어요
      </div>

      <v-card class="mb-4">
        <v-card-title>사용자에게 보여 줄 모델</v-card-title>
        <v-card-subtitle class="text-wrap">
          질문 화면의 모델 고르기 칸과 답이 안 나올 때의 「다른 모델로 다시 물어보기」 버튼에 나오는 모델이에요.
          체크하면 시험 호출로 확인합니다. 사용자 화면 이름은 비워 두면 자동(빠른 답 / 꼼꼼한 답)이에요.
          공개 데모 계정에는 입력 단가가 ${{ view.demo_max_input_per_1m_usd }}/100만 토큰 이하인 모델(데모 허용)만 보이고,
          데모 계정 전체의 하루 비용이 ${{ view.demo_daily_budget_usd }}을 넘으면 AI 를 멈춥니다.
        </v-card-subtitle>
        <v-card-text>
          <v-table density="compact">
            <thead>
              <tr>
                <th style="width: 40px"></th>
                <th>모델</th>
                <th>사용자 화면 이름 (비우면 자동)</th>
                <th class="text-right">단가 (100만 토큰당 입력/출력)</th>
                <th>데모</th>
                <th>상태</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="m in view.catalog" :key="keyOf(m)">
                <td>
                  <v-checkbox-btn
                    :model-value="userPicked.has(keyOf(m))"
                    :disabled="!view.can_edit || savingUsers || !m.key_configured"
                    @update:model-value="(v: boolean) => toggleUser(m, v)"
                  />
                </td>
                <td>
                  <span class="text-caption text-medium-emphasis">{{ providerName(m.provider) }}</span>
                  <code class="ml-1">{{ m.model }}</code>
                  <span v-if="!m.key_configured" class="text-caption text-error ml-1">(키 없음)</span>
                </td>
                <td style="min-width: 160px">
                  <v-text-field
                    v-if="userPicked.has(keyOf(m))"
                    v-model="userLabels[keyOf(m)]"
                    :placeholder="m.default_label"
                    density="compact"
                    variant="underlined"
                    hide-details
                    maxlength="20"
                    :disabled="!view.can_edit || savingUsers"
                  />
                  <span v-else class="text-medium-emphasis">{{ m.default_label }}</span>
                </td>
                <td class="text-right text-caption">
                  {{ m.input_per_1m_usd != null ? `$${m.input_per_1m_usd} / $${m.output_per_1m_usd}` : '단가 없음' }}
                </td>
                <td>
                  <v-chip v-if="m.demo" size="x-small" color="success" variant="tonal">데모 허용</v-chip>
                </td>
                <td>
                  <v-chip v-if="checking[keyOf(m)]" size="x-small" variant="tonal">확인 중…</v-chip>
                  <v-chip
                    v-else-if="checks[keyOf(m)]"
                    size="x-small"
                    variant="tonal"
                    :color="checks[keyOf(m)]!.ok ? 'success' : 'error'"
                    :title="checks[keyOf(m)]!.detail || ''"
                  >
                    {{ statusText(checks[keyOf(m)]!) }}
                  </v-chip>
                </td>
              </tr>
            </tbody>
          </v-table>
          <div class="d-flex mt-3">
            <v-spacer />
            <v-btn
              color="primary"
              variant="tonal"
              :loading="savingUsers"
              :disabled="!view.can_edit || !usersReady"
              @click="saveUsers"
            >
              사용자 모델 저장
            </v-btn>
          </div>
        </v-card-text>
      </v-card>
    </template>

    <v-snackbar v-model="snack.show" :color="snack.color" timeout="4000">{{ snack.text }}</v-snackbar>
  </div>
</template>

<script setup lang="ts">
defineOptions({ name: 'AiModels' });

import { computed, onMounted, reactive, ref } from 'vue';
import { AiModels, type AiModelsView, type ModelCheck, type ModelLevel, type ModelRefItem } from '@/api/client';
import { formatDateTime } from '@/utils/format';

const CUSTOM = '__custom__';
type Level = 'fast' | 'balanced' | 'top';

const view = ref<AiModelsView | null>(null);
const loadError = ref('');
const saving = ref(false);
const savingUsers = ref(false);
const snack = reactive({ show: false, text: '', color: 'success' });
const draft = reactive<Record<Level, [string, string]>>({ fast: ['', ''], balanced: ['', ''], top: ['', ''] });
const custom = reactive<Record<Level, [string, string]>>({ fast: ['', ''], balanced: ['', ''], top: ['', ''] });
const checks = reactive<Record<string, ModelCheck | null>>({});
const checking = reactive<Record<string, boolean>>({});
const userPicked = ref<Set<string>>(new Set());
// 사용자 화면 쉬운 이름 (관리자 입력, 비우면 자동)
const userLabels = ref<Record<string, string>>({});

const PROVIDER_NAMES: Record<string, string> = { openai: 'OpenAI', anthropic: 'Anthropic' };
function providerName(p: string) {
  return PROVIDER_NAMES[p] ?? p;
}
function keyOf(r: ModelRefItem) {
  return `${r.provider}:${r.model}`;
}
function parseKey(k: string): ModelRefItem | null {
  const i = k.indexOf(':');
  if (i <= 0 || i === k.length - 1) return null;
  return { provider: k.slice(0, i).trim().toLowerCase(), model: k.slice(i + 1).trim() };
}

const catalogItems = computed(() => [
  ...(view.value?.catalog ?? []).map((m) => ({
    value: keyOf(m),
    title: `${providerName(m.provider)} ${m.model}${m.key_configured ? '' : ' (키 없음)'}`,
  })),
  { value: CUSTOM, title: '직접 입력…' },
]);

function refOf(level: Level, rank: number): ModelRefItem | null {
  const v = draft[level][rank];
  if (!v) return null;
  return v === CUSTOM ? parseKey(custom[level][rank]) : parseKey(v);
}

function statusText(c: ModelCheck) {
  if (c.ok) return `✅ 사용 가능${c.latency_ms != null ? ` · ${(c.latency_ms / 1000).toFixed(1)}초` : ''}`;
  return `⛔ 사용 불가: ${c.reason}`;
}

function fallbackText(lv: ModelLevel) {
  const picked = new Set([0, 1].map((r) => refOf(lv.level, r)).filter(Boolean).map((r) => keyOf(r!)));
  const rest = lv.default_chain.filter((r) => !picked.has(keyOf(r)));
  return rest.length ? rest.map((r) => `${providerName(r.provider)} ${r.model}`).join(' → ') : '없음';
}

async function runCheck(ref: ModelRefItem, force = false) {
  const k = keyOf(ref);
  if (checking[k]) return;
  checking[k] = true;
  try {
    checks[k] = (await AiModels.check(ref, force)).data;
  } catch (e: any) {
    checks[k] = { ...ref, ok: false, kind: 'error', reason: e?.response?.data?.detail ?? '확인하지 못했어요', checked_at: '' };
  } finally {
    checking[k] = false;
  }
}

function onPick(level: Level, rank: number, v: string) {
  if (v === CUSTOM || !v) return;
  const r = parseKey(v);
  if (r && !checks[v]) runCheck(r);
}

function checkCustom(level: Level, rank: number) {
  const r = parseKey(custom[level][rank]);
  if (r && !checks[keyOf(r)]) runCheck(r);
}

const chainsReady = computed(() =>
  (['fast', 'balanced', 'top'] as Level[]).every((lv) => {
    const refs = [0, 1].map((r) => refOf(lv, r));
    if (!refs[0] && draft[lv][1]) return false; // 2순위만 고를 수 없음
    return refs.filter(Boolean).every((r) => checks[keyOf(r!)]?.ok);
  }),
);
const usersReady = computed(() => [...userPicked.value].every((k) => checks[k]?.ok));

function applyView(v: AiModelsView) {
  view.value = v;
  for (const lv of v.levels) {
    const src = lv.saved ?? lv.effective.slice(0, 2);
    const keys: [string, string] = ['', ''];
    src.slice(0, 2).forEach((r, i) => {
      const inCatalog = v.catalog.some((m) => keyOf(m) === keyOf(r));
      keys[i] = inCatalog ? keyOf(r) : CUSTOM;
      if (!inCatalog) custom[lv.level][i] = keyOf(r);
    });
    draft[lv.level] = keys;
    lv.checks.forEach((c) => {
      if (c) checks[keyOf(c)] = c;
    });
  }
  for (const m of v.user_models) if (m.check) checks[keyOf(m)] = m.check;
  userPicked.value = new Set(v.user_models.map(keyOf));
  userLabels.value = Object.fromEntries(v.user_models.filter((m) => m.custom_label).map((m) => [keyOf(m), m.label]));
}

async function load() {
  loadError.value = '';
  try {
    applyView((await AiModels.get()).data);
  } catch (e: any) {
    loadError.value = e?.response?.data?.detail ?? '모델 설정을 불러오지 못했어요.';
    return;
  }
  // 화면을 열 때 지금 고른 모델·사용자 모델 상태 확인 (10분 기억한 결과가 있으면 그대로 — 비용 없음)
  const refs = new Map<string, ModelRefItem>();
  for (const lv of view.value!.levels) for (const r of [0, 1].map((i) => refOf(lv.level, i))) if (r) refs.set(keyOf(r), r);
  for (const k of userPicked.value) {
    const r = parseKey(k);
    if (r) refs.set(k, r);
  }
  await Promise.all([...refs.entries()].filter(([k]) => !checks[k]).map(([, r]) => runCheck(r)));
}

function toggleUser(m: ModelRefItem, on: boolean) {
  const next = new Set(userPicked.value);
  if (on) {
    next.add(keyOf(m));
    if (!checks[keyOf(m)]) runCheck(m);
  } else next.delete(keyOf(m));
  userPicked.value = next;
}

function toast(text: string, color = 'success') {
  Object.assign(snack, { show: true, text, color });
}

async function saveChains() {
  const chains: Record<string, ModelRefItem[]> = {};
  for (const lv of ['fast', 'balanced', 'top'] as Level[]) {
    const refs = [0, 1].map((r) => refOf(lv, r)).filter(Boolean) as ModelRefItem[];
    if (refs.length) chains[lv] = refs;
  }
  saving.value = true;
  try {
    applyView((await AiModels.save(chains)).data);
    toast('저장했어요. 다음 요청부터 적용돼요.');
  } catch (e: any) {
    toast(e?.response?.data?.detail ?? '저장하지 못했어요.', 'error');
  } finally {
    saving.value = false;
  }
}

async function resetDefault() {
  if (!confirm('관리자 설정을 지우고 기본 순서(Claude haiku → OpenAI luna)로 되돌릴까요?')) return;
  saving.value = true;
  try {
    applyView((await AiModels.save(null)).data);
    toast('기본 순서로 되돌렸어요.');
  } catch (e: any) {
    toast(e?.response?.data?.detail ?? '되돌리지 못했어요.', 'error');
  } finally {
    saving.value = false;
  }
}

async function saveUsers() {
  savingUsers.value = true;
  try {
    const models = [...userPicked.value]
      .map((k) => {
        const r = parseKey(k);
        return r ? { ...r, label: (userLabels.value[k] ?? '').trim() } : null;
      })
      .filter(Boolean) as (ModelRefItem & { label: string })[];
    applyView((await AiModels.saveUserModels(models)).data);
    toast('사용자 모델을 저장했어요.');
  } catch (e: any) {
    toast(e?.response?.data?.detail ?? '저장하지 못했어요.', 'error');
  } finally {
    savingUsers.value = false;
  }
}

onMounted(load);
</script>
