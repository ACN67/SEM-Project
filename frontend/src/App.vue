<script setup>
import { computed } from 'vue'
import { routeFor, useRoute } from './stores/navigation.js'
import HomePage from './pages/HomePage.vue'
import CreatePage from './pages/CreatePage.vue'
import JobPage from './pages/JobPage.vue'
import ReaderPage from './pages/ReaderPage.vue'

const hash = useRoute()
const route = computed(() => routeFor(hash.value))
</script>

<template>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="#/">
        <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
        <span>产业研究工作台</span>
      </a>
      <nav class="topnav" aria-label="主导航">
        <a href="#/" :aria-current="route.page === 'home' ? 'page' : undefined">报告列表</a>
        <a href="#/new" :aria-current="route.page === 'new' ? 'page' : undefined">新建报告</a>
      </nav>
    </div>
  </header>
  <main class="shell">
    <HomePage v-if="route.page === 'home'" key="home" />
    <CreatePage v-else-if="route.page === 'new'" key="new" />
    <JobPage v-else-if="route.page === 'job'" :key="hash" :job-id="route.jobId" />
    <ReaderPage v-else-if="route.page === 'reader'" :key="hash" :report-id="route.reportId" :version-id="route.versionId" />
    <section v-else class="panel empty">
      <h1>页面不存在</h1>
      <a href="#/" class="button">返回报告列表</a>
    </section>
  </main>
</template>
