<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api/client.js'
import { labelsFrom, sourceTypes } from '../types/knowledge.js'
import { safeSourceUrl } from '../types/workflow.js'
import KbTags from './KbTags.vue'
import KbTagFields from './KbTagFields.vue'
import KbPager from './KbPager.vue'

const props = defineProps({ run: Function, signal: AbortSignal })
const emit = defineEmits(['pending', 'accepted'])
const filter = ref('')
const result = ref()
const topic = ref({})
const patrol = ref()
const candidate = ref({})
const snapshots = ref({})

async function load(status = '', page = 1) {
  const rows = await api.adminCandidates(status, page, props.signal)
  filter.value = status
  result.value = rows
  const pending = status === 'PENDING' ? rows : await api.adminCandidates('PENDING', 1, props.signal)
  emit('pending', pending.total)
}

function register() {
  props.run(async () => {
    const { source_url, title, publisher, summary } = candidate.value
    await api.submitCandidate({
      source_url, title: title || undefined, publisher: publisher || undefined,
      summary, ...labelsFrom(candidate.value, 'suggested_'),
    })
    candidate.value = {}
    await load()
  }, '候选链接已登记。')
}

function runPatrol() {
  props.run(async () => {
    patrol.value = null
    patrol.value = await api.runPatrol(topic.value)
    await load()
  })
}

function review(id, approve) {
  props.run(async () => {
    try {
      if (approve) {
        await api.approveCandidate(id, { snapshot_from_summary: !!snapshots.value[id] })
        emit('accepted')
      } else {
        await api.rejectCandidate(id)
      }
      delete snapshots.value[id]
    } finally {
      // A failed capture also changes the candidate's persisted status.
      await load(filter.value, result.value.page)
    }
  }, approve ? '已批准入库。' : '已忽略候选链接。')
}

onMounted(() => props.run(() => load()))
</script>

<template>
  <div class="kb-stack">
    <section class="panel panel-body kb-stack">
      <h2>专题巡检</h2>
      <form class="kb-edit" @submit.prevent="runPatrol">
        <label>行业<input v-model.trim="topic.industry"></label>
        <label>地区<input v-model.trim="topic.region"></label>
        <label>关键词<input v-model.trim="topic.query"></label>
        <button class="button primary">立即巡检权威源</button>
      </form>
      <div v-if="patrol" role="status">
        <p>获取 {{ patrol.fetched }} 条 · 新增 {{ patrol.created }} 条 · 跳过重复 {{ patrol.skipped_duplicates }} 条</p>
        <p class="muted">{{ patrol.hint }}</p>
        <p v-for="(error, i) in patrol.errors" :key="i" class="problem">{{ error }}</p>
      </div>
      <details>
        <summary>手动登记候选链接</summary>
        <form class="kb-stack" aria-label="手动登记候选链接" @submit.prevent="register">
          <label>候选链接<input v-model.trim="candidate.source_url" required type="url" placeholder="https://"></label>
          <div class="field-grid">
            <label>标题<input v-model.trim="candidate.title"></label>
            <label>发布机构<input v-model.trim="candidate.publisher"></label>
            <KbTagFields v-model:industries="candidate.industries" v-model:regions="candidate.regions" />
          </div>
          <label>摘要<textarea v-model.trim="candidate.summary" rows="3" maxlength="16000"></textarea></label>
          <div><button class="button primary">登记候选</button></div>
        </form>
      </details>
    </section>
    <section class="panel">
      <div class="panel-heading actions kb-filters">
        <button v-for="status in ['', 'PENDING', 'INGESTED', 'REJECTED', 'FAILED']" :key="status"
          class="button" :aria-pressed="filter === status" @click="run(() => load(status))">{{ status || '全部' }}</button>
      </div>
      <p v-if="!result?.items.length" class="empty">{{ result ? '暂无候选链接' : '正在读取候选…' }}</p>
      <article v-for="row in result?.items" :key="row.candidate_id" class="panel-body kb-item">
        <div class="actions">
          <span class="badge">{{ sourceTypes[row.trust_tier] || '其他' }}</span>
          <h3><a :href="safeSourceUrl(row.source_url)" target="_blank" rel="noreferrer">{{ row.title || row.source_url }}</a></h3>
          <strong>{{ row.status }}</strong>
        </div>
        <small>{{ row.source_domain }} · {{ row.publisher }} · {{ row.published_at }}</small>
        <p v-if="row.summary">{{ row.summary }}</p>
        <div class="actions"><KbTags :row="row" prefix="suggested_" /></div>
        <p v-if="row.error_message" class="problem">{{ row.error_message }}</p>
        <div v-if="['PENDING', 'FAILED'].includes(row.status)" class="actions">
          <button class="button primary" @click="review(row.candidate_id, true)">批准入库</button>
          <button class="button" @click="review(row.candidate_id, false)">忽略</button>
          <label class="actions"><input v-model="snapshots[row.candidate_id]" type="checkbox" :disabled="!row.summary?.trim()">远端不可达时生成摘要快照</label>
          <small v-if="snapshots[row.candidate_id]">勾选后直接使用摘要，不抓取原文。</small>
        </div>
      </article>
      <KbPager :result="result" @page="run(() => load(filter, $event))" />
    </section>
  </div>
</template>
