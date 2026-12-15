<script setup>
import { ref } from 'vue'
import { api } from '../api/client.js'
import { labelsFrom, metadataFrom, tagFields } from '../types/knowledge.js'
import KbTagFields from './KbTagFields.vue'

const props = defineProps({ local: Boolean, run: Function })
const emit = defineEmits(['accepted'])
const fields = ref({})
const file = ref(null)
const picker = ref(null)
const url = ref('')
const allowUnlisted = ref(false)

function prefill() {
  props.run(async () => {
    const info = await api.prefillDocument(props.local ? { file: file.value } : { url: url.value })
    fields.value = { ...metadataFrom(info), ...tagFields(info) }
  }, '已预填，请核对后再入库。')
}

function submit() {
  props.run(async () => {
    let metadata = metadataFrom(fields.value)
    const labels = labelsFrom(fields.value)
    if (props.local) {
      await api.uploadDocument(file.value, metadata, labels)
      picker.value.value = ''
      file.value = null
    } else {
      // The API accepts omitted metadata or a complete triple.
      const count = Object.keys(metadata).length
      if (count && count < 3) {
        const defaults = await api.prefillDocument({ url: url.value })
        metadata = { ...metadataFrom(defaults), ...metadata }
      }
      await api.captureUrl({
        url: url.value, allow_unlisted: allowUnlisted.value,
        metadata: count ? metadata : undefined,
        labels: labels.industries.length || labels.regions.length ? labels : undefined,
      })
      url.value = ''
      allowUnlisted.value = false
    }
    fields.value = {}
    emit('accepted')
  }, '已提交入库，可在资料列表查看进度。')
}
</script>

<template>
  <form class="panel kb-stack panel-body" :aria-label="local ? '本地文件上传' : '权威链接快照入库'" @submit.prevent="submit">
    <h2>{{ local ? '本地文件上传' : '权威链接快照入库' }}</h2>
    <div class="kb-input-action">
      <label v-if="local">选择文件
        <input ref="picker" type="file" required accept=".pdf,.docx,.csv,.xlsx"
          @change="file = $event.target.files[0]; fields = {}">
      </label>
      <label v-else>来源链接<input v-model.trim="url" type="url" required placeholder="https://" @input="allowUnlisted = false"></label>
      <button type="button" class="button" :disabled="local ? !file : !url" @click="prefill">{{ local ? 'AI 预填元信息' : '预填' }}</button>
    </div>
    <label>标题<input v-model.trim="fields.title" :required="local" :placeholder="local ? '' : '可选，默认从网页提取'"></label>
    <div class="field-grid">
      <label>发布机构<input v-model.trim="fields.publisher" :required="local"></label>
      <label>发布日期<input v-model="fields.published_at" type="date" :required="local"></label>
      <KbTagFields v-model:industries="fields.industries" v-model:regions="fields.regions" />
    </div>
    <div class="actions between">
      <small v-if="local">支持 PDF、DOCX、CSV 和 XLSX</small>
      <label v-else class="actions"><input v-model="allowUnlisted" type="checkbox">允许非白名单域名抓取</label>
      <button class="button primary">{{ local ? '上传并入库' : '抓取并入库' }}</button>
    </div>
  </form>
</template>
