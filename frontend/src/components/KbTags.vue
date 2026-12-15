<script setup>
defineProps({ row: Object, prefix: { type: String, default: '' } })
</script>

<template>
  <span v-for="tag in row?.[prefix + 'industries']" :key="'i' + tag" class="badge tone-active" title="行业">{{ tag }}</span>
  <span v-for="tag in row?.[prefix + 'regions']" :key="'r' + tag" class="badge" title="地区">{{ tag }}</span>
</template>
