# 双 AI 协作开发说明（主干并行）

> 版本：1.0｜日期：2026-12-03｜仓库：laodongAI/stock_analyze  
> 强制约束：所有代码直接在 main；不创建分支、不改写历史、不强推。  
> 本文是协作边界与交接说明，不代表下列功能已全部实现。

## 1. 协作分工

### AI-A（当前主开发者）负责：后端策略领域模型与执行一致性
独占修改范围：
- `stock_analysis/strategy_catalog.py`
- 新增的 `stock_analysis/strategy_domain/**`（如采用该目录）
- `stock_analysis/store.py`（仅策略定义/版本/生命周期相关部分）
- `server/routers/backtest.py`（仅策略中心后端 API）
- 对应后端测试 `tests/test_strategy_*.py`
- 本文档和策略领域设计专题文档

目标：从当前只读聚合目录逐步演进到显式的选股策略、交易策略、组合、不可变版本和生命周期模型；兼容旧 StrategySpec 与 fusion strategy，不破坏既有历史回测/模拟账户引用。先做迁移设计和最小垂直切片，不一次性重写执行引擎。

### AI-B（协作 AI）负责：前端策略中心只读体验
独占修改范围：
- 新增 `frontend/src/views/StrategyCatalogView.vue`
- 新增 `frontend/src/components/strategy-catalog/**`
- 新增专用 API 文件（先检查现有 API service 组织方式；建议 `frontend/src/api/strategyCatalog.ts`，若项目约定不同可采用对应新文件）
- 路由注册文件、侧边栏/导航注册文件（先定位实际文件后修改）
- 前端相关测试（仅新增/修改与该页面直接相关的测试）

AI-B 不得修改 AI-A 独占的任何后端文件、数据库 schema、后端测试、策略运行时或交易执行代码。

## 2. 提供给 AI-B 的文件包

把以下文件/内容提供给另一个 AI。优先让它直接访问仓库 main；若不能访问仓库，再上传这些文件：

