<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { api, ApiError, errorText, idempotentAction } from '../api/client.js'
import EvidenceGapHint from '../components/EvidenceGapHint.vue'
import { confirmDiscard, jobLink, reportLink } from '../stores/navigation.js'
import { evidenceLocator, formatTime, orderedChapters, reportName, safeSourceUrl } from '../types/workflow.js'
import ChapterContent from '../components/ChapterContent.vue'
import ChapterEditor from '../components/ChapterEditor.vue'
import StatusBadge from '../components/StatusBadge.vue'
import VersionExports from '../components/VersionExports.vue'

const props = defineProps({
  reportId: { type: String, required: true },
  versionId: String,
})
const loading = ref(true)
const error = ref('')
const summary = ref(null)
const document = ref(null)
const versions = ref(null)
const versionError = ref('')
const versionsLoading = ref(false)
const chapterId = ref('')
const citation = ref(null)
const evidencePanel = ref(null)
const editing = ref(false)
const saving = ref(false)
const editError = ref(null)
const rewriting = ref('')
const rewriteError = ref(null)
const lifetime = new AbortController()
const rewriteAction = idempotentAction()
let citationTrigger
let editionController
let documentController
const chapters = computed(() => document.value ? orderedChapters(document.value) : [])
const selected = computed(() => chapters.value.find(({ task }) => task.chapter_id === chapterId.value))
const current = computed(() => summary.value?.current_version_id === document.value?.version_id)
const stale = computed(() => document.value?.stale_chapter_ids.includes(chapterId.value))
const editable = computed(() => current.value && !!selected.value?.chapter)
const issueList = computed(() => document.value?.quality.issues.filter(({ location }) =>
  !location.chapter_id || location.chapter_id === chapterId.value) ?? [])
const sourceUrl = computed(() => safeSourceUrl(citation.value?.evidence?.source_url))
const conflictUrl = computed(() => conflictLink(editError.value))
function conflictLink(cause) {
  return cause?.code === 'REPORT_VERSION_CONFLICT'
    ? reportLink(props.reportId, cause.details.current_version_id) : undefined
}

