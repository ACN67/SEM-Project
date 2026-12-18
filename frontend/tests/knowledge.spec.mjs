/* global test, vi, afterEach */
import assert from 'node:assert/strict'
import { api } from '../src/api/client.js'
import { routeFor } from '../src/stores/navigation.js'
import { labelsFrom, metadataFrom, tagFields } from '../src/types/knowledge.js'

afterEach(() => vi.restoreAllMocks())

test('only the exact knowledge management route opens the workspace', () => {
  assert.deepEqual(routeFor('#/admin/kb'), { page: 'admin-kb' })
  for (const hash of ['#/admin', '#/admin/kb/more', '#/admin/%']) {
    assert.deepEqual(routeFor(hash), { page: 'missing' })
  }
  assert.deepEqual(routeFor('#/reports/admin/versions/kb'), { page: 'reader', reportId: 'admin', versionId: 'kb' })
})

test('tag editors preserve order, remove duplicates and support clearing defaults', () => {
  const fields = { industries: ' 光伏，储能, 光伏, ', regions: '中国， 浙江' }
  const labels = { industries: ['光伏', '储能'], regions: ['中国', '浙江'] }
  assert.deepEqual(labelsFrom(fields), labels)
  assert.deepEqual(labelsFrom(tagFields(labelsFrom(fields, 'suggested_'), 'suggested_')), labels)
  assert.deepEqual(labelsFrom({}, 'default_'), { default_industries: [], default_regions: [] })
  assert.deepEqual(metadataFrom({ ...fields, title: '月报', publisher: '' }), { title: '月报' })
})

test('admin requests keep same-origin cookies, pagination, IDs, signals and JSON bodies', async () => {
  const signal = new AbortController().signal
  const kb = '/admin/knowledge'
  const data = { regions: ['浙江'] }
  const calls = [
    [() => api.adminSession(signal), 'GET', '/admin/session'],
    [() => api.adminLogin('test'), 'POST', '/admin/session', { credential: 'test' }],
    [() => api.adminLogout(), 'DELETE', '/admin/session'],
    [() => api.adminModelConfig(signal), 'GET', '/admin/model-config'],
    [() => api.saveAdminModelConfig(data), 'PUT', '/admin/model-config', data],
    [() => api.resetAdminModelConfig(), 'DELETE', '/admin/model-config'],
    [() => api.testAdminModelConfig(data), 'POST', '/admin/model-config/test', data],
    [() => api.adminDocuments(2, signal), 'GET', kb + '/documents?page=2&limit=20'],
    [() => api.updateDocumentLabels('a/b', data), 'PATCH', kb + '/documents/a%2Fb/labels', data],
    [() => api.prefillDocument({ url: 'https://example.org' }), 'POST', kb + '/prefill', { url: 'https://example.org' }],
    [() => api.captureUrl(data), 'POST', kb + '/capture-url', data],
    [() => api.adminSources(signal), 'GET', kb + '/sources'],
    [() => api.createSource(data), 'POST', kb + '/sources', data],
    [() => api.updateSource('a/b', data), 'PATCH', kb + '/sources/a%2Fb', data],
    [() => api.adminCandidates('', 1, signal), 'GET', kb + '/candidates?page=1&limit=20'],
    [() => api.adminCandidates('PENDING', 2, signal), 'GET', kb + '/candidates?page=2&limit=20&status=PENDING'],
    [() => api.submitCandidate(data), 'POST', kb + '/candidates', data],
    [() => api.runPatrol(data), 'POST', kb + '/patrol', data],
    [() => api.approveCandidate('a/b', data), 'POST', kb + '/candidates/a%2Fb/approve', data],
    [() => api.rejectCandidate('a/b'), 'POST', kb + '/candidates/a%2Fb/reject'],
  ]
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(null, { status: 204 }))
  for (const [invoke, method, path, body] of calls) {
    await invoke()
    const [url, init] = fetch.mock.lastCall
    assert.equal(url, '/api/v1' + path)
    assert.equal(init.method, method)
    assert.equal(init.credentials, 'same-origin')
    assert.equal(init.body, JSON.stringify(body))
    assert.equal(init.headers['Content-Type'], body ? 'application/json' : undefined)
    if (method === 'GET') assert.equal(init.signal, signal)
  }
})

test('upload and prefill leave the multipart boundary to the browser', async () => {
  const file = new File(['a,b'], '月报.csv')
  const metadata = { title: '月报', publisher: '机构', published_at: '2025-01-01' }
  const labels = { industries: ['光伏'], regions: [] }
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => Response.json({ title: '月报' }))
  await api.uploadDocument(file, metadata, labels)
  await api.uploadDocument(file, metadata)
  await api.prefillDocument({ file, url: 'https://example.org', text_hint: '提示' })
  const [upload, simple, prefill] = fetch.mock.calls.map(([url, init], index) => {
    assert.equal(url, index < 2 ? '/api/v1/documents' : '/api/v1/admin/knowledge/prefill')
    assert.equal(init.method, 'POST')
    assert.equal(init.credentials, 'same-origin')
    assert.equal(init.headers['Content-Type'], undefined)
    assert.ok(init.body instanceof FormData)
    assert.equal(init.body.get('file').name, file.name)
    return init.body
  })
  assert.deepEqual(JSON.parse(upload.get('metadata')), metadata)
  assert.deepEqual(JSON.parse(upload.get('labels')), labels)
  assert.equal(simple.has('labels'), false)
  assert.equal(prefill.get('url'), 'https://example.org')
  assert.equal(prefill.get('text_hint'), '提示')
})
