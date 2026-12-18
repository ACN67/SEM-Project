import { createServer } from 'node:http'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'

export const contractJson = (path) => JSON.parse(readFileSync(new URL('../../shared/contracts/' + path, import.meta.url)))
const example = contractJson('fixtures/report_document.json')
const exampleJob = contractJson('fixtures/job_detail.json')
const conflict = contractJson('fixtures/conflict.json')
const chartImage = readFileSync(new URL('./fixtures/chart.png', import.meta.url))
const forms = [
  ['industry_analysis', 'Industry', '产业分析报告'],
  ['enterprise_comparison', 'Comparison', '企业对标报告'],
  ['industry_prosperity', 'Prosperity', '产业景气报告'],
  ['investment_attraction', 'Investment', '招商研判报告'],
  ['overseas_assessment', 'Overseas', '出海研判报告'],
]

function snapshot(spec, reportId) {
  const market = example.outline.chapters[0]
  return {
    ...structuredClone(example), spec, report_id: reportId,
    outline: { chapters: [market, { ...market, chapter_id: 'ch_summary', order: 1,
      title: '研究结论', section_key: 'summary', depends_on: ['ch_market'], desired_chart: null }] },
    chapters: [...structuredClone(example.chapters), {
      chapter_id: 'ch_summary', title: '研究结论', summary: '模拟结论', fact_candidates: [],
      chart_requests: [], missing_evidence: [],
      blocks: [{ block_id: 'b_summary', type: 'paragraph', text: '基于模拟样本的研究结论。', evidence_ids: ['ev1'], metric_ids: ['m1'] }],
    }],
  }
}

const info = (code, message, retryable = false) => ({ code, message, retryable, details: {} })
const summaryVersion = ({ version_id, parent_version_id, created_at, stale_chapter_ids, exportable }) =>
  ({ version_id, parent_version_id, created_at, stale_chapter_ids, exportable })
const acceptedJob = (job, previous_job_id = null) => ({
  job_id: job.job_id, report_id: job.report_id, previous_job_id, status_url: '/api/v1/jobs/' + job.job_id,
})

const templates = forms.map(([type, file, title]) => ({
  template_id: type + '_v1', report_type: type, version: 1, title, sections: example.outline.chapters,
  layout_version: '1', input_schema: contractJson('schema/forms/' + file + '.json'),
}))

