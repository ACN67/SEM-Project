<script setup>
import { computed } from 'vue'
import { statusLabel } from '../types/workflow.js'

const props = defineProps({ status: String })
const symbols = { complete: '✓', failed: '×', warning: '!', active: '●', muted: '○' }
const tone = computed(() => {
  if (['COMPLETED', 'SUCCEEDED', 'READY', 'PASS'].includes(props.status)) return 'complete'
  if (['FAILED', 'BLOCK', 'FAIL'].includes(props.status)) return 'failed'
  if (['COMPLETED_WITH_WARNINGS', 'WARN', 'WAITING_DEPENDENCY'].includes(props.status)) return 'warning'
  if (['RUNNING', 'QUEUED'].includes(props.status)) return 'active'
  return 'muted'
})
</script>

<template>
  <span class="badge" :class="'tone-' + tone"><span aria-hidden="true" :data-symbol="symbols[tone]"></span>{{ statusLabel(status) }}</span>
</template>
