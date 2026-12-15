import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { once } from 'node:events'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from '../src/node_modules/playwright/index.mjs'
import { createServer } from '../src/node_modules/vite/dist/node/index.js'
import { contractJson, mockServer } from './mock-server.mjs'
import { checkKnowledge } from './knowledge-flow.mjs'

let backend
let vite
let browser
let site
const hasText = (page, value) => page.getByText(value, { exact: true }).first().waitFor()
const open = (page, hash) => page.goto(site + '/#/' + hash)
const button = (page, name) => page.getByRole('button', { name, exact: true })
const allowExport = (page, name) => button(page, '导出 ' + name).isEnabled()

before(async () => {
  backend = mockServer({ failFirstExport: true, failFirstJob: true, failFirstDownload: true, ADMIN_CREDENTIAL: 'kb-e2e' })
  backend.listen(0, '127.0.0.1')
  await once(backend, 'listening')
  process.env.SEM_API_TARGET = 'http://127.0.0.1:' + backend.address().port
  vite = await createServer({
    root: fileURLToPath(new URL('../src', import.meta.url)),
    // Vite treats port 0 as its default 5173, which can be reserved on Windows.
    server: { port: Number(process.env.SEM_E2E_PORT || 18482), strictPort: true, host: '127.0.0.1', hmr: false },
  })
  await vite.listen()
  site = 'http://127.0.0.1:' + vite.httpServer.address().port
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  await vite?.close()
  backend?.close()
})

const forms = [
  ['产业分析', 'industry_analysis'], ['企业对标', 'enterprise_comparison'],
  ['产业景气', 'industry_prosperity'], ['招商研判', 'investment_attraction'], ['出海研判', 'overseas_assessment'],
]
const makeFormId = (pointer) => '#field-' + pointer.replaceAll('/', '-')
async function fillForm(page, type, kind) {
  const fixture = contractJson('fixtures/' + kind + '.json')
  await open(page, 'new')
  await page.getByRole('button', { name: new RegExp('^' + type) }).click()
  await page.locator('#field-industry').waitFor()
  for (const [field, value] of Object.entries(fixture)) {
    if (['template_id', 'report_type', 'granularity'].includes(field)) continue
    if (kind === 'overseas_assessment' && field === 'region') continue
    if (field === 'period') {
      for (const [key, year] of Object.entries(value)) await page.locator(makeFormId('period/' + key)).fill(year)
    } else {
      await page.locator(makeFormId(field)).fill(Array.isArray(value) ? value.join('\n') : value)
    }
  }
  return fixture
}
async function submitForm(page, expected) {
  const requestPromise = page.waitForRequest((request) => request.method() === 'POST' && new URL(request.url()).pathname === '/api/v1/reports')
  await page.getByRole('button', { name: '生成报告' }).click()
  const request = await requestPromise
  assert.match(request.headers()['idempotency-key'], /^[a-f0-9]{32}$/)
  const payload = request.postDataJSON()
  for (const [field, value] of Object.entries(expected)) assert.deepEqual(payload[field], value, field)
  await page.waitForURL('**/#/jobs/**')
}

test('five report schemas submit the shared examples and support job cancellation', { timeout: 60000 }, async () => {
  const page = await browser.newPage()
  try {
    for (const [type, kind] of forms) {
      const fixture = await fillForm(page, type, kind)
      if (kind === 'enterprise_comparison') {
        await page.locator('#field-companies').fill('单家企业')
        await page.getByRole('button', { name: '生成报告' }).click()
        await hasText(page, '至少填写 2 项，每行一项。')
        await page.locator('#field-companies').fill(fixture.companies.join('\n'))
      }
      if (kind === 'overseas_assessment') {
        assert.equal(await page.locator('#field-region').count(), 0)
        assert.equal(await page.locator('#field-as_of').getAttribute('aria-required'), 'true')
      }
      if (kind === 'industry_analysis' && process.env.SEM_SCREENSHOT_DIR) {
        await page.screenshot({ path: process.env.SEM_SCREENSHOT_DIR + '/create.png', fullPage: true })
      }
      await submitForm(page, fixture)
      if (kind === 'industry_analysis') {
        await page.getByRole('button', { name: /^ch_market/ }).click()
        await hasText(page, '章节内容暂不可用。状态为进行中。')
        await hasText(page, '模拟任务超时，可重试。')
        assert.equal(await page.locator('main a[href="#/admin/kb"]').count(), 0)
        const previous = page.url()
        await button(page, '重试任务').click()
        await page.waitForURL((url) => url.href !== previous && url.hash.startsWith('#/jobs/'))
        await page.getByRole('link', { name: '查看生成版本 →' }).waitFor()
        await page.getByRole('button', { name: /^ch_market/ }).click()
        await hasText(page, '模拟销量为 120 辆。')
      } else if (kind === 'overseas_assessment') {
        await button(page, '取消任务').click()
        await hasText(page, '已取消')
        assert.equal(await button(page, '重试任务').count(), 0)
      }
    }
  } finally {
    await page.close()
  }
})

