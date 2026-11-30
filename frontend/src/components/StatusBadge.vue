<script setup>
import { computed } from 'vue'
import { statusLabel } from '../types/workflow.js'

const props = defineProps({ status: String })
const tone = computed(() => {
  if (['COMPLETED', 'SUCCEEDED', 'READY', 'PASS'].includes(props.status)) return 'green'
  if (['FAILED', 'BLOCK', 'FAIL'].includes(props.status)) return 'red'
  if (['COMPLETED_WITH_WARNINGS', 'WARN', 'WAITING_DEPENDENCY'].includes(props.status)) return 'amber'
  if (['RUNNING', 'QUEUED'].includes(props.status)) return 'blue'
  return 'muted'
})
</script>

<template>
  <span class="badge" :class="'tone-' + tone"><span aria-hidden="true"></span>{{ statusLabel(status) }}</span>
</template>
