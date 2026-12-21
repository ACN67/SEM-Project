# SEM-Project · 产业智能报告自动生成系统

软件工程管理课程 G05 小组项目。用户选择报告类型、产业、地区和期间后，系统自动从预建权威知识库检索证据与结构化指标，按章节组织分析、绘制图表、执行数值一致性与溯源校验，并导出带页码/来源标注的 Word、PDF 报告。

**当前状态**：系统核心开发已完成，进入**联调、测试与终期演示准备阶段**。仓库内置 5 大产业（新能源汽车、光伏与储能、半导体、人工智能、低空经济）共 **53 份一手权威资料包**（`data/knowledge_seed/`，含全行业研发投入对比与行业规模指标），组员拉取仓库后可快速在本地还原完整系统并体验或提交 Issue。

---

## 核心功能一览

- **五类产业报告全流程**：产业分析、企业对标、行业景气度、招商引资、出海评估（支持一键填入示例、实时章节进度、单章编辑与依赖重写、不可变版本管理）。
- **强证据溯源与质量门禁**：所有正文结论与表格数值均绑定冻结的 `document_version_id` 与定位符；缺失必需证据时明确提示缺口而不编造。
- **图表与出版级排版导出**：支持折线图与分组柱状图（带无遮挡数据标签、零基线、负值高亮与 `图 1` 编号）、摘要卡片、自适应防跨页表格，一键导出 `.docx` 与 `.pdf`。
- **管理员知识库与模型配置后台（`#/admin/kb`）**：
  - **资料库与入库**：支持本地上传 PDF/DOCX/CSV/XLSX、AI/规则元信息预填、单文档行业/地区标签、权威链接快照抓取（含 SSRF 防护）。
  - **巡检待审池 & 可信源白名单**：支持权威域名白名单管理、RSS/专题巡检及人工一键批准入库/忽略。
  - **模型与 API 配置**：管理员可在网页中热配置 OpenAI 兼容 API 地址、脱敏 API Key、模型名称与思考强度（`low / medium / high`），支持一键测试连接，保存后写入受忽略的 `runtime/model_config.json` 并立即生效（普通用户端不暴露密钥与档位设置）。

---

## 组员快速上手指南

### 环境准备
- Python `3.11+`、Node.js `20+`
- （完整模式需要）MySQL `8.0+`、LibreOffice（用于 Word 转 PDF）

```powershell
git clone https://github.com/ACN67/SEM-Project.git
cd SEM-Project
```

### 方式一：零配置演示模式（1 分钟看完整界面与流程）
无需数据库和 API Key，使用内存存储 + 预置样例 + 固定应答 Writer：

```powershell
# 1. 准备 Python 环境并启动后端（端口 8000）
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/tests/contract/requirements.txt -r backend/tests/unit/requirements.txt
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --port 8000

# 2. 新开终端启动前端（端口 5173）
cd frontend/src
npm ci
npm run dev
```
浏览器打开 `http://127.0.0.1:5173`，即可体验新建报告、查看进度、阅读与导出。

---

### 方式二：完整真实模式（MySQL + 53 份权威知识库 + 真实大模型）

#### 第 1 步：安装知识库解析依赖并配置 `.env`
```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/tests/contract/requirements.txt -r backend/tests/unit/requirements.txt -r backend/app/knowledge/requirements.txt
copy .env.example .env
```
编辑 `.env`（已被 `.gitignore` 忽略，**切勿提交到仓库**），至少填写：
- `DATABASE_URL=mysql://用户名:密码@127.0.0.1:3306/sem_project`（先在 MySQL 创建空库 `CREATE DATABASE sem_project CHARACTER SET utf8mb4;`；密码含 `@` 等特殊字符请 URL 编码，例如 `%40`）
- `ADMIN_CREDENTIAL=你自定义的管理员密码`（用于登录 `#/admin/kb`）
- `MODEL_BASE_URL` / `MODEL_NAME` / `MODEL_API_KEY`（也可留空，启动后在管理后台网页填写）
- `LIBREOFFICE_BIN`（如 `C:/Program Files/LibreOffice/program/soffice.exe`，留空会自动搜索常见路径）

