<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { api, errorText } from '../api/client.js'
import { jobLink, reportLink } from '../stores/navigation.js'
import { reportName } from '../types/workflow.js'
import StatusBadge from '../components/StatusBadge.vue'

const result = ref(null)
const loading = ref(false)
const error = ref('')
const page = ref(1)
let controller
async function load(target = page.value) {
  controller?.abort()
  const current = new AbortController()
  controller = current
  loading.value = true
  error.value = ''
  try {
    const next = await api.reports(target, current.signal)
    if (current.signal.aborted) return
    result.value = next
    page.value = next.page
  } catch (cause) {
    if (!current.signal.aborted) error.value = errorText(cause)
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}
onMounted(() => load())
onUnmounted(() => controller?.abort())
</script>

<template>
  <section class="hero">
    <div>
      <h1>报告列表</h1>
      <p>查看报告、跟踪生成任务和管理历史版本。</p>
    </div>
    <a class="button primary" href="#/new"><span aria-hidden="true">＋</span> 新建报告</a>
  </section>

  <section class="panel report-list" aria-labelledby="report-list-heading">
    <div class="panel-heading row between">
      <div><h2 id="report-list-heading">全部报告</h2><p v-if="result">{{ result.total }} 份报告</p></div>
      <button class="button subtle" :disabled="loading" @click="load()">刷新</button>
    </div>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <p v-if="loading && !result" class="empty" role="status">正在读取报告…</p>
    <div v-else-if="result && !result.items.length" class="empty">
      <h3>暂无报告</h3><p>新建一份报告开始研究。</p>
    </div>
    <div v-else-if="result" class="table-wrap">
      <table>
        <thead><tr><th>报告名称</th><th>报告类型</th><th>任务状态</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="report in result.items" :key="report.report_id">
            <td>
              <a class="strong" :href="report.current_version_id ? reportLink(report.report_id) : jobLink(report.latest_job_id)">{{ report.title }}</a>
            </td>
            <td>{{ reportName(report.report_type) }}</td>
            <td><StatusBadge :status="report.status" /></td>
            <td><a :href="jobLink(report.latest_job_id)">任务详情 <span aria-hidden="true">↗</span></a></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="result && (result.total > result.limit || page > 1)" class="pagination">
      <button class="button" :disabled="loading || page <= 1" @click="load(page - 1)">上一页</button>
      <span>第 {{ page }} 页</span>
      <button class="button" :disabled="loading || page * result.limit >= result.total" @click="load(page + 1)">下一页</button>
    </div>
  </section>
</template>
