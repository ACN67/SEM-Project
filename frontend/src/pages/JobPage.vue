<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, errorText, idempotentAction } from '../api/client.js'
import EvidenceGapHint from '../components/EvidenceGapHint.vue'
import { jobLink, reportLink } from '../stores/navigation.js'
import { createPoll } from '../stores/poll.js'
import { formatTime, jobActive, statusLabel } from '../types/workflow.js'
import StatusBadge from '../components/StatusBadge.vue'

const props = defineProps({ jobId: { type: String, required: true } })
const job = ref(null)
const summary = ref(null)
const error = ref('')
const actionError = ref('')
const action = ref('')
const selected = ref('')
const preview = ref(null)
const previewError = ref('')
const loadingPreview = ref(false)
const completed = computed(() => job.value?.chapters.filter((item) => item.status === 'SUCCEEDED').length ?? 0)
const active = computed(() => !!job.value && jobActive(job.value))
const retry = idempotentAction()
const lifetime = new AbortController()
let previewController

const poll = createPoll((signal) => api.job(props.jobId, signal), {
  value(next) {
    job.value = next
    error.value = ''
    if (!summary.value && !summaryLoading) loadSummary(next.report_id)
  },
  error: (cause) => { error.value = errorText(cause) },
  active: jobActive,
})
let summaryLoading = false
async function loadSummary(id) {
  summaryLoading = true
  try {
    summary.value = await api.report(id, lifetime.signal)
  } catch {
    // The job status is still useful if its report summary is unavailable.
  } finally {
    summaryLoading = false
  }
}
async function loadPreview(chapterId) {
  previewController?.abort()
  selected.value = chapterId
  preview.value = null
  previewError.value = ''
  const current = new AbortController()
  previewController = current
  loadingPreview.value = true
  try {
    const next = await api.preview(props.jobId, chapterId, current.signal)
    if (!current.signal.aborted) preview.value = next
  } catch (cause) {
    if (!current.signal.aborted) previewError.value = errorText(cause)
  } finally {
    if (!current.signal.aborted) loadingPreview.value = false
  }
}
watch(() => job.value?.chapters.find((item) => item.chapter_id === selected.value)?.status,
  (state, previous) => {
    if (selected.value && previous && state && state !== previous) loadPreview(selected.value)
  },
)
async function run(kind) {
  if (action.value) return
  action.value = kind
  actionError.value = ''
  try {
    if (kind === 'cancel') {
      const next = await api.cancel(props.jobId)
      if (lifetime.signal.aborted) return
      poll.stop()
      job.value = next
      error.value = ''
      if (jobActive(next)) poll.start()
    } else {
      const next = await retry(props.jobId, (key) => api.retry(props.jobId, key))
      if (!lifetime.signal.aborted) window.location.hash = jobLink(next.job_id)
    }
  } catch (cause) {
    actionError.value = errorText(cause)
  } finally {
    action.value = ''
  }
}

onMounted(poll.start)
onUnmounted(() => {
  lifetime.abort()
  poll.stop()
  previewController?.abort()
})
</script>

