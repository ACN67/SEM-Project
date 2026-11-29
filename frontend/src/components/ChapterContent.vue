<script setup>
import { ref } from 'vue'
import { api } from '../api/client.js'
import Citations from './Citations.vue'

const props = defineProps({
  chapter: { type: Object, required: true },
  document: { type: Object, required: true },
})
const emit = defineEmits(['citation'])
const failedImages = ref(new Set())
const findChart = (id) => props.document.charts.find((item) =>
  item.chart_id === id && item.chapter_id === props.chapter.chapter_id)
</script>

<template>
  <template v-for="block in chapter.blocks" :key="block.block_id">
    <p v-if="block.type === 'paragraph'" class="report-paragraph">
      {{ block.text }}
      <Citations :document="document" :content="block" @select="(item, trigger) => emit('citation', item, trigger)" />
    </p>
    <div v-else-if="block.type === 'table'" class="table-wrap report-table">
      <table>
        <thead><tr><th v-for="(column, index) in block.columns" :key="index" scope="col">{{ column }}</th></tr></thead>
        <tbody>
          <tr v-for="(row, index) in block.rows" :key="index">
            <td v-for="(cell, cellIndex) in row" :key="cellIndex">
              {{ cell.text }}
              <Citations :document="document" :content="cell" @select="(item, trigger) => emit('citation', item, trigger)" />
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <template v-else-if="block.type === 'chart_ref'">
      <figure v-for="chart in [findChart(block.chart_id)].filter(Boolean)" :key="chart.chart_id" class="chart">
        <figcaption>
          {{ chart.title }}
          <Citations :document="document" :content="{ metric_ids: chart.source_metric_ids }"
            @select="(item, trigger) => emit('citation', item, trigger)" />
        </figcaption>
        <img v-if="!failedImages.has(chart.asset_id)" :src="api.assetUrl(document.report_id, document.version_id, chart.asset_id)"
          :alt="chart.title" loading="lazy" @error="failedImages.add(chart.asset_id)">
        <p v-else class="notice warning">图表图片暂不可用，可查看数据明细。</p>
        <details :open="failedImages.has(chart.asset_id) || undefined">
          <summary>图表数据</summary>
          <div class="table-wrap">
            <table>
              <thead><tr><th>期间</th><th>系列</th><th>数值（{{ chart.unit }}）</th></tr></thead>
              <tbody>
                <tr v-for="(point, index) in chart.data" :key="index">
                  <td>{{ point.label }}</td><td>{{ point.series }}</td>
                  <td>{{ point.value ?? '缺失' }} <Citations :document="document" :content="{ metric_ids: [point.metric_id] }"
                    @select="(item, trigger) => emit('citation', item, trigger)" /></td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
      </figure>
      <p v-if="!findChart(block.chart_id)" class="notice warning">此版本没有记录该图表的数据。</p>
    </template>
  </template>
</template>
