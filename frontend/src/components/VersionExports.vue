<script setup>
import { onMounted, onUnmounted, reactive } from 'vue'
import { api, errorText, idempotentAction } from '../api/client.js'
import { createPoll } from '../stores/poll.js'
import { exportActive } from '../types/workflow.js'
import StatusBadge from './StatusBadge.vue'

const props = defineProps({ document: { type: Object, required: true } })
const formats = { docx: 'Word', pdf: 'PDF' }
const entries = reactive({ docx: {}, pdf: {} })
const submit = { docx: idempotentAction(), pdf: idempotentAction() }
const polls = {}
const downloads = new AbortController()
let mounted = true
function storageKey(format) {
  return 'sem:export:' + JSON.stringify([props.document.report_id, props.document.version_id, format])
}
function remember(format, value) {
  try {
    if (value) sessionStorage.setItem(storageKey(format), JSON.stringify(value))
    else sessionStorage.removeItem(storageKey(format))
  } catch {
    // Export status is still usable without browser storage.
  }
}
function track(format, accepted) {
  const entry = entries[format]
  polls[format]?.stop()
  entry.accepted = accepted
  polls[format] = createPoll((signal) => api.export(accepted.export_id, signal, accepted.status_url), {
    value(item) {
      if (item.version_id !== props.document.version_id || item.format !== format) {
        remember(format, null)
        entry.accepted = null
        entry.error = '导出任务与当前选择的版本或格式不一致。'
        polls[format].stop()
        return
      }
      entry.item = item
      entry.error = ''
    },
    error(error) {
      entry.error = errorText(error)
      if (error.status === 404) {
        remember(format, null)
        entry.accepted = null
      }
    },
    active: exportActive,
  })
  polls[format].start()
}
async function start(format) {
  const entry = entries[format]
  if (!props.document.exportable || entry.submitting || (entry.accepted && entry.item?.status !== 'FAILED')) return
  entry.submitting = true
  entry.error = ''
  try {
    const { report_id: reportId, version_id: versionId } = props.document
    const accepted = await submit[format]([reportId, versionId, format], (key) => api.beginExport(reportId, versionId, format, key))
    remember(format, accepted)
    if (!mounted) return
    entry.item = null
    track(format, accepted)
  } catch (error) {
    entry.error = errorText(error)
  } finally {
    entry.submitting = false
  }
}

async function download(format) {
  const entry = entries[format]
  if (entry.downloading) return
  entry.downloading = true
  entry.downloadError = ''
  try {
    const blob = await api.download(entry.item, downloads.signal)
    if (!mounted) return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = '报告-' + props.document.version_id.replace(/[^\p{L}\p{N}._-]/gu, '_') + '.' + format
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 30000)
  } catch (error) {
    if (mounted) {
      if (error?.status === 404 || error?.code === 'RESOURCE_NOT_FOUND' || error?.code === 'EXPORT_NOT_FOUND') {
        remember(format, null)
        entry.accepted = null
        entry.item = null
        entry.error = '导出文件已失效或被清理，请点击重新导出。'
      } else {
        entry.downloadError = errorText(error)
      }
    }
  } finally {
    entry.downloading = false
  }
}

onMounted(() => {
  for (const format of Object.keys(formats)) {
    try {
      const accepted = JSON.parse(sessionStorage.getItem(storageKey(format)))
      if (accepted?.export_id) track(format, accepted)
    } catch {
      // An unavailable or expired session entry can be recreated from this version.
    }
  }
})
onUnmounted(() => {
  mounted = false
  downloads.abort()
  Object.values(polls).forEach((poll) => poll.stop())
})
</script>

<template>
  <section class="panel export-panel" aria-labelledby="export-title">
    <div class="panel-heading"><h2 id="export-title">下载文件</h2><p>当前查看版本 · {{ document.version_id }}</p></div>
    <div class="panel-body">
      <p v-if="!document.exportable" class="notice warning">
        {{ document.stale_chapter_ids.length ? '更新过期章节并通过检查后，可导出此报告的新版本。' : '该版本尚未满足导出条件，请查看质量检查。' }}
      </p>
      <div v-for="(label, format) in formats" :key="format" class="export-item">
        <div class="row between">
          <strong>{{ label }}</strong>
          <button v-if="entries[format].item?.status === 'READY' && entries[format].item.download_url" class="button"
            :disabled="entries[format].downloading" @click="download(format)">
            {{ entries[format].downloading ? '正在下载…' : '下载 ' + label + ' ↓' }}
          </button>
          <button v-else-if="!entries[format].accepted || entries[format].item?.status === 'FAILED'" class="button"
            :disabled="!document.exportable || entries[format].submitting" @click="start(format)">
            {{ entries[format].submitting ? '正在提交…' : entries[format].item?.status === 'FAILED' ? '重试导出 ' + label : '导出 ' + label }}
          </button>
          <StatusBadge v-else :status="entries[format].item?.status || 'QUEUED'" />
        </div>
        <details v-if="entries[format].item?.checksum" class="checksum">
          <summary>SHA-256</summary><code>{{ entries[format].item.checksum }}</code>
        </details>
        <p v-if="entries[format].downloadError" class="problem" role="alert">{{ entries[format].downloadError }}</p>
        <p v-if="entries[format].item?.error" class="problem" role="alert">{{ entries[format].item.error.message }}</p>
        <div v-if="entries[format].error" class="problem" role="alert">
          <p>{{ entries[format].error }}</p>
          <button v-if="entries[format].accepted" class="button" @click="polls[format].start()">重新查询</button>
        </div>
      </div>
    </div>
  </section>
</template>