**必需设计与验收基线**
1. `docs/convertible-bond-quant-platform-design.md\：产品目标、策略对象、生命周期、信息架构和验收原则。
2. `docs/paper-trading-workbench-acceptance.md`：现有模拟交易能力与验收边界。
3. `docs/paper-trading-workbench-manual-acceptance.md`：真实环境人工验收步骤。
4. `docs/strategy-runtime-unification.md`（若仓库存在）：回测/模拟运行时共享约束。
5. `docs/strategy-validation-ui.md`（若仓库存在）：策略验证相关页面设计。

**必需代码上下文**
6. `stock_analysis/strategy_catalog.py`：当前策略目录 API 的数据结构和能力边界（只读、contract_version=1、writable=false）。
7. `server/routers/backtest.py`：确认 GET /api/strategy/catalog 的实际路由前缀与响应包装。
8. `frontend/src/views/BacktestView.vue`：理解现有回测页职责；不要把它复制成策略中心。
9. `frontend/src/views/StrategyLoopView.vue`：理解现有策略闭环页面，识别可复用内容和重复入口。
10. 前端路由文件、导航/菜单配置、API service 示例、全局样式/组件规范。
11. 对应前端 package.json、测试配置与现有页面测试样例。

**不要把整个数据库、行情缓存、用户凭据、.env、私钥或生产数据发给协作 AI。** 代码包应来自当前 main 最新版本；不要只给旧截图或过期代码副本。

## 3. 可直接交给 AI-B 的任务提示词

你是本项目的高级 Vue3/TypeScript 前端工程师。你正在参与 `laodongAI/stock_analyze` 可转债量化系统开发。请严格遵守以下要求：

### 项目目标
实现一个独立、清晰、可用的「策略中心」前端入口，让用户能够浏览和理解系统中的策略资产。策略中心与策略研究/回测/实时模拟交易职责分离：
- 策略中心：查看策略类型、来源、参数、版本、生命周期和能力边界。
- 策略研究/回测：运行实验、比较结果、验证样本外表现。
- 实时模拟：运行实例、账户、持仓、订单、成交与风险。

### 当前后端契约
当前主干提供只读接口：
- `GET /api/strategy/catalog`
- 可选查询参数：`category=research` 或 `category=fusion`
- 响应顶层字段：`items`、`total`、`categories`、`contract_version`、`writable`、`note`
- 每个 item 可能包含：`strategy_id`、`version`、`strategy_type`、`category`、`name`、`description`、`timeframe`、`parameters`、`config`、`execution`、`lifecycle_status`、`immutable`、`source`、`capabilities` 等字段。
- research 来源和 fusion 来源字段并不完全相同；必须按可选字段安全渲染。
- `writable=false`：当前目录只读。不要展示可用的编辑、删除、审批、启动、停止按钮；不要伪造写入成功。
- capability 为 false 时，不得显示可执行入口。不要将 event study 策略误标成交易策略。
- 当前接口只保证 contract_version=1；代码需容忍新增可选字段，不得自行假设后端已完成统一领域模型。

### 开发任务
1. 先检查 main 最新代码、路由、导航、API service、组件规范、现有页面和测试。确认实际文件路径后再动手。
2. 新建独立策略中心页面，不要把所有逻辑堆到一个超长 Vue 文件。拆分为策略筛选/分类、策略列表或卡片、策略详情/参数展示等职责明确的组件。
3. 至少支持：
   - 全部 / 研究策略 / 融合策略筛选；
   - 按名称或 ID 搜索；
   - 策略类型、周期、来源、版本、生命周期状态展示；
   - 能力标签（回测、事件研究、模拟），必须忠实反映后端 capabilities；
   - 参数/配置详情折叠展示，敏感或复杂 JSON 需要可读格式；
   - 加载、空数据、请求失败、数据过期/刷新状态；
   - 只读状态明确展示。
4. 视觉上与当前系统保持一致，信息密度合理，避免堆叠无意义卡片。优先表格/列表 + 右侧或弹层详情；小屏应可用。
5. 所有 API 请求走项目既有 service 层；不得在 Vue 页面散落 fetch/axios。
6. TypeScript 类型明确；对可选字段、空数组、异常响应做健壮处理；不要使用 any 逃避类型设计。
7. 页面容器负责数据加载与筛选状态；子组件只负责展示/交互，不复制业务数据和 API 请求。
8. 路由和导航只增加一个清晰的「策略中心」入口；不要删除或重命名现有「策略研究」「回测」「模拟交易」入口，避免破坏旧链接。
9. 为新 API service 和页面关键行为增加测试；运行前端 typecheck、lint（若项目有）、相关测试和 production build。
10. 检查桌面端常见分辨率，不允许出现横向溢出、遮挡或关键字段截断不可查看。

### 文件冲突与协作规则
- 你只拥有本说明「AI-B 独占修改范围」中的前端文件。禁止修改 `stock_analysis/**`、`server/**`、后端 `tests/**`、数据库迁移和策略运行时。
- 不要修改 AI-A 正在处理的后端 API 契约。若发现契约缺字段或不合理，先写出问题和建议，不要自行改后端。
- 开发前先同步 main 最新提交；提交前再次同步并检查工作区。若 AI-A 的提交已经进入 main，必须基于最新 main 继续。
- 不要覆盖其他开发者未提交的工作，不要 reset、rebase 改写共享主干历史或 force push。
- 所有提交直接进入 main；每次提交只包含自己负责的文件。若 GitHub/本地工具因 main HEAD 前进导致提交冲突，先拉取最新 main，再重新应用自己的非重叠文件改动。
- 不要创建分支或 PR；不要修改锁文件，除非确实新增依赖且解释必要性。原则上不新增依赖。
- 不要宣称完成了无法实际执行的浏览器/Windows验收。

### 交付格式
完成后给出：
1. 修改文件清单及每个文件的职责；
2. 页面入口路径和用户操作流程；
3. API 实际请求/响应示例（不得伪造）；
4. 测试命令、测试结果、CI 链接或 run ID；
5. 未完成项、已知问题和需要 AI-A 处理的后端契约建议；
6. main 上的提交 SHA。
先给出简短实施计划，再开始开发；除非遇到会改变业务契约的阻塞，不要反复向用户提问。

### 明确禁止
- 不要实现策略编辑/审批/启停等后端尚不支持的假交互。
- 不要在前端硬编码一份策略列表作为真实数据；请求失败时只能显示错误/重试。
- 不要把当前只读策略目录描述成完整策略生命周期管理。
- 不要顺手重构 BacktestView、StrategyLoopView 或全局状态管理；超出任务范围的建议单独列出。
- 不得修改 AI-A 的文件所有权范围。

## 4. 双方共享规则

1. main 是唯一集成分支；所有代码直接提交 main。
2. 每个 AI 开始工作前读取本文件和最新 main；不得依赖旧聊天摘要作为代码事实。
3. 每个任务必须有需求、实现、测试、提交 SHA 和 CI 证据。
4. 文件所有权优先于“谁先改到”：发生范围冲突时立即停止重叠修改，向另一方同步。
5. API 契约变更必须先在文档中说明并由双方确认；AI-B 不得擅自假设。
6. 后端 CI 与前端 CI分别记录；整体完成必须等全部必需门禁通过。
7. 对无法验证的运行环境、行情、浏览器行为明确标注“待真实环境验收”。

## 5. 本轮状态
- 已完成：统一策略目录只读适配层及 `GET /api/strategy/catalog`；前端 typecheck/build 已通过。
- 进行中：对应后端测试 CI 尚未全部结束（以最新 GitHub Actions 结果为准）。
- 未完成：权威策略定义/版本/组合/生命周期模型；策略中心完整 UI；策略执行核心统一；Windows 实盘模拟长时间验收。
