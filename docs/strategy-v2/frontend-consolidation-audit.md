# 策略模块前端重复界面与 V1 遗留界面审计

> 审计基线：main，2026-12-23。本文是代码阅读审计与重构规格，不代表已删除页面或完成前端验收。

## 1. 结论摘要

当前策略前端不是单一工作台，而是 V1 回测/融合策略、V2 策略资产、V2 运行与复盘、旧 Fusion Paper、策略研究/回归/监控等多套入口并存。主要问题不是简单的视觉重复，而是**同一业务对象有多个编辑入口、多个执行引擎和多个状态来源**。

本轮审查确认：

- `/backtest` → `BacktestView.vue` 同时承载单券 V1 回测、V1 组合回测、日内回测、旧策略实验、融合策略配置与回测等多个模式；页面脚本直接调用 `/api/backtest`、`/api/backtest_portfolio`、`/api/backtest_daytrade`、`/api/strategy/run`、`/api/backtest/intraday-combo/*` 和 `/api/strategy/fusion/*` 等旧接口。
- `/strategy-runtime` → `StrategyV2WorkbenchView.vue` 是 V2 运行入口，负责策略套餐选择、风险预审、审批、不可变快照、单券历史预检、异步回测、报告和复盘；页面已明确 V2 Runner 仍为单券模式。
- `/strategy-assets` → `StrategyAssetManagementView.vue` 是 V2 资产编辑入口，管理基础元素、四类策略资产和策略套餐，并提供 V1 迁移及策略数据文件扫描/导入能力。策略内容应以数据库中的不可变版本为准。
- `/paper-live` → `PaperLiveView.vue` 仍是旧 Fusion Paper + 手动 Paper 混合工作台，数据源主要为 `/api/strategy/fusion/paper/*` 和 `/api/strategy/fusion/manual/*`；它不能与 V2 Backtest Runner 或 V2 Paper 生命周期视为同一个执行引擎。
- 路由中已有多个兼容别名：`/strategy-v2` 重定向到 `/strategy-runtime`，`/strategy-center` 和 `/strategy-combinations` 重定向到 `/strategy-assets`，`/strategy-selection` 也重定向到资产管理。这些应继续保留为 URL 兼容重定向，但不应继续作为独立导航入口。

## 2. 当前页面/路由职责盘点

| 路由 | 页面 | 当前职责 | 审计判断 |
|---|---|---|---|
| `/backtest` | `BacktestView.vue` | V1 单券/组合/日内/融合/实验回测等多模式 | V1 历史兼容主页面，功能混杂；目标是退役交互式 V1 策略编辑/执行入口，不应立即删除历史报告读取能力 |
| `/strategy-runtime` | `StrategyV2WorkbenchView.vue` | V2 套餐预审、审批、快照、单券回测、报告复盘 | 保留为唯一正式 V2 运行入口；后续扩展固定池组合流程 |
| `/strategy-assets` | `StrategyAssetManagementView.vue` | V2 节点/特征/基础元素/策略资产/套餐、V1 导入 | 保留为唯一策略定义与版本管理入口 |
| `/paper-live` | `PaperLiveView.vue` | Fusion 自动 Paper、手动 Paper、持仓订单、风控和复盘 | 当前属于旧 Paper 工作台；在 V2 Worker/账本恢复验收前不得直接删除或冒充 V2 |
| `/strategy-research` | `StrategyResearchCenterView.vue` | 策略研究 | 待逐组件核对其与资产管理/回测复盘的功能重叠，规划并入研究区 |
| `/strategy-regression` | `StrategyRegressionView.vue` | 历史策略回归 | 保留必要回归证据；目标并入运行与复盘中的版本回归页签 |
| `/strategy-monitor` | `StrategySetMonitorView.vue` | 策略实时监控 | 与 Paper 扫描、信号、订单监控存在潜在重叠，需按 API 数据源区分后并入 Paper 观察面板 |
| `/strategy-loop` | `StrategyLoopView.vue` | 策略闭环 | 与 Paper/复盘有流程重叠，需逐项确认其独有审批/审计能力，不应先删 |
| `/strength-scan` | `StrengthScanView.vue` | 强势扫描 | 属于行情/选债研究能力，确认是否应作为策略资产/候选池子页面板，而不是独立策略定义入口 |
| `/behavior` | `BehaviorView.vue` | 波动规律研究 | 保留研究能力，避免与正式策略版本管理混为一体 |

## 3. 重复界面和数据源冲突

### 3.1 策略定义入口重复

- V1 Backtest 页面仍包含融合策略维度、权重、必选条件、退出条件、执行参数的构建/保存/载入逻辑。
- V2 Strategy Asset Management 页面又提供节点表达式、基础元素、选债/买入/卖出/风控四类策略资产和策略套餐编辑。
- 这会让用户无法判断哪一个定义是正式策略、哪个版本进入回测、哪个数据会被 Paper 使用。

**目标：** 所有正式策略定义只允许在 Strategy Asset Management 创建和发布；运行页面只选择已冻结套餐；Paper 只能绑定已批准版本。V1 融合策略编辑器在完成数据迁移和引用核对后改为只读归档，不再允许新建/编辑/发布。

### 3.2 回测入口重复

- V1 Backtest 页面提供多个不同接口和不同引擎语义，单券、组合和日内结果的风险/成交/账本契约不统一。
- V2 Workbench 使用冻结套餐快照、服务端预检、异步任务、Run/Report/Evidence API。
- V2 当前仍为单券模式；不能为了“统一 UI”把 V1 组合回测伪装成 V2 多券回测。

**目标：** 正式回测入口收敛到 V2 Workbench。V1 历史回测可以只读查看旧报告，并明确显示 V1/旧引擎、数据口径和不可与 V2 报告直接比较。V2 固定池多券入口必须等组合账本门禁通过后再显示。

