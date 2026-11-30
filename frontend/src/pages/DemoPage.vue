<template>
  <section class="demo-page">
    <div class="hero">
      <div><h1>报告演示</h1><p>以新能源汽车销量为例，体验如何从章节结论查看原始数据。以下为演示数据。</p></div>
      <a href="#/new" class="button primary">建立报告</a>
    </div>
    <article class="panel">
      <div class="panel-heading"><h2>新能源汽车产业分析</h2><p>示例章节 · 市场规模</p></div>
      <div class="panel-body">
        <p>示例企业的新能源汽车销量从上期的 100 辆增至本期的 120 辆，同比增长 20%。</p>
        <details>
          <summary>查看本段数据来源</summary>
          <p>来源文件《演示销量表》 · 工作表「销量」</p>
          <table>
            <thead><tr><th scope="col">统计期间</th><th scope="col">销量</th><th scope="col">来源位置</th></tr></thead>
            <tbody><tr><td>上年同期</td><td>100 辆</td><td>B2</td></tr><tr><td>本期</td><td>120 辆</td><td>B3</td></tr></tbody>
          </table>
        </details>
      </div>
    </article>
  </section>
</template>

<style scoped>
.demo-page { max-width: 920px; margin: auto; }
.demo-page details { border-top: 1px solid var(--line); margin-top: 18px; padding-top: 16px; }
.demo-page summary { color: var(--accent); }
.demo-page details p { color: var(--muted); margin: 14px 0 10px; }
</style>
