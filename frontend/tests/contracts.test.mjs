import { readdirSync, readFileSync } from 'node:fs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { api, ApiError, idempotentAction } from '../src/api/client.js'
import { initialValues, latestTemplates, prepareSpec, schemaFields, validationMessages } from '../src/types/forms.js'
import { citationEntries, evidenceLocator, orderedChapters, safeSourceUrl } from '../src/types/workflow.js'
import { createPoll } from '../src/stores/poll.js'

const json = (path) => JSON.parse(readFileSync(new URL('../../shared/contracts/' + path, import.meta.url)))
const fixtures = {
  Industry: 'industry_analysis', Comparison: 'enterprise_comparison', Prosperity: 'industry_prosperity',
  Investment: 'investment_attraction', Overseas: 'overseas_assessment',
}

function form(name) {
  const example = json('fixtures/' + fixtures[name] + '.json')
  const schema = json('schema/forms/' + name + '.json')
  return { example, schema, template: { report_type: example.report_type, template_id: example.template_id } }
}

for (const name of Object.keys(fixtures)) {
  test('shared form ' + name + ' builds the fixture request', () => {
    const { example, schema, template } = form(name)
    const fields = schemaFields(schema)
    const values = initialValues(fields)
    for (const field of fields) {
      const value = field.path.reduce((value, key) => value?.[key], example)
      if (value !== undefined) values[field.pointer] = Array.isArray(value) ? value.join('\n') : value
    }
    const { spec, errors } = prepareSpec(template, fields, values)
    assert.deepEqual(errors, {})
    for (const [key, value] of Object.entries(example)) assert.deepEqual(spec[key], value, key)
    assert.ok(Object.keys(spec).every((key) => key in schema.properties))
  })
}

test('all five static examples use editable fields and match W5 request values', async (t) => {
  const examples = JSON.parse(readFileSync(new URL('../src/types/report-examples.json', import.meta.url)))
  const { cases } = JSON.parse(readFileSync(new URL('../../data/samples/w5/cases.json', import.meta.url)))
  const requests = new Map(cases.map(({ request }) => [request.template_id, request]))
  const forms = Object.keys(fixtures).map(form)
  assert.equal(forms.length, 5)
  assert.deepEqual(Object.keys(examples).sort(), forms.map(({ template }) => template.template_id).sort())
  assert.deepEqual([...requests.keys()].sort(), Object.keys(examples).sort())
  for (const { schema, template } of forms) {
    await t.test(template.template_id, () => {
      const fields = schemaFields(schema)
        .filter(({ pointer }) => template.report_type !== 'overseas_assessment' || pointer !== '/region')
      const editablePointers = new Set(fields.filter((field) => field.const === undefined).map(({ pointer }) => pointer))
      const values = initialValues(fields)
      for (const [pointer, value] of Object.entries(examples[template.template_id].fields)) {
        assert.ok(editablePointers.has(pointer), pointer + ' is not an editable form field')
        values[pointer] = Array.isArray(value) ? value.join('\n') : value
      }
      const { spec, errors } = prepareSpec(template, fields, values)
      assert.deepEqual(errors, {})
      for (const key of schema.required) assert.ok(Object.hasOwn(spec, key), 'Missing required field: ' + key)
      assert.ok(Object.keys(spec).every((key) => Object.hasOwn(schema.properties, key)))
      for (const [key, value] of Object.entries(requests.get(template.template_id))) {
        assert.deepEqual(spec[key], value, key)
      }
    })
  }
})

test('validates comparison count and uniqueness, period ordering, and required policy dates', () => {
  const comparison = form('Comparison')
  const fields = schemaFields(comparison.schema)
  const values = { ...initialValues(fields), '/companies': '甲企业\n 甲企业 ', '/period/from': '2025', '/period/to': '2024' }
  const duplicate = prepareSpec(comparison.template, fields, values).errors
  assert.match(duplicate['/companies'], /重复/)
  assert.match(duplicate['/period/to'], /晚于/)
  assert.match(prepareSpec(comparison.template, fields, { ...values, '/companies': '一家' }).errors['/companies'], /至少填写 2/)
  const investment = form('Investment')
  investment.schema.required.push('as_of')
  investment.schema.properties.as_of = { type: 'string', format: 'date' }
  const investmentFields = schemaFields(investment.schema)
  assert.ok(prepareSpec(investment.template, investmentFields, initialValues(investmentFields)).errors['/as_of'])
  assert.deepEqual(validationMessages({ errors: [{ path: '/companies/1', message: '企业不能为空' }] }),
    ['对标企业 · 企业不能为空'])
})

test('latest deployed revision is selected for each template', () => {
  const revised = { enterprise_comparison: 'operations', industry_prosperity: 'change', overseas_assessment: 'market' }
  const deployed = Object.values(fixtures).flatMap(kind => {
    const folder = new URL('../../templates/content/' + kind + '_v1/', import.meta.url)
    return readdirSync(folder).filter(file => file.endsWith('.json'))
      .map(file => JSON.parse(readFileSync(new URL(file, folder))))
  })
  const latest = latestTemplates(deployed.reverse())
  assert.equal(latest.length, 5)
  for (const template of latest) {
    const chapter = revised[template.report_type]
    assert.equal(template.version, chapter ? 2 : 1)
    if (chapter) assert.equal(template.sections.find(s => s.chapter_id === chapter).desired_chart, 'bar')
  }
})