### 3.3 Paper 执行入口重复

- PaperLiveView 把旧 Fusion 自动模拟和手动模拟合并在一个页面，且混用不同账户/订单 API。
- V2 Paper 生命周期仍需补齐 Worker lease、checkpoint、数据同步恢复、账本对账和扫描回执。

**目标：** Paper 页面只呈现一个明确的 V2 执行状态主线：Worker → 行情/数据质量 → 扫描回执 → 决策 → 风控 → 订单 → 成交 → 冻结资金/FIFO 账本 → 复盘。旧 Fusion/Manual Paper 在迁移前保留为隔离的只读历史/兼容区，不得与 V2 账户混账。

## 4. 目标导航与页面边界

正式策略模块建议收敛为三个一级入口：

1. **策略资产**（现 `/strategy-assets`）：节点/特征、基础元素、四类策略资产、策略套餐、版本、数据文件导入与迁移审计。
2. **运行与复盘**（现 `/strategy-runtime`）：回测配置、策略快照、单券/组合标的池、数据预检、运行任务、报告、决策证据、归因和版本回归。
3. **Paper 交易**（现 `/paper-live`，待 V2 生命周期验收后切换为 V2 主视图）：运行健康、扫描回执、信号、风控、订单/成交、资金冻结、FIFO、断点恢复与复盘。

以下路由保留重定向或研究子入口，不作为重复的策略编辑/运行入口：`/strategy-v2`、`/strategy-center`、`/strategy-combinations`、`/strategy-selection`。策略研究、波动规律、强势扫描可作为“研究”子区，策略回归并入运行与复盘。

## 5. 删除 V1 页面前必须满足的门禁

不得按文件名含 V1 或页面看起来旧就直接删除。逐项完成：

1. 全仓列出前端 route、组件 import、菜单/按钮跳转、deep link、外部书签和测试引用。
2. 对 `BacktestView.vue` 的每个 mode 建立功能清单：请求 URL、请求 DTO、响应 DTO、后端 Router/Service、持久化表、历史报告读取路径。
3. 对 Fusion Paper 和 Manual Paper 分别建立账户、订单、Fill、资金冻结、FIFO、策略版本和复盘 lineage 清单。
4. 证明正式策略资产、迁移清单、历史版本和历史回测证据已完整导入/归档；无法迁移的数据必须有可检索只读入口。
5. 确认没有仍依赖 V1 API 的正式 Paper Worker、定时任务、外部调用或其他前端页面。
6. 将旧路由先隐藏在导航并显示“历史兼容/只读”，保留重定向和只读查询；完成用户本机 Windows 冒烟后再删除无调用组件。
7. 不允许在同一阶段同时删除旧接口、旧表、旧组件和旧报告读取路径；拆成独立可回滚提交。

## 6. 推荐实施任务

| ID | 优先级 | 任务 | 完成标准 |
|---|---|---|---|
| FE-01 | P0 | 建立完整前端策略路由/菜单/组件/API 依赖清单 | 每个页面都有职责、API、状态来源、替代页面和保留/退役结论 |
| FE-02 | P0 | 统一正式策略定义入口 | V1 融合编辑器禁用新建/编辑；正式定义只从 DB-backed V2 资产与版本读取 |
| FE-03 | P0 | 统一回测入口和版本标识 | V2 Workbench 为正式运行入口；V1 历史页面明确标识并只读；单券/组合模式按后端能力显示 |
| FE-04 | P1 | 合并策略研究、监控、闭环和回归的重复面板 | 各自独有 API/审计能力保留，重复 KPI/列表/操作只有一个主入口 |
| FE-05 | P1 | Paper 页面信息架构重构 | V2 生命周期为唯一正式主视图；旧 Fusion/Manual 只读隔离，账本不混用 |
| FE-06 | P1 | 统一 API client、DTO、加载/错误/空状态和权限门禁 | 页面不自行拼装冲突的 API 状态；错误 fail-closed；无“假运行”状态 |
| FE-07 | P2 | 清理 V1 专属组件、样式、类型和未引用路由 | 依赖搜索证明无引用；历史只读能力可访问；Windows build 与冒烟通过 |

## 7. 具体代码观察与后续检查点

- `frontend/src/router/index.ts` 明确同时注册 V1 `/backtest` 和 V2 `/strategy-runtime`，并存在多个兼容 redirect。
- `BacktestView.vue` script 仍声明 `Mode = "single" | "portfolio" | "daytrade" | "combo" | "lab" | "fusion" | "oversold" | "macd"`，并保留 V1/旧融合策略的请求与配置逻辑；这是一项高优先级拆分对象。
- `StrategyV2WorkbenchView.vue` 已把策略套餐创建/编辑交回资产管理页，但只支持单个 `preflightCode`/单个 `code`；UI 已正确提示 V2 单券限制。
- `StrategyAssetManagementView.vue` 已承担正式 V2 资产定义和 V1 数据文件迁移，不能再把相同策略定义复制到其他页面。
- `PaperLiveView.vue` 同时持有自动 Paper 和手动 Paper 的多组 API/状态，组件体量和职责需要拆分；但其手动委托和历史数据能力在替代方案验收前不能丢失。
- 路由中的别名可保留为 redirect，避免历史书签失效；真正需要收敛的是导航入口和页面内部重复功能。

## 8. 当前边界

本审计不授权删除 V1 页面、API、数据库表或历史记录。先完成 FE-01 依赖盘点与替代映射；后续按 FE-02 到 FE-07 分批实施。当前优先级仍是后端 V2 Runner 阶段 1/2 的正确性，前端只做审计、任务拆解和低风险去重，不提前开放尚未验收的组合回测。
