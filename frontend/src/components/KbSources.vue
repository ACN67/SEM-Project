<script setup>
import { ref } from 'vue'
import { api } from '../api/client.js'
import { labelsFrom, sourceTypes, tagFields } from '../types/knowledge.js'
import KbTags from './KbTags.vue'
import KbTagFields from './KbTagFields.vue'

const props = defineProps({ items: Array, run: Function, reload: Function })
const draft = ref({ source_type: 'government' })
const editing = ref(null)

function defaults(fields) {
  return { feed_url: fields.feed_url || null, ...labelsFrom(fields, 'default_') }
}

function create() {
  props.run(async () => {
    const { name, domain, source_type } = draft.value
    await api.createSource({ name, domain, source_type, enabled: true, ...defaults(draft.value) })
    draft.value = { source_type: 'government' }
    await props.reload()
  }, '已添加可信源。')
}

function update(id, patch) {
  props.run(async () => {
    await api.updateSource(id, patch)
    if (editing.value?.id === id) editing.value = null
    await props.reload()
  }, '已更新可信源。')
}
</script>

<template>
  <div class="kb-stack">
    <form class="panel panel-body kb-stack" aria-label="添加可信源" @submit.prevent="create">
      <h2>添加可信源</h2>
      <div class="field-grid">
        <label>名称<input v-model.trim="draft.name" required></label>
        <label>域名<input v-model.trim="draft.domain" required placeholder="例如 miit.gov.cn"></label>
        <label>类型<select v-model="draft.source_type">
          <option v-for="(name, key) in sourceTypes" :key="key" :value="key">{{ name }}</option>
        </select></label>
        <label>订阅 Feed URL（可选）<input v-model.trim="draft.feed_url" type="url"></label>
        <KbTagFields v-model:industries="draft.industries" v-model:regions="draft.regions" prefix="默认" />
      </div>
      <div><button class="button primary">添加可信源</button></div>
    </form>
    <section class="panel">
      <div class="panel-heading actions between">
        <h2>可信源白名单</h2>
        <button class="button subtle" @click="run(reload)">刷新白名单</button>
      </div>
      <p v-if="!items?.length" class="empty">{{ items ? '暂无可信源' : '正在读取可信源…' }}</p>
      <article v-for="row in items" :key="row.source_id" class="panel-body kb-item">
        <div class="actions between">
          <div class="actions">
            <h3>{{ row.name }}</h3><span class="badge">{{ sourceTypes[row.source_type] || '其他' }}</span>
            <small>{{ row.domain }} · {{ row.enabled ? '已启用' : '已停用' }}</small>
          </div>
          <div class="actions">
            <button class="button" @click="update(row.source_id, { enabled: !row.enabled })">{{ row.enabled ? '停用' : '启用' }}</button>
            <button class="button subtle" @click="editing = { id: row.source_id, feed_url: row.feed_url, ...tagFields(row, 'default_') }">编辑</button>
          </div>
        </div>
        <form v-if="editing?.id === row.source_id" class="kb-edit" @submit.prevent="update(row.source_id, defaults(editing))">
          <label>订阅 Feed URL（可选）<input v-model.trim="editing.feed_url" type="url"></label>
          <KbTagFields v-model:industries="editing.industries" v-model:regions="editing.regions" prefix="默认" />
          <button class="button primary">保存</button>
          <button class="button" type="button" @click="editing = null">取消</button>
        </form>
        <template v-else>
          <small v-if="row.feed_url">{{ row.feed_url }}</small>
          <div class="actions"><KbTags :row="row" prefix="default_" /></div>
        </template>
      </article>
    </section>
  </div>
</template>
