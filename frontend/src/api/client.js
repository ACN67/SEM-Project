import { tabSession } from '../stores/tab-session.js'

const prefix = '/api/v1'
const id = encodeURIComponent
const report = (reportId) => '/reports/' + id(reportId)
const version = (reportId, versionId) => report(reportId) + '/versions/' + id(versionId)
const chapter = (reportId, chapterId) => report(reportId) + '/chapters/' + id(chapterId)
const job = (jobId) => '/jobs/' + id(jobId)
const exportPath = (exportId) => '/exports/' + id(exportId)
const pageQuery = (page = 1, limit = 20) => '?page=' + page + '&limit=' + limit

export class ApiError extends Error {
  constructor(status, info = {}) {
    super(info.message || '请求失败（HTTP ' + status + '）')
    this.status = status
    this.code = info.code
    this.details = info.details || {}
    this.retryable = Boolean(info.retryable)
  }
}

async function request(path, { method = 'GET', body, key, signal } = {}) {
  const headers = { Accept: 'application/json' }
  const multipart = body instanceof FormData
  if (body !== undefined && !multipart) headers['Content-Type'] = 'application/json'
  if (key) headers['Idempotency-Key'] = key
  const response = await fetch(prefix + path, {
    method, headers, signal, credentials: 'same-origin',
    body: multipart ? body : JSON.stringify(body),
  })
  if (response.status === 204) return
  const data = await response.json().catch((error) => {
    if (error.name === 'AbortError') throw error
    return null
  })
  if (!response.ok) throw new ApiError(response.status, data?.error)
  if (!data) throw new Error('服务器没有返回有效的 JSON，请检查 API 服务。')
  return data
}

function statusPath(url, expected) {
  if (!url) return expected
  const origin = globalThis.location.origin
  let target
  try {
    target = new URL(url, origin + prefix + '/')
  } catch {
    throw new ApiError(422, { message: '服务端返回的资源地址无效。' })
  }
  if (target.origin !== origin || target.pathname !== prefix + expected || target.username || target.password) {
    throw new ApiError(422, { message: '服务端返回的资源地址与当前任务不匹配。' })
  }
  return expected + target.search
}

// The route contains an opaque job ID. Keep the accepted polling URL across navigation and reload.
async function acceptJob(path, options) {
  const result = await request(path, options)
  if (result.status_url && result.status_url !== prefix + job(result.job_id)) {
    tabSession.set('sem:job-url:' + result.job_id, result.status_url)
  }
  return result
}

const session = '/admin/session'
const kb = '/admin/knowledge'
const modelConfig = '/admin/model-config'
const post = (path, body) => request(path, { method: 'POST', body })

