# 产业研究工作台前端

Vue 3 单页应用。应用入口和构建配置在 `frontend/src/`，契约检查与浏览器联调在 `frontend/tests/`。

## 启动与构建

从仓库根目录执行。需要 Node.js 20.19+ 或 22.12+。

```sh
npm --prefix frontend/src ci
npm --prefix frontend/src run dev
npm --prefix frontend/src run build
```

开发与本地预览默认将同源的 `/api/v1` 转发到 `http://127.0.0.1:8000`。后端端口不同时，在 `frontend/src/.env.local` 设置 `SEM_API_TARGET`，例如 `SEM_API_TARGET=http://127.0.0.1:18431`。启动命令中设置的同名环境变量优先。生产部署静态服务指向 `frontend/src/dist/`，同源转发 `/api/v1`。页面使用散列路由，部署时可通过 Vite 的 `--base` 设置静态资源子路径。

## 模块交接

| 界面 | 使用的后端契约 |
| --- | --- |
| 报告列表、历史版本 | 分页报告摘要、报告详情、版本索引。以 `current_version_id` 定位最新快照。 |
| 新建报告 | 模板列表和模板详情。使用已部署模板的 `input_schema`，按报告类型构建请求。接收 422 字段错误和 202 任务受理结果。 |
| 任务详情 | 每 3 秒查询任务，显示已通过的章节数、阶段、费用和最近更新时间。章节预览接受 `content: null`。支持取消和可恢复失败重试。 |
| 预览 | 以版本快照的 `outline` 和 `blocks` 渲染正文。引用来自证据和指标的关联。图表用报告、版本和资源 ID 请求 PNG。 |
| 编辑和重写 | 保存发送整章 `blocks` 和 `base_version_id`。成功后读取新快照。遇到 409 保留草稿，提供最新版本入口。下游更新与本章重写分别提交任务。 |
| 导出与下载 | 依据当前查看快照的 `exportable` 启用导出。按该版本分别请求 Word 和 PDF，等待 `READY` 后下载并显示服务端校验值。 |

HTTP 以 [OpenAPI](../../shared/contracts/schema/openapi.json) 为准。前端仅使用契约中的报告、模板、任务、资源及导出接口。局部保存允许修改段落与表格文本，允许增删段落，并保留已有块的引用和图表标识。证据定位来自快照，打开原文使用可用的 HTTP 或 HTTPS 来源地址。

## 验证与模拟演示

```sh
npm --prefix frontend/src test
cd frontend/src
npx playwright install chromium
npm run test:e2e
```

浏览器测试启动临时模拟 API 和前端，覆盖五类表单送审、章节轮询与预览、失败重试和取消、证据定位、并发编辑冲突、过期章重写、历史版本及两种格式的下载。

人工演示时，在仓库根目录分别运行 `npm --prefix frontend/src run demo` 和 `npm --prefix frontend/src run dev`，打开开发服务器显示的地址。模拟 API 基于共享契约样例，包含一份已有报告、模拟任务转换和下载占位数据。Word/PDF 下载占位数据仅用于验证接口传输，真实文件内容和排版由后端导出模块联调验收。

## 持续集成

GitHub Actions 的独立 `frontend` 任务使用 Node.js 22.14.0，通过 `npm ci` 安装锁定依赖，运行前端单元/契约测试和生产构建，再安装 Chromium 及系统依赖，执行模拟 API 浏览器集成测试。后端检查由原有 `tests` 任务执行；合并前两项均需通过。

浏览器测试默认使用本机 18482 端口；该端口被占用时，可通过进程环境变量 `SEM_E2E_PORT` 指定空闲端口。测试明确使用模拟 API，不代表真实模型、章节保存/重写后端和 PDF 转换器已完成联调。
