import { createApp } from 'vue';
import { createPinia } from 'pinia';
import VueApexCharts from 'vue3-apexcharts';

import App from './App.vue';
import router from './router';
import vuetify from './plugins/vuetify';

import '@mdi/font/css/materialdesignicons.css';
import 'vuetify/styles';
import '@/styles/app.css';

const app = createApp(App);
app.use(createPinia());
app.use(router);
app.use(vuetify);
app.use(VueApexCharts);
app.mount('#app');

// 아이콘 글꼴(Material Design Icons)이 늦게 오면 글자 자리에 ☒ 상자가 보임 →
// 글꼴을 다 받을 때까지 아이콘을 투명하게 두고(app.css), 받으면 html.mdi-ready 로 보이게. 못 받아도 4초 뒤엔 보이게.
const markIconsReady = () => document.documentElement.classList.add('mdi-ready');
setTimeout(markIconsReady, 4000);
if (document.fonts?.load) {
  document.fonts.load('24px "Material Design Icons"').then(markIconsReady, markIconsReady);
} else {
  markIconsReady();
}