export const api = {
  adminSession: (signal) => request(session, { signal }),
  adminLogin: (credential) => post(session, { credential }),
  adminLogout: () => request(session, { method: 'DELETE' }),
  adminModelConfig: (signal) => request(modelConfig, { signal }),
  saveAdminModelConfig: (body) => request(modelConfig, { method: 'PUT', body }),
  resetAdminModelConfig: () => request(modelConfig, { method: 'DELETE' }),
  testAdminModelConfig: (body = {}) => post(modelConfig + '/test', body),
  adminDocuments: (page, signal) => request(kb + '/documents' + pageQuery(page), { signal }),
  uploadDocument(file, metadata, labels) {
    const form = new FormData()
    form.append('file', file)
    form.append('metadata', JSON.stringify(metadata))
    if (labels) form.append('labels', JSON.stringify(labels))
    return post('/documents', form)
  },
  updateDocumentLabels: (versionId, body) => request(kb + '/documents/' + id(versionId) + '/labels', { method: 'PATCH', body }),
  prefillDocument(payload) {
    if (!payload.file) return post(kb + '/prefill', payload)
    const form = new FormData()
    for (const [key, value] of Object.entries(payload)) {
      if (value != null) form.append(key, value)
    }
    return post(kb + '/prefill', form)
  },
  captureUrl: (body) => post(kb + '/capture-url', body),
  adminSources: (signal) => request(kb + '/sources', { signal }),
  createSource: (body) => post(kb + '/sources', body),
  updateSource: (sourceId, body) => request(kb + '/sources/' + id(sourceId), { method: 'PATCH', body }),
  adminCandidates: (status, page, signal) => request(kb + '/candidates' + pageQuery(page)
    + (status ? '&status=' + id(status) : ''), { signal }),
  submitCandidate: (body) => post(kb + '/candidates', body),
  runPatrol: (body) => post(kb + '/patrol', body),
  approveCandidate: (candidateId, body) => post(kb + '/candidates/' + id(candidateId) + '/approve', body),
  rejectCandidate: (candidateId) => post(kb + '/candidates/' + id(candidateId) + '/reject'),
  templates: (page, signal) => request('/templates' + pageQuery(page, 100), { signal }),
  template: (templateId, revision, signal) => request(
    '/templates/' + id(templateId) + '/versions/' + id(revision), { signal },
  ),
  reports: (page, signal) => request('/reports' + pageQuery(page), { signal }),
  report: (reportId, signal) => request(report(reportId), { signal }),
  create: (body, key) => acceptJob('/reports', { method: 'POST', body, key }),
  job: (jobId, signal, url = tabSession.get('sem:job-url:' + jobId)) => request(statusPath(url, job(jobId)), { signal }),
  preview: (jobId, chapterId, signal) => request(job(jobId) + '/chapters/' + id(chapterId), { signal }),
  cancel: (jobId) => request(job(jobId) + '/cancel', { method: 'POST' }),
  retry: (jobId, key) => acceptJob(job(jobId) + '/retry', { method: 'POST', key }),
  versions: (reportId, page, signal) => request(report(reportId) + '/versions' + pageQuery(page), { signal }),
  version: (reportId, versionId, signal) => request(version(reportId, versionId), { signal }),
  edit: (reportId, chapterId, body) => request(chapter(reportId, chapterId), { method: 'PATCH', body }),
  rewrite: (reportId, chapterId, body, key) => acceptJob(
    chapter(reportId, chapterId) + '/regenerate', { method: 'POST', body, key },
  ),
  beginExport: (reportId, versionId, format, key) => request(
    version(reportId, versionId) + '/exports', { method: 'POST', body: { format }, key },
  ),
  export: (exportId, signal, url) => request(statusPath(url, exportPath(exportId)), { signal }),
  assetUrl: (reportId, versionId, assetId) => prefix + version(reportId, versionId) + '/assets/' + id(assetId),
  async download(item, signal) {
    if (item.status !== 'READY' || !item.download_url) throw new Error('导出文件尚未就绪。')
    const path = statusPath(item.download_url, exportPath(item.export_id) + '/download')
    const response = await fetch(prefix + path, { credentials: 'same-origin', signal })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      throw new ApiError(response.status, data?.error)
    }
    const type = item.format === 'pdf' ? 'application/pdf'
      : 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    if (response.headers.get('Content-Type')?.split(';')[0].trim() !== type) {
      throw new Error('服务器返回的文件格式与所选格式不一致。')
    }
    return response.blob()
  },
}

export function errorText(error) {
  if (error instanceof TypeError) return '无法连接服务器，请检查网络后重试。'
  return error?.message || '请求失败，请重试。'
}

// Keep the key when the server might have accepted the request before the response was lost.
export function idempotentAction(sessionName) {
  const pending = sessionName ? tabSession : new Map()
  return async (input, submit) => {
    const payload = JSON.stringify(input, (_key, value) => {
      if (!value || typeof value !== 'object' || Array.isArray(value)) return value
      return Object.fromEntries(Object.keys(value).sort().map((field) => [field, value[field]]))
    })
    const name = 'sem:pending:' + (sessionName || '') + ':' + payload
    let key = pending.get(name)
    if (!key) {
      const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
      key = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
      pending.set(name, key)
    }
    let settled = false
    try {
      const result = await submit(key)
      settled = true
      return result
    } catch (error) {
      settled = error instanceof ApiError && error.status >= 400 && error.status < 500
        && ![408, 429].includes(error.status)
      throw error
    } finally {
      if (settled && pending.get(name) === key) pending.delete(name)
    }
  }
}
