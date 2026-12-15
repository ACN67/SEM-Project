<script setup>
import { computed } from 'vue'
import { routeFor, useRoute } from './stores/navigation.js'
import LandingPage from './pages/LandingPage.vue'
import DemoPage from './pages/DemoPage.vue'
import ReportsPage from './pages/HomePage.vue'
import CreatePage from './pages/CreatePage.vue'
import JobPage from './pages/JobPage.vue'
import ReaderPage from './pages/ReaderPage.vue'
import AdminKbPage from './pages/AdminKbPage.vue'

const hash = useRoute()
const route = computed(() => routeFor(hash.value))
</script>

<template>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="#/">
        <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
        <span>产业智能报告自动生成系统</span>
      </a>
      <nav class="topnav" aria-label="主导航">
        <a href="#/demo" :aria-current="route.page === 'demo' ? 'page' : undefined">演示</a>
        <a href="#/reports" :aria-current="route.page === 'reports' ? 'page' : undefined">我的报告</a>
        <a href="#/new" :aria-current="route.page === 'new' ? 'page' : undefined">新建报告</a>
        <a href="#/admin/kb" :aria-current="route.page === 'admin-kb' ? 'page' : undefined">知识库管理</a>
        <a href="#/" :aria-current="route.page === 'home' ? 'page' : undefined">首页</a>
      </nav>
    </div>
  </header>
  <main :class="{ shell: route.page !== 'home' }">
    <LandingPage v-if="route.page === 'home'" />
    <DemoPage v-else-if="route.page === 'demo'" />
    <ReportsPage v-else-if="route.page === 'reports'" />
    <CreatePage v-else-if="route.page === 'new'" key="new" />
    <AdminKbPage v-else-if="route.page === 'admin-kb'" />
    <JobPage v-else-if="route.page === 'job'" :key="hash" :job-id="route.jobId" />
    <ReaderPage v-else-if="route.page === 'reader'" :key="hash" :report-id="route.reportId" :version-id="route.versionId" />
    <section v-else class="panel empty">
      <h1>页面不存在</h1>
      <a href="#/reports" class="button">返回报告列表</a>
    </section>
  </main>
</template>
