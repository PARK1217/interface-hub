<template>
  <!-- /demo — 관리자 데모 계정으로 바로 로그인 (로그인 화면을 거치지 않음) -->
  <div class="demo-entry">
    <div v-if="!error" class="demo-box">
      <div class="demo-title">Interface Hub 데모</div>
      <div class="demo-sub">{{ label }} 데모 계정으로 들어가는 중…</div>
      <div class="demo-bar"><span /></div>
    </div>
    <div v-else class="demo-box">
      <div class="demo-title">데모로 들어가지 못했어요</div>
      <div class="demo-sub">{{ error }}</div>
      <router-link to="/login" class="demo-link">로그인 화면으로</router-link>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAuthStore } from '@/stores/auth';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const error = ref('');

const ACCOUNTS: Record<string, string> = { admin: '관리자', operator: '운영자', viewer: '감사자' };
const account = computed(() => {
  const q = String(route.query.as ?? 'admin').toLowerCase();
  return q in ACCOUNTS ? q : 'admin';
});
const label = computed(() => ACCOUNTS[account.value]);

onMounted(async () => {
  try {
    await auth.demoLogin(account.value);
    router.replace((route.query.next as string) || '/dashboard');
  } catch (e: any) {
    error.value = e?.response?.data?.detail ?? '잠시 뒤 다시 시도해 주세요.';
  }
});
</script>

<style scoped>
.demo-entry {
  position: fixed;
  inset: 0;
  background: #1b2530;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.demo-box {
  width: 100%;
  max-width: 360px;
  background: #fff;
  border-radius: 12px;
  border-top: 4px solid #14b8a6;
  padding: 24px;
  text-align: center;
  font-family: system-ui, sans-serif;
}
.demo-title {
  font-size: 18px;
  font-weight: 600;
  margin-bottom: 6px;
}
.demo-sub {
  font-size: 14px;
  color: #5b6672;
  margin-bottom: 16px;
}
.demo-bar {
  height: 4px;
  background: #e6edf1;
  border-radius: 2px;
  overflow: hidden;
  position: relative;
}
.demo-bar span {
  position: absolute;
  top: 0;
  height: 100%;
  width: 35%;
  background: #14b8a6;
  animation: demo-slide 1.1s ease-in-out infinite;
}
@keyframes demo-slide {
  0% { left: -35%; }
  100% { left: 100%; }
}
.demo-link {
  color: #0f766e;
  font-size: 14px;
}
</style>