<template>
  <a class="back-link" href="#/reports">← 报告列表</a>
  <section class="hero">
    <div>
      <h1>任务详情</h1>
      <p v-if="job">{{ summary?.title || '生成任务' }} <span v-if="summary"> · </span><span class="identifier">{{ job.job_id }}</span></p>
    </div>
    <a v-if="job?.result_version_id" class="button primary" :href="reportLink(job.report_id, job.result_version_id)">查看生成版本 →</a>
    <a v-else-if="summary?.current_version_id" class="button" :href="reportLink(job.report_id)">查看现有报告 →</a>
  </section>

  <div v-if="error" class="notice danger" role="alert">
    <p>{{ error }}</p><button class="button" @click="poll.start()">重新查询</button>
  </div>
  <p v-if="!job && !error" class="panel empty" role="status">正在读取任务…</p>
  <div v-if="job" class="job-grid">
    <section class="panel">
      <div class="panel-heading row between">
        <div><h2>生成进度</h2><p>{{ completed }} / {{ job.chapters.length }} 章已通过</p></div>
        <StatusBadge :status="job.status" />
      </div>
      <div class="panel-body">
        <div v-if="job.chapters.length" class="progress-line" role="progressbar" aria-label="已通过章节"
          :aria-valuenow="completed" :aria-valuemax="job.chapters.length" aria-valuemin="0">
          <span :style="{ width: (100 * completed / job.chapters.length) + '%' }"></span>
        </div>
        <dl class="facts-grid" aria-live="polite">
          <div><dt>当前阶段</dt><dd>{{ statusLabel(job.stage) }}</dd></div>
          <div><dt>预计费用</dt><dd>¥{{ job.estimated_cost_cny }}</dd></div>
          <div><dt>最近更新</dt><dd>{{ formatTime(job.updated_at) }}</dd></div>
        </dl>
        <p v-if="job.error" class="notice danger" role="alert">{{ job.error.message }}</p>
        <EvidenceGapHint v-if="job.error?.code === 'MISSING_REQUIRED_EVIDENCE'
          || job.chapters.some(chapter => chapter.error?.code === 'MISSING_REQUIRED_EVIDENCE')" />
        <p v-if="actionError" class="notice danger" role="alert">{{ actionError }}</p>
        <div v-if="active || (job.status === 'FAILED' && job.error?.retryable)" class="actions">
          <button v-if="active" class="button" :disabled="!!action" @click="run('cancel')">
            {{ action === 'cancel' ? '正在取消…' : '取消任务' }}
          </button>
          <button v-if="job.status === 'FAILED' && job.error?.retryable" class="button primary" :disabled="!!action" @click="run('retry')">
            {{ action === 'retry' ? '正在重试…' : '重试任务' }}
          </button>
        </div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-heading"><h2>章节进度</h2><p>选择章节查看检查后的内容。</p></div>
      <p v-if="!job.chapters.length" class="panel-body muted">大纲尚未生成。</p>
      <ul v-else class="chapter-progress">
        <li v-for="chapter in job.chapters" :key="chapter.chapter_id">
          <button class="chapter-row" :aria-pressed="selected === chapter.chapter_id" @click="loadPreview(chapter.chapter_id)">
            <span class="identifier">{{ chapter.chapter_id }}</span><StatusBadge :status="chapter.status" />
          </button>
          <small v-if="chapter.error" class="problem">{{ chapter.error.message }}</small>
          <small v-if="chapter.retries">已重试 {{ chapter.retries }} 次</small>
        </li>
      </ul>
    </section>

    <section v-if="selected" class="panel wide">
      <div class="panel-heading"><h2>{{ preview?.content?.title || '章节预览' }}</h2></div>
      <div class="panel-body">
        <p v-if="loadingPreview" role="status">正在读取章节…</p>
        <p v-else-if="previewError" class="notice danger" role="alert">{{ previewError }}</p>
        <p v-else-if="!preview?.content">章节内容暂不可用。状态为{{ statusLabel(preview?.status) }}。</p>
        <template v-else>
          <EvidenceGapHint v-if="preview.content.missing_evidence?.length" />
          <template v-for="block in preview.content.blocks" :key="block.block_id">
            <p v-if="block.type === 'paragraph'" class="report-paragraph">{{ block.text }}</p>
            <div v-else-if="block.type === 'table'" class="table-wrap">
              <table>
                <thead><tr><th v-for="(column, index) in block.columns" :key="index">{{ column }}</th></tr></thead>
                <tbody><tr v-for="(row, index) in block.rows" :key="index"><td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell.text }}</td></tr></tbody>
              </table>
            </div>
            <p v-else-if="block.type === 'chart_ref'" class="muted">图表 · {{ preview.content.chart_requests.find((chart) => chart.chart_id === block.chart_id)?.title || block.chart_id }}（在报告版本中查看）</p>
          </template>
        </template>
      </div>
    </section>
  </div>
</template>
