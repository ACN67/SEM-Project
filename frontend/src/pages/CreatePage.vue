<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, ApiError, errorText, idempotentAction } from '../api/client.js'
import { jobLink } from '../stores/navigation.js'
import { initialValues, latestTemplates, optionLabels, prepareSpec, schemaFields, validationMessages } from '../types/forms.js'
import examples from '../types/report-examples.json'
import { reportTypes } from '../types/workflow.js'

const templates = ref([])
const type = ref('industry_analysis')
const templateId = ref('')
const detail = ref(null)
const values = ref({})
const errors = ref({})
const messages = ref([])
const listError = ref('')
const detailError = ref('')
const loadingList = ref(true)
const loadingDetail = ref(false)
const submitting = ref(false)
const submitted = ref(null)
const submitError = ref('')
const form = ref(null)
const candidates = computed(() => templates.value.filter((item) => item.report_type === type.value))
const fields = computed(() => detail.value ? schemaFields(detail.value.input_schema)
  .filter((field) => type.value !== 'overseas_assessment' || field.pointer !== '/region') : [])
const basics = computed(() => fields.value.filter((field) => !advanced(field)))
const settings = computed(() => fields.value.filter(advanced))
const example = computed(() => examples[detail.value?.template_id])
const drafts = new Map()
const draftKey = (template) => JSON.stringify([template.template_id, template.version])
const year = new Date().getFullYear()
const years = Array.from({ length: 21 }, (_, index) => String(year - index))
const suggestionLabels = { byd: '比亚迪（byd）', saic: '上汽集团（saic）', sales: '销量' }
const industryCompanies = {
  新能源汽车: ['byd', 'saic'],
  光伏与储能: ['隆基绿能', '阳光电源'],
  半导体: ['中芯国际', '北方华创'],
  人工智能: ['科大讯飞', '海康威视'],
  低空经济: ['万丰奥威', '纵横股份'],
}

function suggestions(field) {
  if (field.pointer.startsWith('/period/')) return years
  if (field.pointer === '/industry') return Object.keys(industryCompanies)
  if (field.pointer === '/companies') {
    const selected = String(values.value['/industry'] || '').trim()
    if (selected && industryCompanies[selected]) return industryCompanies[selected]
    if (selected && selected !== example.value?.fields['/industry']) return []
  }
  const value = example.value?.fields[field.pointer]
  return value == null ? [] : [].concat(value)
}
function lines(pointer) {
  return String(values.value[pointer] || '').split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
}
function addChoice(pointer, value) {
  const items = lines(pointer)
  if (items.includes(value)) return
  values.value[pointer] = [...items, value].join('\n')
  delete errors.value[pointer]
}
const blankExampleFields = computed(() => fields.value.filter(({ pointer, enum: options, const: fixed }) =>
  fixed === undefined && example.value?.fields[pointer] != null && !String(values.value[pointer] ?? '').trim()
  && (!options || options.includes(example.value.fields[pointer]))))