#### 第 2 步：一键建表并灌入 53 份五大产业权威知识库
```powershell
.\.venv\Scripts\python.exe scripts/seed_knowledge_base.py --migrate
```
> 首次运行会自动下载中文向量模型 `BAAI/bge-small-zh-v1.5` 并解析入库（约 1–2 分钟）；后续离线环境可加 `--offline-hf` 参数复用本地缓存。完成后本机库即拥有 53 份 `READY` 资料、13 个可信源白名单及 2 条待审池演示链接。

#### 第 3 步：启动前后端并配置/测试模型
```powershell
# 终端 1：启动后端（加载 .env）
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:create_app --factory --env-file .env --port 8000

# 终端 2：启动前端
cd frontend/src
npm ci
npm run dev
```
打开 `http://127.0.0.1:5173`：
- 普通使用：点顶部「新建报告」→ 可点「填入示例」→ 提交生成 → 在线阅读并导出 Word / PDF。
- 管理员调试：点顶部「知识库管理」（`#/admin/kb`）→ 用 `.env` 中的 `ADMIN_CREDENTIAL` 登录 → 在「模型与 API 配置」Tab 填写或修改 API 地址、Key、模型名与思考强度，点「测试连接」验证通过后保存即可立即生效。

### 调试常见提示
- **离线复用向量模型**：下载过 `BAAI/bge-small-zh-v1.5` 后，启动后端前设置 `$env:HF_HUB_OFFLINE="1"` 可秒级加载本地缓存。
- **本机代理与链接抓取**：如果开启了 TUN 虚拟网卡代理（域名解析到 `198.18.x.x`），后端 SSRF 防护会拦截外链抓取；演示「权威链接快照入库」时请关闭 TUN 走直连，或勾选「摘要快照兜底」。
- **发现问题**：欢迎在 GitHub 提 Issue，注明复现步骤、报告类型/参数、控制台或后端报错信息。

---

## 开发、测试与仓库参考

### 自动化验证命令
```powershell
# 契约一致性与契约测试
.\.venv\Scripts\python.exe scripts/export_contracts.py --check
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests/contract -v

# 后端单元测试与静态检查
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests/unit -v
.\.venv\Scripts\python.exe -m ruff check --select E9,F63,F7,F82 backend scripts

# 前端单元测试、生产构建与 Playwright 端到端测试
cd frontend/src
npm test
npm run build
npm run test:e2e
```
推送 PR 后 GitHub Actions（[.github/workflows/ci.yml](.github/workflows/ci.yml)）会自动执行上述检查及 MySQL 8.0 集成测试。

### 模块分工与主要目录

| 负责人 | 工作目录 | 主要职责 |
|---|---|---|
| 常珂舒 | `templates/`、`backend/app/templates/`、`backend/app/export/` | 五类内容模板、Word/PDF 排版与版本化导出、接口评审与最终集成 |
| 王凯乐 | `backend/app/knowledge/`、`data/knowledge_seed/` | 资料导入、单文档标签、冻结检索、结构化指标与管理员知识库服务 |
| 潘永健 | `backend/app/generation/` | 大纲与章节生成、带来源综合章节及局部重写 |
| 陈易 | `backend/app/quality/` | 确定性指标计算、图表渲染与章节/全文质量门禁 |
| 叶泽晨 | `backend/app/api/`、`backend/app/database/`、`backend/app/orchestration/`、`backend/migrations/` | HTTP 接口、任务调度与并发控制、MySQL 持久化与恢复 |
| 廖晨皓 | `frontend/src/`、`frontend/tests/` | 五类报告表单、任务进度、在线阅读/编辑、导出及管理后台界面 |

### 项目文档索引
- 现行核心文档：[项目计划书 v1.0](doc/项目文档/项目计划书%20v1.0.md) · [软件需求规格书 v1.0](doc/项目文档/软件需求规格书%20v1.0.md) · [设计文档 v1.2](doc/项目文档/设计文档%20v1.2.md) · [接口规范 v1.0](doc/contracts/接口规范%20v1.0.md)
- 契约与测试归档：[shared/contracts/](shared/contracts/) · [doc/testing/](doc/testing/) · [doc/项目文档/](doc/项目文档/)
