<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { api, errorText } from '../api/client.js'

const props = defineProps({ run: Function, signal: Object })
const current = ref(null)
const loading = ref(true)
const loadError = ref('')
const testResult = ref(null)
const form = reactive({
  base_url: '',
  model_name: '',
  api_key: '',
  reasoning_effort: '',
  timeout_seconds: 120,
})

const sourceLabels = {
  runtime: '管理后台运行时配置（热生效）',
  env: '环境变量（.env 默认）',
  demo: '演示模式（未配置外部模型）',
}

function urlOrigin(value) {
  try {
    const parsed = new URL((value || '').trim())
    return parsed.origin.toLowerCase()
  } catch {
    return ''
  }
}

const originChanged = computed(() => {
  if (!current.value?.api_key_configured || !current.value?.base_url) return false
  const next = urlOrigin(form.base_url)
  const prev = urlOrigin(current.value.base_url)
  return Boolean(next && prev && next !== prev)
})

const keyRequired = computed(() => !current.value?.api_key_configured || originChanged.value)

function applyConfig(data) {
  current.value = data
  form.base_url = data.base_url || 'https://api.deepseek.com/v1'
  form.model_name = data.model_name || 'deepseek-flash'
  form.api_key = ''
  form.reasoning_effort = data.reasoning_effort || ''
  form.timeout_seconds = data.timeout_seconds || 120
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    applyConfig(await api.adminModelConfig(props.signal))
  } catch (cause) {
    if (!props.signal?.aborted) loadError.value = errorText(cause)
  } finally {
    loading.value = false
  }
}

watch(
  () => [form.base_url, form.model_name, form.api_key, form.reasoning_effort, form.timeout_seconds],
  () => {
    testResult.value = null
  },
)

function buildPayload(includeOptionalEmptyKey = false) {
  const payload = {
    base_url: form.base_url.trim(),
    model_name: form.model_name.trim(),
    reasoning_effort: form.reasoning_effort || null,
    timeout_seconds: Number(form.timeout_seconds) || 60,
  }
  if (form.api_key.trim()) {
    payload.api_key = form.api_key.trim()
  } else if (includeOptionalEmptyKey) {
    payload.api_key = null
  }
  return payload
}

function save() {
  if (loading.value || loadError.value) return
  testResult.value = null
  props.run(async () => {
    const updated = await api.saveAdminModelConfig(buildPayload())
    applyConfig(updated)
  }, '模型与 API 配置已保存并立即生效（无需重启服务）。')
}

function testConnection() {
  if (loading.value || loadError.value) return
  testResult.value = null
  props.run(async () => {
    testResult.value = await api.testAdminModelConfig(buildPayload(true))
  })
}

function resetToEnv() {
  if (loading.value || loadError.value) return
  testResult.value = null
  props.run(async () => {
    const updated = await api.resetAdminModelConfig()
    applyConfig(updated)
  }, '已恢复为环境变量（.env）默认配置。')
}

onMounted(() => {
  load()
})
</script>

<template>
  <section class="panel kb-stack">
    <div class="panel-heading actions between">
      <div>
        <h2>模型与 API 配置</h2>
        <p class="muted">仅管理员可见。保存后写入受忽略的 <code>runtime/model_config.json</code> 并热更新生效，API Key 仅脱敏展示、不回传明文。</p>
      </div>
      <span v-if="current" class="badge" :class="{ 'tone-complete': current.configured }">
        {{ sourceLabels[current.source] || current.source }}
      </span>
    </div>

    <div v-if="loading" class="panel-body">
      <p class="muted">正在读取模型配置…</p>
    </div>

    <div v-else-if="loadError" class="panel-body kb-stack">
      <p role="alert" class="notice danger">{{ loadError }}</p>
      <div class="actions">
        <button class="button" type="button" @click="load">重试加载</button>
      </div>
    </div>

    <form v-else class="panel-body kb-stack" @submit.prevent="save">
      <div class="kb-intake">
        <label>
          API 请求地址（OpenAI 兼容）
          <input v-model="form.base_url" type="url" required placeholder="https://api.deepseek.com/v1" list="api-url-presets">
          <datalist id="api-url-presets">
            <option value="https://api.deepseek.com/v1" />
            <option value="https://api.openai.com/v1" />
          </datalist>
        </label>

        <label>
          模型名称
          <input v-model="form.model_name" required placeholder="deepseek-flash" list="model-name-presets">
          <datalist id="model-name-presets">
            <option value="deepseek-flash" />
            <option value="deepseek-chat" />
            <option value="deepseek-reasoner" />
          </datalist>
        </label>
      </div>

      <div class="kb-intake">
        <label>
          API Key
          <input
            v-model="form.api_key"
            type="password"
            autocomplete="off"
            :required="keyRequired"
            :placeholder="originChanged ? '已更换服务地址，请重新填写新供应商的 API Key' : (current?.api_key_configured ? `已配置（${current.api_key_masked}），留空保持不变` : '请输入 API Key（如 sk-...）')"
          >
          <small v-if="originChanged" class="problem">更换 API 服务地址后需重新填写对应供应商的 API Key，不会转发旧密钥。</small>
        </label>

        <label>
          思考强度（reasoning_effort）
          <select v-model="form.reasoning_effort">
            <option value="">默认（不传）</option>
            <option value="low">low（轻量思考）</option>
            <option value="medium">medium（均衡思考）</option>
            <option value="high">high（深度思考）</option>
          </select>
        </label>
      </div>

      <label style="max-width: 240px;">
        单次请求超时（秒）
        <input v-model.number="form.timeout_seconds" type="number" min="10" max="600" step="10" required>
      </label>

      <div v-if="testResult" role="status" class="notice" :class="testResult.ok ? 'success' : 'danger'">
        {{ testResult.message }}
      </div>

      <div class="actions">
        <button class="button primary" type="submit">保存并立即生效</button>
        <button class="button" type="button" @click="testConnection">测试连接</button>
        <button v-if="current?.source === 'runtime'" class="button subtle" type="button" @click="resetToEnv">恢复 .env 默认</button>
      </div>
    </form>
  </section>
</template>