function fillExample() {
  for (const { pointer } of blankExampleFields.value) {
    const value = example.value.fields[pointer]
    values.value[pointer] = Array.isArray(value) ? value.join('\n') : value
    delete errors.value[pointer]
  }
}
const create = idempotentAction('create-report')
let listController
let detailController
let mounted = true
function advanced(field) {
  return ['/knowledge_base_id', '/style', '/length'].includes(field.pointer)
}
function labelFor(field) {
  return field.label + (field.required ? '（必填）' : '')
}
function controlId(pointer) {
  return 'field-' + pointer.slice(1).replaceAll('/', '-')
}
function hint(field) {
  if (field.pointer === '/companies') return '每行填写一家企业，至少两家。'
  if (field.pointer === '/focus') return '每行填写一个关注重点。'
  if (field.pointer === '/target_market') return '目标市场也将作为报告的研究地区。'
  return ''
}
function hasTemplate(kind) {
  return templates.value.some((item) => item.report_type === kind)
}
async function loadTemplates() {
  listController?.abort()
  const controller = new AbortController()
  listController = controller
  loadingList.value = true
  listError.value = ''
  try {
    const all = []
    for (let page = 1; ; page += 1) {
      const result = await api.templates(page, controller.signal)
      all.push(...result.items)
      if (all.length >= result.total || !result.items.length) break
    }
    if (controller.signal.aborted) return
    templates.value = latestTemplates(all)
    if (!hasTemplate(type.value) && templates.value.length) type.value = templates.value[0].report_type
    templateId.value = candidates.value[0]?.template_id || ''
  } catch (cause) {
    if (!controller.signal.aborted) listError.value = errorText(cause)
  } finally {
    if (!controller.signal.aborted) loadingList.value = false
  }
}
function selectType(kind) {
  type.value = kind
  templateId.value = candidates.value[0]?.template_id || ''
}
async function loadDetail() {
  detailController?.abort()
  const item = candidates.value.find((candidate) => candidate.template_id === templateId.value)
  if (detail.value) drafts.set(draftKey(detail.value), { ...values.value })
  detail.value = null
  errors.value = {}
  submitError.value = ''
  messages.value = []
  detailError.value = ''
  loadingDetail.value = Boolean(item)
  if (!item) return

  const controller = new AbortController()
  detailController = controller
  try {
    const next = await api.template(item.template_id, item.version, controller.signal)
    if (controller.signal.aborted) return
    detail.value = next
    const saved = drafts.get(draftKey(next))
    values.value = saved ? { ...saved } : initialValues(fields.value)
  } catch (cause) {
    if (!controller.signal.aborted) detailError.value = errorText(cause)
  } finally {
    if (!controller.signal.aborted) loadingDetail.value = false
  }
}
async function submit() {
  if (submitting.value || submitted.value || !detail.value) return
  submitError.value = ''
  messages.value = []
  const { spec, errors: invalid } = prepareSpec(detail.value, fields.value, values.value)
  errors.value = invalid
  if (Object.keys(invalid).length) {
    await nextTick()
    form.value?.querySelector('[aria-invalid="true"]')?.focus()
    return
  }
  submitting.value = true
  try {
    const accepted = await create(spec, (key) => api.create(spec, key))
    if (mounted) {
      submitted.value = accepted
      window.location.hash = jobLink(accepted.job_id)
    }
  } catch (cause) {
    submitError.value = errorText(cause)
    if (cause instanceof ApiError) messages.value = validationMessages(cause.details)
  } finally {
    submitting.value = false
  }
}
watch([type, templateId], loadDetail)
watch(
  () => values.value['/industry'],
  (nextIndustry, prevIndustry) => {
    if (!nextIndustry || nextIndustry === prevIndustry) return
    const exampleIndustry = example.value?.fields['/industry']
    const exampleCompanies = example.value?.fields['/companies']
    if (exampleIndustry && nextIndustry !== exampleIndustry && Array.isArray(exampleCompanies)) {
      const current = lines('/companies')
      if (current.length === exampleCompanies.length && current.every((item, i) => item === exampleCompanies[i])) {
        values.value['/companies'] = ''
      }
    }
  },
)
onMounted(loadTemplates)
onUnmounted(() => {
  mounted = false
  listController?.abort()
  detailController?.abort()
})
</script>