export function mockServer({ failFirstExport = false, failFirstJob = false, failFirstDownload = false, ADMIN_CREDENTIAL } = {}) {
  const sources = [{ source_id: 'miit', name: '工信部', domain: 'miit.gov.cn', source_type: 'government', enabled: true }]
  const documents = [{ document_version_id: 'seed', title: '产业资料', ingest_status: 'READY', labels: {} }]
  const candidates = []
  let session = false
  const seeded = snapshot(example.spec, 'report1')
  const reports = new Map([['report1', {
    summary: { report_id: 'report1', title: '新能源汽车产业分析（联调样例）', report_type: example.spec.report_type,
      current_version_id: 'v1', latest_job_id: 'j1', status: 'COMPLETED' },
    versions: new Map([['v1', seeded]]),
  }]])
  const jobs = new Map([['j1', { detail: structuredClone(exampleJob), reads: 3, next: seeded }]])
  const exports = new Map()
  const idempotency = new Map()

  function queue(report, next, fail = false) {
    const jobId = 'j' + (jobs.size + 1)
    const detail = { ...structuredClone(exampleJob), job_id: jobId, report_id: next.report_id, run_id: 'run-' + jobId,
      status: 'QUEUED', stage: null, chapters: [], result_version_id: null, updated_at: new Date().toISOString() }
    jobs.set(jobId, { detail, reads: 0, next, fail })
    Object.assign(report.summary, { latest_job_id: jobId, status: detail.status })
    return detail
  }

  function advance(job) {
    const { detail, next } = job
    if (!['QUEUED', 'RUNNING'].includes(detail.status)) return
    job.reads += 1
    if (job.reads === 1) return
    const report = reports.get(detail.report_id)
    detail.status = job.reads === 2 ? 'RUNNING' : job.fail ? 'FAILED' : 'COMPLETED'
    detail.stage = job.reads === 2 ? 'GENERATING' : null
    if (detail.status === 'FAILED') detail.error = info('MODEL_TIMEOUT', '模拟任务超时，可重试。', true)
    detail.chapters = next.outline.chapters.map((chapter, index) => ({
      chapter_id: chapter.chapter_id,
      status: detail.status === 'COMPLETED' ? 'SUCCEEDED' : detail.status === 'FAILED' ? 'FAILED'
        : index === 0 ? 'RUNNING' : 'WAITING_DEPENDENCY',
      attempt_id: 'attempt-' + detail.job_id, error: detail.error, retries: 0,
    }))
    if (detail.status === 'COMPLETED') {
      report.versions.set(next.version_id, next)
      report.summary.current_version_id = next.version_id
      detail.result_version_id = next.version_id
    }
    report.summary.status = detail.status
  }

  return createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost')
    const [group, a, sub, b, action, c] = url.pathname.split('/').slice(3).map(decodeURIComponent)
    const method = req.method
    const send = (status, data) => {
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify(data))
    }
    const fail = (status, code, message) => send(status, { error: info(code, message) })
    const missing = () => fail(404, 'RESOURCE_NOT_FOUND', '模拟资源不存在。')
    const page = (items) => {
      const number = Number(url.searchParams.get('page') || 1)
      const limit = Number(url.searchParams.get('limit') || 20)
      send(200, { page: number, limit, total: items.length, items: items.slice((number - 1) * limit, number * limit) })
    }
    const payload = []
    for await (const chunk of req) payload.push(chunk)
    let body
    try {
      if (req.headers['content-type']?.startsWith('multipart/form-data')) {
        body = await new Response(Buffer.concat(payload), { headers: req.headers }).formData()
      } else if (payload.length) body = JSON.parse(Buffer.concat(payload))
    } catch {
      return fail(422, 'VALIDATION_ERROR', '请求必须是有效的 JSON。')
    }
    if (group === 'admin' || group === 'documents') {
      const authenticated = session && req.headers.cookie === 'sem_admin=test'
      if (req.headers.origin && new URL(req.headers.origin).host !== req.headers.host) return fail(401, 'AUTH_REQUIRED', '来源无效')
      if (a === 'session') {
        if (method === 'GET') return send(200, { authenticated })
        if (method === 'POST' && ADMIN_CREDENTIAL && body.credential === ADMIN_CREDENTIAL) {
          session = true
          res.setHeader('Set-Cookie', 'sem_admin=test; Path=/; HttpOnly; SameSite=Strict')
          return send(204)
        }
        if (method === 'DELETE' && authenticated) {
          session = false
          return send(204)
        }
      }
      if (!authenticated) return fail(401, 'AUTH_REQUIRED', '需要管理会话')
      if (a === 'model-config') {
        if (sub === 'test' && method === 'POST') {
          return send(200, { ok: true, model_name: body?.model_name || 'deepseek-flash', latency_ms: 42, message: '连接成功（42 ms），模型返回：OK' })
        }
        if (method === 'PUT') {
          return send(200, { source: 'runtime', configured: true, base_url: body.base_url, model_name: body.model_name, reasoning_effort: body.reasoning_effort ?? null, timeout_seconds: body.timeout_seconds ?? 120, api_key_configured: true, api_key_masked: 'sk-t****9999' })
        }
        if (method === 'DELETE') {
          return send(200, { source: 'demo', configured: false, base_url: '', model_name: '', reasoning_effort: null, timeout_seconds: 60, api_key_configured: false, api_key_masked: '' })
        }
        return send(200, { source: 'demo', configured: false, base_url: '', model_name: '', reasoning_effort: null, timeout_seconds: 60, api_key_configured: false, api_key_masked: '' })
      }
      if (sub === 'sources') {
        if (method === 'PATCH') Object.assign(sources.find(row => row.source_id === b), body)
        return send(200, { total: sources.length, items: sources })
      }
      if (sub === 'prefill' && body.get('file')) return send(200, {
        title: '光伏月报', publisher: '工信部', published_at: '2025-03-01', industries: ['光伏'], regions: ['中国'],
      })
      if (group === 'documents') {
        documents.unshift({ ...JSON.parse(body.get('metadata')), original_filename: body.get('file').name,
          labels: JSON.parse(body.get('labels')), document_version_id: 'uploaded', ingest_status: 'QUEUED' })
        return send(202, documents[0])
      }
      if (sub === 'documents') {
        if (method === 'PATCH') {
          documents.find(row => row.document_version_id === b).labels = body
          return send(200, body)
        }
        page(documents)
        documents[0].ingest_status = 'READY'
        return
      }
      if (sub === 'candidates') {
        const status = url.searchParams.get('status')
        if (method === 'GET') return page(candidates.filter(row => !status || row.status === status))
        if (!b) {
          candidates.unshift({ ...body, candidate_id: 'review', source_domain: new URL(body.source_url).hostname,
            trust_tier: 'government', status: 'PENDING' })
          return send(201, candidates[0])
        }
        if (action === 'approve' && body.snapshot_from_summary && candidates[0].summary) {
          candidates[0].status = 'INGESTED'
          return send(200, candidates[0])
        }
      }
      return missing()
    }
    function idempotent(run) {
      const header = req.headers['idempotency-key']
      if (!header) return fail(422, 'VALIDATION_ERROR', '缺少 Idempotency-Key。')
      const key = JSON.stringify([url.pathname, header])
      const fingerprint = JSON.stringify(body)
      const previous = idempotency.get(key)
      if (previous) {
        if (previous.fingerprint !== fingerprint) return fail(409, 'IDEMPOTENCY_CONFLICT', '重复请求的内容已改变。')
        return send(202, previous.result)
      }
      const result = run()
      idempotency.set(key, { fingerprint, result })
      return send(202, result)
    }
    if (group === 'templates' && method === 'GET') {
      if (!a) return page(templates)
      const template = templates.find((item) => item.template_id === a && item.version === Number(b))
      return template ? send(200, template) : missing()
    }
    if (group === 'jobs') {
      const job = jobs.get(a)
      if (!job) return missing()
      if (!sub && method === 'GET') {
        advance(job)
        return send(200, job.detail)
      }
      if (sub === 'chapters' && method === 'GET') {
        const chapter = job.detail.chapters.find((item) => item.chapter_id === b)
        if (!chapter) return missing()
        const content = chapter.status === 'SUCCEEDED' ? job.next.chapters.find((item) => item.chapter_id === b) : null
        return send(200, { status: chapter.status, content })
      }
      if (sub === 'cancel' && method === 'POST') {
        if (['QUEUED', 'RUNNING'].includes(job.detail.status)) {
          Object.assign(job.detail, { status: 'CANCELLED', stage: null })
          reports.get(job.detail.report_id).summary.status = 'CANCELLED'
        }
        return send(200, job.detail)
      }
      if (sub === 'retry' && method === 'POST' && job.detail.error?.retryable) {
        return idempotent(() => acceptedJob(queue(reports.get(job.detail.report_id), job.next), a))
      }
    }
    if (group === 'reports') {
      if (!a && method === 'GET') return page([...reports.values()].reverse().map((item) => item.summary))
      if (!a && method === 'POST') {
        return idempotent(() => {
          const reportId = 'report' + (reports.size + 1)
          const title = templates.find((item) => item.report_type === body.report_type)?.title || '产业报告'
          const report = { summary: { report_id: reportId, title: body.industry + ' · ' + title + '（模拟）',
            report_type: body.report_type, current_version_id: null }, versions: new Map() }
          reports.set(reportId, report)
          const fail = failFirstJob && reports.size === 2
          return acceptedJob(queue(report, snapshot(body, reportId), fail))
        })
      }
      const report = reports.get(a)
      if (!report) return missing()
      if (!sub && method === 'GET') return send(200, report.summary)
      if (sub === 'versions') {
        if (!b && method === 'GET') return page([...report.versions.values()].reverse().map(summaryVersion))
        const item = report.versions.get(b)
        if (!item) return missing()
        if (!action && method === 'GET') return send(200, item)
        if (action === 'assets' && method === 'GET' && item.charts.some((chart) => chart.asset_id === c)) {
          res.writeHead(200, { 'Content-Type': 'image/png' })
          return res.end(chartImage)
        }
        if (action === 'exports' && method === 'POST') {
          if (!item.exportable) return fail(409, 'VERSION_NOT_EXPORTABLE', '此版本暂不可导出。')
          return idempotent(() => {
            const exportId = 'export' + (exports.size + 1)
            const content = Buffer.from('SEM test fixture (' + body.format + '), not an actual report file.\n')
            exports.set(exportId, { status: 'QUEUED', reads: 0, version: b, format: body.format, content,
              fail: failFirstExport && exports.size === 0, failDownload: failFirstDownload })
            return { export_id: exportId, status_url: '/api/v1/exports/' + exportId }
          })
        }
      }
      if (sub === 'chapters' && (method === 'PATCH' || action === 'regenerate' && method === 'POST')) {
        if (body.base_version_id !== report.summary.current_version_id) {
          const data = structuredClone(conflict)
          data.error.details.current_version_id = report.summary.current_version_id
          return send(409, data)
        }
        const next = structuredClone(report.versions.get(body.base_version_id))
        const chapter = next.chapters.find((item) => item.chapter_id === b)
        if (!chapter) return missing()
        Object.assign(next, { parent_version_id: body.base_version_id, version_id: 'v' + (report.versions.size + 1),
          created_at: new Date().toISOString() })
        if (method === 'PATCH') {
          chapter.blocks = body.blocks
          next.stale_chapter_ids = b === 'ch_market' ? ['ch_summary'] : []
          next.exportable = !next.stale_chapter_ids.length
          report.versions.set(next.version_id, next)
          report.summary.current_version_id = next.version_id
          return send(200, { new_version_id: next.version_id, stale_chapter_ids: next.stale_chapter_ids, exportable: next.exportable })
        }
        return idempotent(() => {
          next.stale_chapter_ids = next.stale_chapter_ids.filter((item) =>
            body.scope === 'chapter' ? item !== b : item !== 'ch_summary')
          next.exportable = !next.stale_chapter_ids.length
          return acceptedJob(queue(report, next))
        })
      }
    }
    if (group === 'exports' && method === 'GET') {
      const item = exports.get(a)
      if (!item) return missing()
      if (sub === 'download') {
        if (item.status !== 'READY') return fail(409, 'EXPORT_NOT_READY', '文件尚未就绪。')
        if (item.failDownload) {
          item.failDownload = false
          return fail(503, 'STORAGE_UNAVAILABLE', '模拟文件暂不可用，请重试。')
        }
        const type = item.format === 'pdf' ? 'application/pdf' : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        res.writeHead(200, { 'Content-Type': type })
        return res.end(item.content)
      }
      item.reads += 1
      item.status = item.reads < 2 ? 'RUNNING' : item.fail ? 'FAILED' : 'READY'
      const ready = item.status === 'READY'
      return send(200, { export_id: a, status: item.status, format: item.format, version_id: item.version,
        checksum: ready ? createHash('sha256').update(item.content).digest('hex') : null,
        download_url: ready ? '/api/v1/exports/' + a + '/download' : null,
        error: item.status === 'FAILED' ? info('CONVERSION_FAILED', '模拟转换失败，请重试。', true) : null })
    }
    return missing()
  })
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const port = Number(process.env.SEM_MOCK_PORT || 8000)
  mockServer().listen(port, '127.0.0.1', () => console.log('模拟 API 已启动 http://127.0.0.1:' + port + '/api/v1'))
}
