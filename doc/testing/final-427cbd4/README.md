# 终期定版 `427cbd4` 验收证据索引

- 基线版本：`main` 分支 `427cbd4`（PR #51 合并后终期定版）
- 归档日期：2026-12-27
- 配套报告：`doc/testing/G05_系统测试报告_v1.0.md`、`doc/过程材料/G05_过程总结报告_v1.0.md`

## 目录清单

| 路径 | 内容说明 |
| --- | --- |
| `environment.json` | 终版验证时的操作系统、Python、Git 提交与模型配置元数据 |
| `ci/ci_51952259610.json` | 2026-12-26 GitHub Actions 运行 #51952259610 元数据（300/300 自动化测试全部通过） |
| `local_suites.json` | 本机静态检查（Ruff、契约一致性）、248 项后端单测、6 项契约测试及 MySQL 集成测试执行输出 |
| `real-model/final_427cbd4_runs.json` | `427cbd4` 定版上 R01/R02/R03 真实模型运行结果与 N01/N02/N04 非功能实测记录 |
| `exports/R01_final_427cbd4.docx` / `.pdf` | 定版 R01（中国新能源汽车产业分析报告，15 页、3 图、5 表）真实导出成品 |
| `exports/R03_final_427cbd4.docx` / `.pdf` | 定版 R03（中国新能源汽车产业景气报告，2 图、0 告警）真实导出成品 |
| `project_metrics.json` | 仓库全周期 42 个 PR（全部合并）与 9 个 Issue（全部关闭）的结构化统计 |