test('resolves scoped references and source locations from report fixture', () => {
  const document = json('fixtures/report_document.json')
  const chapter = document.chapters[0]
  assert.equal(orderedChapters(document)[0].chapter.chapter_id, chapter.chapter_id)
  assert.deepEqual(citationEntries(document, chapter.blocks[0]).map(({ id }) => id), ['ev1'])
  assert.equal(citationEntries(document, { metric_ids: ['m1'] })[0].evidence.excerpt, '模拟销量 120 辆')
  assert.equal(evidenceLocator(document.evidences[0].locator), '销量 · B2')
  assert.equal(evidenceLocator({ kind: 'pdf', page: 3 }), '第 3 页')
  assert.equal(evidenceLocator({ kind: 'docx', section_path: ['年报'], paragraph: 2 }), '年报 / 第 2 段')
  assert.equal(evidenceLocator({ kind: 'csv', row: 12, column: '销量' }), '第 12 行 · 销量 列')
  assert.equal(safeSourceUrl('javascript:alert(1)'), null)
  assert.equal(safeSourceUrl('https://example.com/source'), 'https://example.com/source')
})

test('retry keeps the accepted operation key after a network error and renews it after success', async () => {
  const submit = idempotentAction()
  const payload = { format: 'pdf' }
  const keys = []
  await assert.rejects(submit(payload, (key) => {
    keys.push(key)
    throw new TypeError('lost response')
  }))
  await submit(payload, (key) => { keys.push(key) })
  await submit(payload, (key) => { keys.push(key) })
  assert.match(keys[0], /^[a-f0-9]{32}$/)
  assert.equal(keys[0], keys[1])
  assert.notEqual(keys[1], keys[2])
})

test('conflict response preserves structured details and PATCH sends the base version', async (t) => {
  const fixture = json('fixtures/conflict.json')
  const mock = t.mock.method(globalThis, 'fetch', async () => new Response(JSON.stringify(fixture), { status: 409 }))
  await assert.rejects(api.edit('报告 A', 'chapter/b', { base_version_id: 'v1', blocks: [] }),
    (error) => error instanceof ApiError && error.code === 'REPORT_VERSION_CONFLICT' && error.details.current_version_id === 'v2')
  const [url, options] = mock.mock.calls[0].arguments
  assert.equal(url, '/api/v1/reports/%E6%8A%A5%E5%91%8A%20A/chapters/chapter%2Fb')
  assert.equal(options.method, 'PATCH')
  assert.deepEqual(JSON.parse(options.body), { base_version_id: 'v1', blocks: [] })
  assert.deepEqual(api.assetUrl('r', 'v1', 'a'), '/api/v1/reports/r/versions/v1/assets/a')
})

test('poll serializes requests, stops at a terminal state and ignores cancelled queries', async () => {
  const observed = []
  let signal
  let complete
  const poll = createPoll((nextSignal) => {
    signal = nextSignal
    return new Promise((resolve) => { complete = resolve })
  }, { value: (status) => observed.push(status), error: assert.fail, active: () => false })
  const request = poll.start()
  poll.stop()
  assert.equal(signal.aborted, true)
  complete('RUNNING')
  await request
  assert.deepEqual(observed, [])
  const terminal = poll.start()
  complete('COMPLETED')
  await terminal
  assert.deepEqual(observed, ['COMPLETED'])
})

test('snapshot index is shared across table cells and isolated between versions', () => {
  const evidence = (id) => ({ evidence_id: id })
  const first = [evidence('a'), evidence('b')]
  let evidenceReads = 0
  let metricReads = 0
  const document = {
    get evidences() { evidenceReads++; return first },
    get metrics() { metricReads++; return [{ metric_id: 'm', source_evidence_ids: ['a', 'b'] }] },
  }
  const cell = { evidence_ids: ['b', 'missing'], metric_ids: ['m'] }
  for (let i = 0; i < 1000; i++) {
    assert.deepEqual(citationEntries(document, cell).map((item) => item.number), [2, 0, 1])
  }
  assert.deepEqual([evidenceReads, metricReads], [1, 1])
  const next = { evidences: [...first].reverse(), metrics: [] }
  assert.equal(citationEntries(next, cell)[0].number, 1)
})

test('export polling and downloads preserve server query parameters only for the intended resource', async (t) => {
  const origin = 'https://sem.example'
  const old = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin } })
  t.after(() => old ? Object.defineProperty(globalThis, 'location', old) : delete globalThis.location)
  const mock = t.mock.method(globalThis, 'fetch', async (path) => path.includes('/download')
    ? new Response('%PDF-', { headers: { 'Content-Type': 'application/pdf' } })
    : Response.json({ status: 'RUNNING' }))
  await api.export('x', undefined, origin + '/api/v1/exports/x?run=1')
  const item = { export_id: 'x', status: 'READY', format: 'pdf', download_url: '/api/v1/exports/x/download?revision=7&ref=a%2Bb' }
  await api.download(item)
  assert.deepEqual(mock.mock.calls.map(({ arguments: [path] }) => path),
    ['/api/v1/exports/x?run=1', item.download_url])
  for (const url of ['https://other.example/api/v1/exports/x/download', '/api/v1/exports/y/download']) {
    await assert.rejects(api.download({ ...item, download_url: url }), ApiError)
  }
  assert.equal(mock.mock.callCount(), 2)
})
