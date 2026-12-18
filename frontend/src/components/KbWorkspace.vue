<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { api, errorText } from '../api/client.js'
import { createPoll } from '../stores/poll.js'
import { labelsFrom, tagFields } from '../types/knowledge.js'
import KbIntake from './KbIntake.vue'
import KbCandidates from './KbCandidates.vue'
import KbSources from './KbSources.vue'
import KbModelConfig from './KbModelConfig.vue'
import KbTags from './KbTags.vue'
import KbTagFields from './KbTagFields.vue'
import KbPager from './KbPager.vue'

const emit = defineEmits(['leave'])
const tabs = ['资料库与入库', '巡检待审池', '可信源白名单', '模型与 API 配置']
const tab = ref(0)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const documents = ref()
const page = ref(1)
const editing = ref(null)
const pending = ref()
const sources = ref()
const controller = new AbortController()
const { signal } = controller

function handleError(cause) {
  if (signal.aborted) return
  if (cause.status === 401) emit('leave', true)
  else error.value = errorText(cause)
}

async function run(action, message = '') {
  if (busy.value) return
  busy.value = true
  error.value = notice.value = ''
  try {
    await action()
    notice.value = message
  } catch (cause) {
    handleError(cause)
  } finally {
    busy.value = false
  }
}

const poll = createPoll(signal => api.adminDocuments(page.value, signal), {
  value: result => { documents.value = result },
  error: handleError,
  active: result => result.items.some(row => ['QUEUED', 'PROCESSING'].includes(row.ingest_status)),
})

function loadDocuments(next = 1) {
  if (signal.aborted) return
  page.value = next
  editing.value = null
  return poll.start()
}

function saveLabels() {
  run(async () => {
    await api.updateDocumentLabels(editing.value.id, labelsFrom(editing.value))
    await loadDocuments(page.value)
  }, '标签已保存。')
}

async function loadSources() {
  sources.value = (await api.adminSources(signal)).items
}

function logout() {
  run(async () => {
    await api.adminLogout()
    emit('leave', false)
  })
}

onMounted(() => {
  loadDocuments()
  loadSources().catch(handleError)
})
onUnmounted(() => {
  controller.abort()
  poll.stop()
})
</script>

<template>
  <fieldset class="kb" :disabled="busy" :aria-busy="busy">
    <div class="hero">
      <div>
        <h1>知识库管理后台</h1>
        <p class="actions kb-counts">
          <span>资料数 <b>{{ documents?.total ?? '—' }}</b></span>
          <span>待审候选数 <b>{{ pending ?? '—' }}</b></span>
          <span>启用可信源数 <b>{{ sources?.filter(item => item.enabled).length ?? '—' }}</b></span>
        </p>
      </div>
      <button class="button" @click="logout">退出管理会话</button>
    </div>
    <nav class="actions kb-tabs" aria-label="知识库管理">
      <button v-for="(name, index) in tabs" :key="name" :aria-pressed="index === tab"
        @click="tab = index; notice = ''">{{ name }}</button>
    </nav>
    <div v-if="error" role="alert" class="notice danger">{{ error }}</div>
    <p v-else-if="busy || notice" role="status" class="notice warning">{{ busy ? '正在处理…' : notice }}</p>
    <div v-show="tab === 0" class="kb-stack">
      <div class="kb-intake">
        <KbIntake local :run="run" @accepted="loadDocuments()" />
        <KbIntake :run="run" @accepted="loadDocuments()" />
      </div>
      <section class="panel">
        <div class="panel-heading actions between">
          <h2>库内资料列表</h2>
          <button class="button subtle" @click="run(() => loadDocuments(page))">刷新资料</button>
        </div>
        <p v-if="!documents?.items.length" class="empty">{{ documents ? '暂无资料' : '正在读取资料…' }}</p>
        <article v-for="doc in documents?.items" :key="doc.document_version_id" class="panel-body kb-item">
          <div class="actions between">
            <h3>{{ doc.title }}</h3>
            <span class="badge" :class="{ 'tone-complete': doc.ingest_status === 'READY', 'tone-failed': doc.ingest_status === 'FAILED' }">{{ doc.ingest_status }}</span>
          </div>
          <small>{{ doc.publisher }} · {{ doc.published_at }} · {{ doc.original_filename }}</small>
          <p v-if="doc.error" class="problem">{{ doc.error.message || doc.error }}</p>
          <form v-if="editing?.id === doc.document_version_id" class="kb-edit" @submit.prevent="saveLabels">
            <KbTagFields v-model:industries="editing.industries" v-model:regions="editing.regions" />
            <button class="button primary">保存标签</button>
            <button class="button" type="button" @click="editing = null">取消</button>
          </form>
          <div v-else class="actions">
            <KbTags :row="doc.labels" />
            <button class="button subtle" @click="editing = { id: doc.document_version_id, ...tagFields(doc.labels) }">编辑标签</button>
          </div>
        </article>
        <KbPager :result="documents" @page="loadDocuments" />
      </section>
    </div>
    <KbCandidates v-show="tab === 1" :run="run" :signal="signal" @pending="pending = $event"
      @accepted="loadDocuments()" />
    <KbSources v-show="tab === 2" :items="sources" :run="run" :reload="loadSources" />
    <KbModelConfig v-show="tab === 3" :run="run" :signal="signal" />
  </fieldset>
</template>
