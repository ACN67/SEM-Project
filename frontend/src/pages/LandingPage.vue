<template>
  <div class="landing">
    <section class="intro" aria-labelledby="intro-title">
      <div class="intro-inner">
        <div class="intro-copy">
          <h1 id="intro-title">产业研究，<br><em>从这里成篇。</em></h1>
          <p>选择研究方向，追溯数据来源，<br>生成可编辑、可交付的产业报告。</p>
          <a class="start-report" href="#/new">建立报告 <span aria-hidden="true">→</span></a>
        </div>
        <div class="cover-scene" aria-hidden="true">
          <div class="research-cover">
            <div class="cover-text">产业研究<br>分析报告</div>
            <div class="cover-chart"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>
          </div>
          <div class="source-slip"><span class="source-ring"></span><div>来源索引<i></i><i></i></div></div>
        </div>
      </div>
    </section>
    <section class="feature-grid" aria-label="报告工作流程">
      <article><span class="feature-icon types-icon" aria-hidden="true"></span>
        <h2>五类研究报告</h2><p>按研究目的选择产业分析、企业对标、产业景气、招商研判或出海研判。</p></article>
      <article><span class="feature-icon source-icon" aria-hidden="true"></span>
        <h2>生成进度与证据</h2><p>跟踪各章节的生成状态，点击正文引用即可核对原始资料和数据位置。</p></article>
      <article><span class="feature-icon export-icon" aria-hidden="true">↓</span>
        <h2>编辑与导出</h2><p>逐章修改内容，保留历史版本，将通过检查的报告导出为 Word 或 PDF。</p></article>
    </section>
  </div>
</template>

<style scoped>
.landing { color: var(--ink); padding-bottom: 64px; background: var(--canvas); min-height: calc(100vh - 72px); }
.intro { overflow: hidden; background: radial-gradient(ellipse at 78% 38%, #d4e7fa 0%, transparent 48%), linear-gradient(112deg, #f3f7fc, #e6effa 75%, #d8e6f6); }
.intro-inner, .feature-grid { width: min(calc(100% - 64px), 1200px); margin: auto; }
.intro-inner { display: grid; grid-template-columns: 1fr 1fr; align-items: center; min-height: 460px; padding: clamp(44px, 5vw, 74px) 0 80px; }
.intro-copy { position: relative; z-index: 1; }
.intro-copy h1 { font-size: clamp(2.7rem, 4.6vw, 4.8rem); line-height: 1.17; letter-spacing: -.055em; }
.intro-copy em { font-style: normal; color: var(--accent); }
.intro-copy p { line-height: 1.8; margin: 18px 0 24px; color: var(--muted); font-size: 1.08rem; }
.start-report { display: inline-flex; align-items: center; gap: 30px; padding: 12px 20px; color: #fff; background: var(--accent); border-radius: 6px; font-weight: 650; text-decoration: none; }
.start-report:hover { color: #fff; background: var(--accent-strong); }
.cover-scene { width: min(100%, 500px); height: 310px; position: relative; justify-self: center; isolation: isolate; }
.cover-scene::before { content: ''; position: absolute; inset: -12% -10%; background-image: radial-gradient(#789cc455 1px, transparent 1px); background-size: 16px 16px; mask-image: radial-gradient(ellipse, #000 35%, transparent 70%); }
.research-cover { position: absolute; width: 48%; height: 91%; top: 0; left: 25%; overflow: hidden; transform: perspective(850px) rotateY(-16deg) rotateZ(8deg); border-radius: 3px 9px 9px 3px; border-left: 8px solid #15345f; background: linear-gradient(134deg, #143863, #235eab 80%, #386fc4); box-shadow: 3px 3px #dae5f4, 5px 5px #96adca, 8px 7px #e7effa, 10px 9px #9cb4d1, 16px 20px 26px #26487338; }
.cover-text { padding: 22px 12%; color: #f4f8ff; line-height: 1.28; font-size: clamp(21px, 2.2vw, 32px); font-weight: 700; letter-spacing: .08em; }
.cover-chart { position: absolute; inset: 48% 11% 11%; display: flex; align-items: end; gap: 5%; border-bottom: 1px solid #a1c8ef; background: repeating-linear-gradient(to top, transparent 0 24%, #d9e9ff30 24% 25%); }
.cover-chart i { width: 10%; height: 28%; background: #96c3f4; }
.cover-chart i:nth-child(2) { height: 46%; }.cover-chart i:nth-child(3) { height: 39%; }.cover-chart i:nth-child(4) { height: 62%; }.cover-chart i:nth-child(5) { height: 55%; }.cover-chart i:nth-child(6) { height: 76%; }.cover-chart i:last-child { height: 94%; background: #eff8ff; }
.source-slip { position: absolute; bottom: 0; left: 9%; display: flex; align-items: center; gap: 12px; padding: 12px 18px; background: #fff; border: 1px solid #d9e4f3; box-shadow: 0 10px 24px #193c6921; border-radius: 8px; transform: rotate(-5deg); font-size: 12px; font-weight: 650; }
.source-ring { width: 34px; height: 34px; border: 7px solid #a8c8ec; border-top-color: #29568f; border-right-color: #4387d2; border-radius: 50%; }
.source-slip i { display: block; margin-top: 4px; height: 3px; width: 45px; background: #d2dfef; }.source-slip i:last-child { width: 28px; }
.feature-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 18px; position: relative; margin-top: -32px; }
.feature-grid article { background: #fff; border: 1px solid var(--line); padding: 24px; border-radius: 12px; display: grid; grid-template-columns: 36px 1fr; gap: 14px; align-items: center; box-shadow: 0 6px 24px #1d456309; }
.feature-grid h2 { font-size: 1.25rem; }
.feature-grid p { grid-column: 1 / -1; color: var(--muted); line-height: 1.8; }
.feature-icon { width: 36px; height: 36px; border-radius: 9px; background: var(--tint); display: grid; place-items: center; color: #26588d; }
.types-icon::before { content: ''; width: 6px; height: 6px; margin: -8px 0 0 -8px; background: #446da6; box-shadow: 8px 0 #8baed6, 0 8px #8baed6, 8px 8px #446da6; }
.source-icon::before { content: ''; width: 11px; height: 11px; border: 2px solid; border-radius: 50%; }.source-icon { position: relative; }.source-icon::after { content: ''; width: 7px; height: 2px; background: currentColor; position: absolute; transform: rotate(45deg); top: 24px; left: 23px; }
.export-icon { font-size: 22px; font-weight: 700; text-decoration: underline; text-underline-offset: 2px; }
@media (max-width: 720px) {
  .intro-inner, .feature-grid { width: calc(100% - 32px); }
  .intro-inner { min-height: auto; padding: 36px 6px 56px; }
  .cover-scene { height: 210px; }.research-cover { width: 62%; left: 20%; }.cover-text { padding: 15px 12%; }
  .feature-grid { grid-template-columns: 1fr; gap: 10px; margin-top: -20px; }.feature-grid article { padding: 18px; gap: 10px; }
}
@media (max-width: 540px) {
  .intro-inner { grid-template-columns: 1fr; gap: 12px; }
  .cover-scene { width: 244px; height: 178px; justify-self: end; }
  .source-slip { padding: 6px 10px; bottom: -3px; left: 0; }
}
</style>