test('evidence, concurrent edit conflict, stale dependency and immutable versions', { timeout: 45000 }, async () => {
  const page = await browser.newPage()
  const other = await browser.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  try {
    await Promise.all([open(page, 'reports/report1/versions/v1'), open(other, 'reports/report1/versions/v1')])
    const chart = page.getByRole('img', { name: '模拟销量' })
    await chart.waitFor()
    await page.waitForFunction(() => document.querySelector('figure img')?.naturalWidth > 0)
    await page.getByRole('button', { name: /^查看证据 1/ }).first().click()
    await hasText(page, '销量 · B2')
    await hasText(page, '模拟销量 120 辆')
    if (process.env.SEM_SCREENSHOT_DIR) await page.screenshot({ path: process.env.SEM_SCREENSHOT_DIR + '/reader.png', fullPage: true })

    await Promise.all([button(page, '编辑章节').click(), button(other, '编辑章节').click()])
    await page.locator('#editor-paragraph-0').fill('更正说明：模拟销量仍为 120 辆。')
    await other.locator('#editor-paragraph-0').fill('此草稿需要保留。')
    const saved = page.waitForRequest((request) => request.method() === 'PATCH')
    await button(page, '保存新版本').click()
    assert.deepEqual((await saved).postDataJSON().blocks[0].evidence_ids, ['ev1'])
    await page.waitForURL('**/versions/v2')
    await hasText(page, '更新过期章节并通过检查后，可导出此报告的新版本。')
    assert.equal(await allowExport(page, 'PDF'), false)

    await button(other, '保存新版本').click()
    await hasText(other, '报告已有更新')
    assert.equal(await other.locator('#editor-paragraph-0').inputValue(), '此草稿需要保留。')
    assert.equal(await other.getByRole('link', { name: '在新标签页查看最新版本 ↗' }).getAttribute('href'), '#/reports/report1/versions/v2')

    await open(page, 'reports/report1/versions/v1')
    await hasText(page, '版本 v1 · 历史版本')
    assert.equal(await allowExport(page, 'PDF'), true)
    assert.equal(await button(page, '编辑章节').count(), 0)

    await open(page, 'reports/report1/versions/v2')
    const rewritten = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith('/regenerate'))
    await button(page, '更新过期下游章').click()
    assert.deepEqual((await rewritten).postDataJSON(), { base_version_id: 'v2', scope: 'dependents' })
    await page.getByRole('link', { name: '查看生成版本 →' }).click()
    await page.waitForURL('**/versions/v3')
    await hasText(page, '版本 v3 · 当前版本')
    assert.equal(await allowExport(page, 'PDF'), true)
    assert.deepEqual(errors, [])
  } finally {
    await Promise.all([page.close(), other.close()])
  }
})

test('version export retries conversion and download errors and handles both formats', { timeout: 40000 }, async () => {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  try {
    await open(page, 'reports/report1/versions/v1')
    assert.equal(await button(page, '下载 PDF ↓').count(), 0)
    const recorded = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith('/versions/v1/exports'))
    await button(page, '导出 PDF').click()
    const firstKey = (await recorded).headers()['idempotency-key']
    await hasText(page, '模拟转换失败，请重试。')
    const retried = page.waitForRequest((request) => request.method() === 'POST' && request.url().endsWith('/versions/v1/exports'))
    await button(page, '重试导出 PDF').click()
    assert.notEqual((await retried).headers()['idempotency-key'], firstKey)

    await button(page, '下载 PDF ↓').click()
    await hasText(page, '模拟文件暂不可用，请重试。')
    const pdfDownload = page.waitForEvent('download')
    await button(page, '下载 PDF ↓').click()
    const file = await pdfDownload
    assert.equal(file.suggestedFilename(), '报告-v1.pdf')
    assert.match(await readFile(await file.path(), 'utf8'), /^SEM test fixture \(pdf\)/)
    await button(page, '导出 Word').click()
    await button(page, '下载 Word ↓').click()
    await hasText(page, '模拟文件暂不可用，请重试。')
    const word = page.waitForEvent('download')
    await button(page, '下载 Word ↓').click()
    assert.equal((await word).suggestedFilename(), '报告-v1.docx')
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true)
    if (process.env.SEM_SCREENSHOT_DIR) await page.screenshot({ path: process.env.SEM_SCREENSHOT_DIR + '/mobile.png', fullPage: true })
  } finally {
    await page.close()
  }
})

