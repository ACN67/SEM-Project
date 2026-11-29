<script setup>
import { computed } from 'vue'
import { citationEntries } from '../types/workflow.js'

const props = defineProps({
  document: { type: Object, required: true },
  content: { type: Object, required: true },
})
const emit = defineEmits(['select'])
const citations = computed(() => citationEntries(props.document, props.content))
</script>

<template>
  <span v-if="citations.length" class="citations">
    <button v-for="item in citations" :key="item.id" type="button" class="citation"
      :aria-label="item.number ? '查看证据 ' + item.number + '：' + item.evidence.title : '查看缺失证据 ' + item.id"
      @click="emit('select', item, $event.currentTarget)">{{ item.number || '?' }}</button>
  </span>
</template>
