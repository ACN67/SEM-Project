# 新能源汽车五类报告终期全链路实测证据（2026-12-28）

本目录归档 2026-12-28 在完成 `R02` 别名映射、五类业务查询词构造、数值近似与表头校验加固、带错因自纠重试以及合肥 3 份官方权威资料补库（`READY` 资料共 58 份）后，使用真实 MySQL + Chroma + DeepSeek API（`deepseek-flash`，`reasoning_effort=high`）通过前端界面执行五类新能源汽车报告全链路实测的最终导出成品与运行汇总。

## 实测汇总（5 / 5 全部成功导出）

| 编号 | 报告类型 | 关键业务参数（统一 `as_of=2025-06-30`） | 状态 | 章节通过 | PDF 页数 | 耗时 | 导出文件 |
| --- | --- | --- | --- | --- | ---: | ---: | --- |
| E01 | 产业分析 | 中国 / 2022–2024 / 关注：出口增长、动力电池产业链 | `COMPLETED_WITH_WARNINGS` | 8 / 8 | 16 页 | 324.2 s | `exports/E01_industry_analysis.pdf` |
| E02 | 企业对标 | 中国 / 2023–2024 / 企业：比亚迪、上汽集团（中文直填） | `COMPLETED` | 8 / 8 | 12 页 | 398.3 s | `exports/E02_enterprise_comparison.pdf` |
| E03 | 产业景气 | 中国 / 2023–2024 / 指标：`sales` / 粒度：`quarter` | `COMPLETED` | 6 / 6 | 11 页 | 287.6 s | `exports/E03_industry_prosperity.pdf` |
| E04 | 招商研判 | 合肥 / 2022–2025 / 环节：动力电池与整车配套 | `COMPLETED` | 6 / 6 | 12 页 | 247.9 s | `exports/E04_investment_attraction.pdf` |
| E05 | 出海研判 | 中国→欧洲 / 2023–2024 / 产品：纯电动乘用车 | `COMPLETED_WITH_WARNINGS` | 6 / 6 | 11 页 | 168.6 s | `exports/E05_overseas_assessment.pdf` |

- 全部 5 份报告共 113 / 113 个正文段落带溯源引用（100%），后台黑话 0 次，质量阻断 0 个。
- 合计 38 次真实 DeepSeek API 调用（780,726 prompt tokens + 435,885 completion tokens），真实人民币花费约 ¥1.46 – ¥2.87 元。
- 原始结构化运行记录见 `nev_5types_r2_results.json`。
