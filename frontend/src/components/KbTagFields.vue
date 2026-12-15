<script setup>
const industries = defineModel('industries')
const regions = defineModel('regions')
defineProps({ prefix: String })
</script>

<template>
  <label>{{ prefix }}行业<input v-model="industries" placeholder="多个用逗号分隔"></label>
  <label>{{ prefix }}地区<input v-model="regions" placeholder="多个用逗号分隔"></label>
</template>
