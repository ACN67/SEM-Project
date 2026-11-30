export const reportTypes = {
  industry_analysis: { name: '产业分析', detail: '研究市场规模、产业结构与发展趋势', icon: 'chart' },
  enterprise_comparison: { name: '企业对标', detail: '在统一统计口径下比较多家企业', icon: 'compare' },
  industry_prosperity: { name: '产业景气', detail: '按季度跟踪指标并识别景气变化', icon: 'trend' },
  investment_attraction: { name: '招商研判', detail: '研判细分赛道与区域招商机会', icon: 'pin' },
  overseas_assessment: { name: '出海研判', detail: '评估产品进入目标市场的机会与风险', icon: 'globe' },
}

const labels = {
  QUEUED: '排队中', RUNNING: '进行中', COMPLETED: '已完成',
  COMPLETED_WITH_WARNINGS: '完成 · 有警告', FAILED: '失败', CANCELLED: '已取消',
  PLANNING: '规划大纲', GENERATING: '生成章节', VALIDATING: '质量检查',
  PENDING: '待开始', WAITING_DEPENDENCY: '等待前置章节', SUCCEEDED: '已通过',
  SKIPPED: '已跳过', READY: '可下载', PASS: '通过', FAIL: '未通过',
  NOT_CHECKED: '未检查', WARN: '警告', BLOCK: '阻断',
}

export const statusLabel = (status) => labels[status] || status || '—'
export const jobActive = (item) => ['QUEUED', 'RUNNING'].includes(item.status)
export const exportActive = jobActive
export const reportName = (type) => reportTypes[type]?.name || type || '产业报告'
export const formatTime = (value) => value
  ? new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
  : '—'

export function orderedChapters(document) {
  const byId = new Map(document.chapters.map((chapter) => [chapter.chapter_id, chapter]))
  return [...document.outline.chapters].sort((a, b) => a.order - b.order)
    .map((task) => ({ task, chapter: byId.get(task.chapter_id) }))
}

export function evidenceLocator(locator) {
  switch (locator.kind) {
    case 'pdf': return '第 ' + locator.page + ' 页'
    case 'docx': return [...locator.section_path, '第 ' + locator.paragraph + ' 段'].join(' / ')
    case 'xlsx': return locator.sheet + ' · ' + locator.cells
    case 'csv': return '第 ' + locator.row + ' 行 · ' + locator.column + ' 列'
    default: return '定位信息暂不可用'
  }
}

export function safeSourceUrl(value) {
  if (!value) return null
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null
  } catch {
    return null
  }
}

// Each ReportDocument is an immutable version snapshot. Drop its index when the snapshot is released.
const citationIndexes = new WeakMap()

export function citationEntries(document, { evidence_ids = [], metric_ids = [] }) {
  if (!evidence_ids.length && !metric_ids.length) return []
  let index = citationIndexes.get(document)
  if (!index) {
    index = {
      evidence: new Map(document.evidences.map((item, i) => [
        item.evidence_id, { id: item.evidence_id, evidence: item, number: i + 1 },
      ])),
      metrics: new Map(document.metrics.map((item) => [item.metric_id, item.source_evidence_ids])),
    }
    citationIndexes.set(document, index)
  }
  const ids = new Set(evidence_ids)
  for (const metricId of metric_ids) {
    for (const source of index.metrics.get(metricId) || []) ids.add(source)
  }
  return [...ids].map((id) => index.evidence.get(id) || { id, number: 0 })
}
