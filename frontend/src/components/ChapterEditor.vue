<script setup>
import { computed, ref, toRaw } from 'vue'
import { useDraftGuard } from '../stores/navigation.js'
import { validationMessages } from '../types/forms.js'

const props = defineProps({
  chapter: { type: Object, required: true },
  saving: Boolean,
  error: Object,
  conflictUrl: String,
})
const emit = defineEmits(['save', 'close'])
const blocks = ref(structuredClone(toRaw(props.chapter.blocks)))
const errors = computed(() => validationMessages(props.error?.details))
const dirty = computed(() => JSON.stringify(blocks.value) !== JSON.stringify(props.chapter.blocks))
useDraftGuard(dirty)
const copyStatus = ref('')
const invalid = ref('')
function addParagraph() {
  const suffix = Array.from(crypto.getRandomValues(new Uint32Array(4)), (value) => value.toString(16).padStart(8, '0')).join('')
  blocks.value.push({ type: 'paragraph', block_id: 'p_' + suffix, text: '', evidence_ids: [], metric_ids: [] })
}
function save() {
  invalid.value = ''
  if (!blocks.value.length || blocks.value.some((block) => block.type === 'paragraph' && !block.text.trim()
    || block.type === 'table' && block.columns.some((column) => !column.trim()))) {
    invalid.value = '至少保留一个内容块，段落和表头须填写文字。'
    return
  }
  emit('save', structuredClone(toRaw(blocks.value)))
}
async function copyDraft() {
  const text = blocks.value.flatMap((block) => {
    if (block.type === 'paragraph') return [block.text]
    if (block.type === 'table') return [block.columns.join('\t'), ...block.rows.map((row) => row.map((cell) => cell.text).join('\t'))]
    return []
  }).join('\n\n')
  try {
    await navigator.clipboard.writeText(text)
    copyStatus.value = '已复制正文。'
  } catch {
    copyStatus.value = '复制不可用，可从文本框手动复制。'
  }
}
</script>

<template>
  <form class="chapter-editor" @submit.prevent="save">
    <fieldset :disabled="saving">
      <p class="muted">保存将创建新版本。已有内容的证据、指标和图表引用会随内容保留。</p>
      <div v-for="(block, index) in blocks" :key="block.block_id" class="edit-block">
        <template v-if="block.type === 'paragraph'">
          <div class="row between">
            <label :for="'editor-paragraph-' + index">段落 {{ index + 1 }}</label>
            <button type="button" class="button subtle" @click="blocks.splice(index, 1)">移除段落</button>
          </div>
          <textarea :id="'editor-paragraph-' + index" v-model="block.text" rows="4"></textarea>
        </template>
        <div v-else-if="block.type === 'table'" class="table-wrap">
          <table>
            <thead><tr><th v-for="(_column, columnIndex) in block.columns" :key="columnIndex">
              <input v-model="block.columns[columnIndex]" :aria-label="'第 ' + (columnIndex + 1) + ' 列表头'">
            </th></tr></thead>
            <tbody><tr v-for="(row, rowIndex) in block.rows" :key="rowIndex">
              <td v-for="(cell, colIndex) in row" :key="colIndex">
                <textarea v-model="cell.text" :aria-label="'第 ' + (rowIndex + 1) + ' 行第 ' + (colIndex + 1) + ' 列'" rows="2"></textarea>
              </td>
            </tr></tbody>
          </table>
        </div>
        <p v-else class="muted">图表引用 · {{ block.chart_id }}</p>
      </div>
      <button class="button" type="button" @click="addParagraph">＋ 添加段落</button>
    </fieldset>
    <p v-if="invalid" class="notice danger" role="alert">{{ invalid }}</p>
    <div v-if="error" class="notice danger" role="alert">
      <p>{{ error.message }}</p>
      <ul v-if="errors.length"><li v-for="(message, index) in errors" :key="index">{{ message }}</li></ul>
      <template v-if="conflictUrl">
        <p>当前草稿仍在编辑器中。请打开最新版本核对后重新编辑。</p>
        <div class="actions">
          <a class="button" :href="conflictUrl" target="_blank" rel="noopener">在新标签页查看最新版本 ↗</a>
          <button class="button" type="button" @click="copyDraft">复制草稿文字</button>
        </div>
        <p v-if="copyStatus" role="status">{{ copyStatus }}</p>
      </template>
    </div>
    <div class="actions">
      <button class="button primary" type="submit" :disabled="saving || !!conflictUrl || !dirty">
        {{ saving ? '正在保存…' : '保存新版本' }}
      </button>
      <button class="button" type="button" :disabled="saving" @click="emit('close')">退出编辑</button>
    </div>
  </form>
</template>