async function loadDocument() {
  documentController?.abort()
  const controller = new AbortController()
  documentController = controller
  loading.value = true
  error.value = ''
  try {
    const report = await api.report(props.reportId, controller.signal)
    if (controller.signal.aborted) return
    summary.value = report
    const id = props.versionId || report.current_version_id
    if (!id) return
    const next = await api.version(props.reportId, id, controller.signal)
    if (controller.signal.aborted) return
    document.value = next
    if (!chapters.value.some(({ task }) => task.chapter_id === chapterId.value)) {
      chapterId.value = chapters.value[0]?.task.chapter_id || ''
    }
  } catch (cause) {
    if (!controller.signal.aborted) error.value = errorText(cause)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}
async function loadVersions(page = 1) {
  editionController?.abort()
  const controller = new AbortController()
  editionController = controller
  versionError.value = ''
  versionsLoading.value = true
  try {
    const result = await api.versions(props.reportId, page, controller.signal)
    if (!controller.signal.aborted) versions.value = result
  } catch (cause) {
    if (!controller.signal.aborted) versionError.value = errorText(cause)
  } finally {
    if (!controller.signal.aborted) versionsLoading.value = false
  }
}
async function selectEvidence(item, trigger) {
  citation.value = item
  citationTrigger = trigger
  await nextTick()
  evidencePanel.value?.focus()
}
function closeEvidence() {
  citation.value = null
  citationTrigger?.focus()
  citationTrigger = undefined
}
function selectChapter(id) {
  chapterId.value = id
  citation.value = null
  citationTrigger = undefined
  rewriteError.value = null
}
function startEdit() {
  editError.value = null
  editing.value = true
}
function closeEdit() {
  if (!confirmDiscard()) return
  editing.value = false
  editError.value = null
}
function displayError(cause) {
  return cause instanceof ApiError ? cause : { message: errorText(cause) }
}
async function save(blocks) {
  if (!editing.value || saving.value || conflictUrl.value || !editable.value) return
  saving.value = true
  editError.value = null
  try {
    const result = await api.edit(props.reportId, chapterId.value, { base_version_id: document.value.version_id, blocks })
    if (lifetime.signal.aborted) return
    editing.value = false
    window.location.hash = reportLink(props.reportId, result.new_version_id)
  } catch (cause) {
    editError.value = displayError(cause)
  } finally {
    saving.value = false
  }
}
async function rewrite(scope) {
  if (rewriting.value || editing.value || !current.value || (!editable.value && scope === 'chapter')) return
  const body = { base_version_id: document.value.version_id, scope }
  const target = chapterId.value
  rewriteError.value = null
  rewriting.value = scope
  try {
    const result = await rewriteAction([target, body], (key) => api.rewrite(props.reportId, target, body, key))
    if (!lifetime.signal.aborted) window.location.hash = jobLink(result.job_id)
  } catch (cause) {
    rewriteError.value = displayError(cause)
  } finally {
    rewriting.value = ''
  }
}
function staleUpstreams(id) {
  const entry = chapters.value.find((item) => item.task.chapter_id === id)
  if (!entry || !document.value) return []
  const staleSet = new Set(document.value.stale_chapter_ids)
  const visited = new Set()
  const stack = [...entry.task.depends_on]
  const blocking = []
  while (stack.length) {
    const depId = stack.pop()
    if (visited.has(depId)) continue
    visited.add(depId)
    const dep = chapters.value.find((item) => item.task.chapter_id === depId)
    if (!dep) continue
    if (staleSet.has(depId)) blocking.push(dep.task.title)
    for (const parent of dep.task.depends_on) stack.push(parent)
  }
  return blocking
}
const blockingUpstreams = computed(() => staleUpstreams(chapterId.value))
function hasStaleDependents(id) {
  const affected = new Set([id])
  for (const source of affected) {
    for (const { task } of chapters.value) {
      if (task.depends_on.includes(source)) affected.add(task.chapter_id)
    }
  }
  return document.value.stale_chapter_ids.some((chapter) => chapter !== id && affected.has(chapter))
}

onMounted(() => {
  loadDocument()
  loadVersions()
})
onUnmounted(() => {
  lifetime.abort()
  editionController?.abort()
  documentController?.abort()
})
</script>

<template>
  <a class="back-link" href="#/reports">← 报告列表</a>
  <section class="hero">
    <div>
      <h1>{{ summary?.title || '报告详情' }}</h1>
      <p v-if="document">{{ reportName(document.spec.report_type) }} · {{ document.spec.region }} · {{ document.spec.period.from }}–{{ document.spec.period.to }}</p>
    </div>
    <a v-if="summary" class="button" :href="jobLink(summary.latest_job_id)">任务详情 ↗</a>
  </section>
  <p v-if="loading" class="panel empty" role="status">正在读取报告版本…</p>
  <div v-else-if="error" class="notice danger" role="alert">
    <p>{{ error }}</p><button class="button" @click="loadDocument()">重新加载</button>
  </div>
  <div v-else-if="!document" class="panel empty">
    <h2>报告尚无已保存版本</h2><p>可以在任务详情中查看生成进度。</p>
  </div>
  <div v-else class="reader-grid">
    <aside class="reader-nav">
      <section class="panel">
        <div class="panel-heading"><h2>报告目录</h2><p>版本 {{ document.version_id }} · {{ current ? '当前版本' : '历史版本' }}</p></div>
        <nav class="toc" aria-label="报告目录">
          <button v-for="{ task } in chapters" :key="task.chapter_id" type="button"
            :aria-current="chapterId === task.chapter_id ? 'location' : undefined"
            :disabled="editing || !!rewriting" @click="selectChapter(task.chapter_id)">
            <span>{{ task.title }}</span>
            <small v-if="document.stale_chapter_ids.includes(task.chapter_id)" class="stale-label">过期</small>
          </button>
        </nav>
      </section>

      <section class="panel">
        <div class="panel-heading"><h2>历史版本</h2></div>
        <div class="version-list">
          <p v-if="versionError" class="problem" role="alert">{{ versionError }} <button class="button" @click="loadVersions(versions?.page)">重新加载</button></p>
          <p v-else-if="!versions" class="muted">正在读取版本…</p>
          <p v-else-if="!versions.items.length" class="muted">此页暂无版本。</p>
          <p v-if="!current"><a :href="reportLink(reportId)">查看当前版本 →</a></p>
          <template v-for="entry in versions?.items || []" :key="entry.version_id">
            <a v-if="!editing && !rewriting" class="version-link"
              :aria-current="entry.version_id === document.version_id ? 'page' : undefined"
              :href="reportLink(reportId, entry.version_id)">
              <strong>{{ entry.version_id }}</strong><small>{{ formatTime(entry.created_at) }}</small>
            </a>
            <span v-else class="version-link"><strong>{{ entry.version_id }}</strong><small>{{ formatTime(entry.created_at) }}</small></span>
          </template>
          <div v-if="versions && (versions.total > versions.limit || versions.page > 1)" class="pagination">
            <button class="button" :disabled="versionsLoading || versions.page <= 1" aria-label="上一页版本" @click="loadVersions(versions.page - 1)">←</button>
            <span>{{ versions.page }}</span>
            <button class="button" :disabled="versionsLoading || versions.page * versions.limit >= versions.total" aria-label="下一页版本" @click="loadVersions(versions.page + 1)">→</button>
          </div>
        </div>
      </section>
    </aside>

    <article class="panel reader-content">
      <div class="panel-heading">
        <h2>{{ selected?.task.title || '报告正文' }}</h2>
        <div v-if="selected && current && !editing" class="actions chapter-actions">
          <button v-if="editable" class="button" :disabled="!!rewriting" @click="startEdit">编辑章节</button>
          <button v-if="editable" class="button" :disabled="!!rewriting || blockingUpstreams.length > 0"
            :title="blockingUpstreams.length ? '请先重写过期上游章节：' + blockingUpstreams.join('、') : undefined"
            @click="rewrite('chapter')">
            {{ rewriting === 'chapter' ? '正在提交…' : '重写本章' }}
          </button>
          <button v-if="hasStaleDependents(chapterId)" class="button" :disabled="!!rewriting" @click="rewrite('dependents')">
            {{ rewriting === 'dependents' ? '正在提交…' : '更新过期下游章' }}
          </button>
        </div>
      </div>
      <div class="panel-body">
        <p v-if="blockingUpstreams.length" class="notice warning">
          上游章节（{{ blockingUpstreams.join('、') }}）已过期，请先重写上游章节或从上游发起「更新过期下游章」，再更新本章。
        </p>
        <p v-else-if="stale" class="notice warning">本章依赖的内容已更新，请重写本章或从其前置章节发起下游更新。</p>
        <div v-if="rewriteError" class="notice danger" role="alert">
          <p>{{ rewriteError.message }}</p>
          <a v-if="conflictLink(rewriteError)" :href="conflictLink(rewriteError)">查看最新版本 →</a>
        </div>
        <ChapterEditor v-if="editing && selected?.chapter" :chapter="selected.chapter"
          :saving="saving" :error="editError || undefined" :conflict-url="conflictUrl"
          @save="save" @close="closeEdit" />
        <template v-else-if="selected?.chapter">
          <ChapterContent :key="chapterId" :chapter="selected.chapter" :document="document" @citation="selectEvidence" />
          <section v-if="selected.chapter.missing_evidence.length" class="gaps">
            <h3>证据缺口</h3>
            <ul><li v-for="(gap, index) in selected.chapter.missing_evidence" :key="index">
              <strong>{{ gap.question }}</strong> · {{ gap.reason }} <span v-if="gap.required" class="problem">（必需）</span>
            </li></ul>
            <EvidenceGapHint />
          </section>
        </template>
        <p v-else class="muted">此版本没有保存该章节的内容。</p>
      </div>
    </article>

    <aside class="reader-tools">
      <section v-if="citation" ref="evidencePanel" class="panel evidence-panel" tabindex="-1"
        aria-labelledby="evidence-title" @keydown.esc="closeEvidence">
        <div class="panel-heading row between">
          <h2 id="evidence-title">证据预览 {{ citation.number || '' }}</h2>
          <button class="button subtle" @click="closeEvidence">关闭</button>
        </div>
        <div class="panel-body">
          <template v-if="citation.evidence">
            <h3>{{ citation.evidence.title }}</h3>
            <dl class="evidence-meta">
              <div><dt>发布方</dt><dd>{{ citation.evidence.publisher }}</dd></div>
              <div><dt>日期</dt><dd>{{ citation.evidence.published_at }}</dd></div>
              <div><dt>定位</dt><dd>{{ evidenceLocator(citation.evidence.locator) }}</dd></div>
            </dl>
            <blockquote>{{ citation.evidence.excerpt }}</blockquote>
            <a v-if="sourceUrl" :href="sourceUrl" target="_blank" rel="noopener noreferrer">打开原文 ↗</a>
          </template>
          <p v-else class="notice warning">此版本缺少证据 {{ citation.id }}。</p>
        </div>
      </section>

      <VersionExports :document="document" />

      <section class="panel quality-panel">
        <div class="panel-heading"><h2>质量检查</h2><p>报告级与所选章节的检查项</p></div>
        <div class="panel-body">
          <ul v-if="issueList.length" class="quality-list">
            <li v-for="issue in issueList" :key="issue.issue_id">
              <StatusBadge :status="issue.severity" /><p>{{ issue.description }}</p>
            </li>
          </ul>
          <p v-else class="muted">此处暂无质量警告。</p>
          <EvidenceGapHint v-if="!selected?.chapter?.missing_evidence.length
            && issueList.some(issue => issue.code === 'MISSING_REQUIRED_EVIDENCE')" />
          <details v-if="document.quality.rules.length" class="check-rules">
            <summary>查看检查结果</summary>
            <ul class="quality-list"><li v-for="rule in document.quality.rules" :key="rule.rule_id">
              <StatusBadge :status="rule.result" /><p>{{ rule.reason || rule.rule_id }} <span v-if="rule.required">（必需）</span></p>
            </li></ul>
          </details>
        </div>
      </section>
    </aside>
  </div>
</template>