test('refresh after lost acceptance retries the same job and follows its polling URL', async () => {
  const page = await browser.newPage()
  const accepted = []
  const keys = []
  try {
    await page.route('**/api/v1/reports', async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      const response = await route.fetch()
      const data = await response.json()
      assert.equal(response.status(), 202)
      keys.push(route.request().headers()['idempotency-key'])
      accepted.push(data.job_id)
      if (keys.length === 1) return route.abort('failed')
      return route.fulfill({ response, json: { ...data, status_url: data.status_url + '?attempt=1' } })
    })
    await fillForm(page, '产业分析', 'industry_analysis')
    await page.getByRole('button', { name: '生成报告' }).click()
    await page.getByRole('alert').waitFor()
    await page.reload()
    const fixture = await fillForm(page, '产业分析', 'industry_analysis')
    const polled = page.waitForRequest((req) => req.url().endsWith('/jobs/' + accepted[0] + '?attempt=1'))
    await submitForm(page, fixture)
    await polled
    assert.equal(accepted[0], accepted[1])
    assert.equal(keys[0], keys[1])

    // A later deliberate creation with the same values is an independent operation.
    await fillForm(page, '产业分析', 'industry_analysis')
    await submitForm(page, fixture)
    assert.notEqual(accepted[1], accepted[2])
    assert.notEqual(keys[1], keys[2])
  } finally {
    await page.close()
  }
})

test('dirty chapter guards history traversal, navigation links and reload', async () => {
  const page = await browser.newPage()
  const reader = '#/reports/report1'
  try {
    await open(page, '')
    await open(page, 'reports/report1')
    await page.getByRole('link', { name: '任务详情 ↗' }).click()
    await page.waitForURL('**/#/jobs/**')
    await page.goBack()
    await button(page, '编辑章节').click()
    const input = page.locator('#editor-paragraph-0')
    await input.fill('保留未保存的修改')

    async function stay(action, type = 'confirm') {
      const prompt = page.waitForEvent('dialog').then(async (dialog) => {
        assert.equal(dialog.type(), type)
        await dialog.dismiss()
      })
      await Promise.all([prompt, action()])
      await page.waitForFunction((hash) => location.hash === hash, reader)
      assert.equal(await input.inputValue(), '保留未保存的修改')
    }
    await stay(() => page.evaluate(() => history.forward()))
    await stay(() => page.evaluate(() => history.back()))
    const home = page.getByRole('navigation', { name: '主导航' }).getByRole('link', { name: '我的报告' })
    await stay(() => home.click())
    await stay(() => page.evaluate(() => { setTimeout(() => location.reload(), 0) }), 'beforeunload')

    page.once('dialog', (dialog) => dialog.accept())
    await home.click()
    await page.getByRole('heading', { name: '报告列表', exact: true }).waitFor()
  } finally {
    await page.close()
  }
})

test('landing navigation, demo source and report creation on desktop and mobile', async () => {
  const page = await browser.newPage()
  try {
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 850 })
      await open(page, '')
      const nav = page.getByRole('navigation', { name: '主导航' })
      assert.deepEqual(await nav.getByRole('link').allTextContents(), ['演示', '我的报告', '新建报告', '知识库管理', '首页'])
      assert.equal(await nav.getByRole('link', { name: '首页' }).getAttribute('aria-current'), 'page')
      assert.equal(await page.getByRole('article').count(), 3)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true)
      await page.getByRole('link', { name: '建立报告' }).click()
      await page.waitForURL('**/#/new')
      await nav.getByRole('link', { name: '演示' }).click()
      await page.getByText('查看本段数据来源').click()
      await hasText(page, '120 辆')
      await nav.getByRole('link', { name: '我的报告' }).click()
      await page.getByRole('heading', { name: '全部报告' }).waitFor()
    }
  } finally {
    await page.close()
  }
})

