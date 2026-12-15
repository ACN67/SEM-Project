<script setup>
defineProps({ result: Object })
defineEmits(['page'])
</script>

<template>
  <div v-if="result && (result.total > result.limit || result.page > 1)" class="pagination">
    <button class="button" :disabled="result.page <= 1" @click="$emit('page', result.page - 1)">上一页</button>
    <span>第 {{ result.page }} 页</span>
    <button class="button" :disabled="result.page * result.limit >= result.total" @click="$emit('page', result.page + 1)">下一页</button>
  </div>
</template>