<template>
  <a class="back-link" href="#/reports">← 报告列表</a>
  <section class="hero">
    <div><h1>新建报告</h1><p>选择研究类型，按模板填写报告范围。</p></div>
  </section>

  <div class="create-grid">
    <aside class="panel type-panel" aria-labelledby="report-types">
      <h2 id="report-types">报告类型</h2>
      <div class="type-list">
        <button v-for="(item, kind) in reportTypes" :key="kind" class="type-button"
          :aria-pressed="type === kind" :disabled="loadingList || !hasTemplate(kind) || submitting"
          @click="selectType(kind)">
          <span class="type-icon" aria-hidden="true">{{ { chart: '▥', compare: '◫', trend: '↗', pin: '⌖', globe: '◎' }[item.icon] }}</span>
          <span><strong>{{ item.name }}</strong><small>{{ item.detail }}</small></span>
        </button>
      </div>
    </aside>

    <section class="panel form-panel">
      <div class="panel-heading">
        <h2>{{ reportTypes[type].name }}</h2>
        <p v-if="detail">{{ detail.title }} · 模板版本 {{ detail.version }}</p>
      </div>
      <div v-if="listError || detailError" class="notice danger" role="alert">
        <p>{{ listError || detailError }}</p>
        <button class="button" @click="listError ? loadTemplates() : loadDetail()">重新加载</button>
      </div>
      <p v-else-if="loadingList || loadingDetail" class="form-content" role="status">正在读取模板…</p>
      <p v-else-if="!detail" class="form-content">当前没有已部署的模板。</p>
      <form v-if="detail" ref="form" class="form-content" novalidate @submit.prevent="submit">
        <fieldset :disabled="submitting || !!submitted">
          <div v-if="candidates.length > 1" class="field template-choice">
            <label for="template-selection">报告模板</label>
            <select id="template-selection" v-model="templateId">
              <option v-for="item in candidates" :key="item.template_id" :value="item.template_id">{{ item.title }} · v{{ item.version }}</option>
            </select>
          </div>

          <div v-if="example" class="example-fill">
            <div>
              <strong>{{ example.title }}</strong>
              <small>填入的是静态受控示例参数，仅作填写参考，不代表当前资料库已包含对应完整真实资料。只补全空白项，填入后仍可自由修改。</small>
            </div>
            <button class="button" type="button" :disabled="!blankExampleFields.length" @click="fillExample">填入示例</button>
          </div>
          <div class="field-grid">
            <div v-for="field in basics" :key="field.pointer" class="field" :class="{ wide: field.type === 'array' }">
              <label :for="controlId(field.pointer)">{{ labelFor(field) }}</label>
              <textarea v-if="field.type === 'array'" :id="controlId(field.pointer)" v-model="values[field.pointer]"
                rows="3" :aria-required="field.required" :aria-invalid="!!errors[field.pointer]"
                :aria-describedby="controlId(field.pointer) + '-help'"></textarea>
              <select v-else-if="field.enum || field.const !== undefined" :id="controlId(field.pointer)"
                v-model="values[field.pointer]" :aria-required="field.required" :aria-invalid="!!errors[field.pointer]"
                :aria-describedby="controlId(field.pointer) + '-help'">
                <option v-if="field.required && field.const === undefined" value="" disabled>请选择</option>
                <option v-for="option in field.enum || [field.const]" :key="option" :value="option">{{ optionLabels[option] || option }}</option>
              </select>
              <input v-else :id="controlId(field.pointer)" v-model="values[field.pointer]"
                :type="field.format === 'date' ? 'date' : 'text'"
                :list="field.format !== 'date' && suggestions(field).length ? controlId(field.pointer) + '-options' : undefined"
                :inputmode="field.pointer.startsWith('/period/') ? 'numeric' : undefined"
                :aria-required="field.required" :aria-invalid="!!errors[field.pointer]"
                :aria-describedby="controlId(field.pointer) + '-help'">
              <datalist v-if="field.type === 'string' && !field.enum && field.const === undefined && field.format !== 'date' && suggestions(field).length" :id="controlId(field.pointer) + '-options'">
                <option v-for="option in suggestions(field)" :key="option" :value="option">{{ suggestionLabels[option] || option }}</option>
              </datalist>
              <div v-if="field.type === 'array' && suggestions(field).length" class="quick-choices"
                role="group" aria-label="示例候选项">
                <button v-for="option in suggestions(field)" :key="option" type="button" class="button"
                  :disabled="lines(field.pointer).includes(option)" @click="addChoice(field.pointer, option)">
                  {{ suggestionLabels[option] || option }}
                </button>
              </div>
              <small :id="controlId(field.pointer) + '-help'" :class="{ problem: errors[field.pointer] }">{{ errors[field.pointer] || hint(field) }}</small>
            </div>
          </div>

          <details v-if="settings.length" class="settings" :open="settings.some((field) => errors[field.pointer]) || undefined">
            <summary>报告设置</summary>
            <div class="field-grid">
              <div v-for="field in settings" :key="field.pointer" class="field">
                <label :for="controlId(field.pointer)">{{ labelFor(field) }}</label>
                <select v-if="field.enum || field.const !== undefined" :id="controlId(field.pointer)" v-model="values[field.pointer]"
                  :aria-required="field.required" :aria-invalid="!!errors[field.pointer]">
                  <option v-for="option in field.enum || [field.const]" :key="option" :value="option">{{ optionLabels[option] || option }}</option>
                </select>
                <input v-else :id="controlId(field.pointer)" v-model="values[field.pointer]"
                  :aria-required="field.required" :aria-invalid="!!errors[field.pointer]">
                <small v-if="errors[field.pointer]" class="problem">{{ errors[field.pointer] }}</small>
              </div>
            </div>
          </details>
        </fieldset>
        <div v-if="submitError" class="notice danger" role="alert">
          <p>{{ submitError }}</p>
          <ul v-if="messages.length"><li v-for="(message, index) in messages" :key="index">{{ message }}</li></ul>
        </div>
        <div class="form-footer">
          <button class="button primary" type="submit" :disabled="submitting || !!submitted">
            {{ submitting ? '正在提交…' : '生成报告' }} <span aria-hidden="true">→</span>
          </button>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
.example-fill { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; padding: 12px 16px; margin-bottom: 20px; border: 1px solid var(--line); border-radius: 8px; background: var(--tint); }
.example-fill small { display: block; margin-top: 2px; }
.quick-choices { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
.quick-choices .button { min-height: 30px; padding: 3px 10px; color: var(--accent); }
</style>