test('quick fill completes every example, clears errors and restores both form drafts', async () => {
  const cases = JSON.parse(await readFile(new URL('../../data/samples/w5/cases.json', import.meta.url), 'utf8')).cases
  const page = await browser.newPage()
  try {
    await open(page, 'new')
    const region = page.locator('#field-region')
    const companies = page.locator('#field-companies')
    const industry = page.getByRole('button', { name: /^产业分析/ })
    const comparison = page.getByRole('button', { name: /^企业对标/ })
    const fillExample = button(page, '填入示例')
    const byd = button(page, '比亚迪（byd）')
    const saic = button(page, '上汽集团（saic）')
    await region.fill('自选地区')
    await fillExample.click()
    assert.equal(await region.inputValue(), '自选地区')
    await comparison.click()
    await companies.waitFor()
    assert.equal(await region.inputValue(), '')
    await page.getByRole('button', { name: '生成报告' }).click()
    await hasText(page, '至少填写 2 项，每行一项。')
    assert.equal(await companies.getAttribute('aria-invalid'), 'true')
    await byd.click()
    assert.equal(await companies.getAttribute('aria-invalid'), 'false')
    assert.equal(await page.locator('#field-companies-help').textContent(), '每行填写一家企业，至少两家。')
    assert.equal(await byd.isDisabled(), true)
    await saic.click()
    assert.equal(await saic.isDisabled(), true)
    assert.equal(await companies.inputValue(), 'byd\nsaic')
    await industry.click()
    await page.locator('.panel-heading').getByText('产业分析', { exact: true }).waitFor()
    await region.waitFor()
    assert.equal(await region.inputValue(), '自选地区')
    assert.equal(await companies.count(), 0)
    await comparison.click()
    await companies.waitFor()
    assert.equal(await companies.inputValue(), 'byd\nsaic')
    assert.equal(await region.inputValue(), '')
    await fillExample.click()
    assert.equal(await region.inputValue(), '中国')
    assert.equal(await fillExample.isDisabled(), true)
    for (const [label, kind] of forms) {
      await page.goto('about:blank')
      await open(page, 'new')
      await page.getByRole('button', { name: new RegExp('^' + label) }).click()
      await fillExample.click()
      await submitForm(page, cases.find((item) => item.request.report_type === kind).request)
    }
  } finally {
    await page.close()
  }
})

test('missing evidence links to knowledge management from jobs and chapter gaps', async () => {
  const page = await browser.newPage()
  try {
    const hint = page.locator('main a[href="#/admin/kb"]')
    const job = contractJson('fixtures/job_detail.json')
    job.status = 'FAILED'
    job.error = { code: 'MISSING_REQUIRED_EVIDENCE', message: '缺少必需资料', retryable: false }
    await page.route('**/api/v1/jobs/j1', route => route.fulfill({ json: job }))
    await open(page, 'jobs/j1')
    await hint.waitFor()
    const report = contractJson('fixtures/report_document.json')
    report.chapters[0].missing_evidence = [{ question: '销量', reason: '缺少数据', required: true }]
    await page.route('**/api/v1/reports/report1/versions/v1', route => route.fulfill({ json: report }))
    await open(page, 'reports/report1/versions/v1')
    await hasText(page, '证据缺口')
    await hint.click()
    await page.getByLabel('管理员凭据').waitFor()
  } finally {
    await page.close()
  }
})

test('knowledge administrator uploads, curates and reviews documents', async () => {
  const page = await browser.newPage()
  try {
    await checkKnowledge(page, site, 'kb-e2e')
  } finally {
    await page.close()
  }
})

test('static examples and quick choices fit the mobile create form', async () => {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  try {
    await open(page, 'new')
    await page.getByRole('button', { name: /^企业对标/ }).click()
    await page.locator('.example-fill').waitFor({ state: 'visible' })
    const choices = page.locator('.quick-choices').and(page.getByRole('group', { name: '示例候选项' }))
      .filter({ has: button(page, '比亚迪（byd）') })
    await choices.waitFor({ state: 'visible' })
    await choices.getByRole('button', { name: '上汽集团（saic）' }).waitFor({ state: 'visible' })
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true)
  } finally {
    await page.close()
  }
})
