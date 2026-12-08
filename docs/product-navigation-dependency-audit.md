# 策略工作台旧功能依赖审计与导航收敛决策

审计基线：main 分支（2026-12-08）
审计范围：截图红圈 11 个入口，以及其路由、页面组件、API 路由、领域模块和持久化边界。

## 1. 产品结论

红圈 11 个入口不是 11 份完全重复功能。真正的问题是：
- 研究能力分散在回测工作台、策略研究中心、历史策略回归、波动规律研究。
- 策略资产、组合版本和选债池分别有不同页面，用户不容易理解“策略定义—组合绑定—选债快照”的关系。
- 策略闭环和策略集监控同时出现旧版共享模拟引擎状态/启停入口，存在重复控制面。
- 新组合运行实例与旧策略集模拟引擎并存，但底层生命周期、账本和执行器不同，不能仅因名称相似就合并数据或删除旧模块。

产品主流程定义为：

`研究发现 → 回测验证 → 策略资产版本 → 组合配置 → 组合选债快照 → 模拟运行实例 → 监控/交易复盘 → 归因迭代`

盘中强势扫描是研究发现的实时入口；波动规律是离线研究工具；历史策略回归是验证工具。它们是流程中的子能力，不应与主流程页面平级抢占导航注意力。

## 2. 11 个入口逐项依赖审计

| 截图入口 | 前端路由/页面 | 后端主要API/模块 | 依赖与数据边界 | 结论 |
|---|---|---|---|---|
| 回测工作台 | `/backtest` · `BacktestView.vue` | `server/routers/backtest.py`：`/api/backtest*`、`/api/strategy/*/run`、融合策略消融/市场状态/成本压力/Walk-forward | `stock_analysis.backtest`、`strategy_fusion`、回测运行记录；包含多种研究与回测实验入口 | **保留为研究验证主入口**。不删除；后续把散落的回归入口逐步迁入实验/验证区 |
| 策略研究中心 | `/strategy-research` · `StrategyResearchCenterView.vue` | `/api/strategy/research/*`（经 `api/strategyResearch.ts`） | 研究实验、报告、比较；独立研究实验模型 | **保留为研究中枢**。与回测工作台分工：研究实验管理 vs 回测执行/详细参数 |
| 策略目录 | `/strategy-center` · `StrategyCatalogView.vue` | `/api/strategy/catalog`、定义/版本/events/audit/evidence/paper-runs | `strategy_catalog.py` 汇总 `strategy_lab`、融合策略和领域策略；跨来源只读发现/版本展示 | **保留但改名“策略资产库”**。不是组合中心的重复页面；目录负责资产发现和版本证据 |
| 策略组合中心 | `/strategy-combinations` · `StrategyCombinationCenterView.vue` | `/api/strategy/combination-center/overview`、`/api/strategy/assets`、`/api/strategy/combinations/*`、risk-review | 领域策略仓库、组合不可变版本、四类策略绑定、生命周期和风险预审 | **保留为组合配置主入口**。后续将选债池结果作为组合详情内的“选债”步骤呈现 |
| 智能选债中心 | `/strategy-selection` · `StrategySelectionCenterView.vue` | `/api/strategy/combinations/{id}/selection-pool*`；同时调用旧 `/api/strategy/fusion/paper/watchlist*` | 新组合独立选债池/快照与旧共享 watchlist 两套模型并存 | **业务能力保留，入口并入组合中心**。在组合详情中展示“选债规则、运行快照、名单和复盘”；旧共享池作为兼容数据源单独标识，不混用计数 |
| 历史策略回归 | `/strategy-regression` · `StrategyRegressionView.vue` | `/api/strategy/fusion/research/compare`、research presets、definitions/versions | 旧融合策略预设对照；和回测工作台融合实验、研究中心实验比较有交叉 | **降为高级研究工具**。保留路由/API；后续把能力迁入研究中心“历史回归”页签，迁移验收前不删 |
| 强势扫描 | `/strength-scan` · `StrengthScanView.vue` | `server/routers/strength_scan.py`：readiness、runs、feedback、evaluate、export | `stock_analysis.strength_scan`；独立扫描批次、候选、反馈表；基于本地完成的15m/5m数据 | **保留为盘中发现入口**。与智能选债不是重复：强势扫描产生研究候选，选债中心按组合规则生成正式10只池 |
| 策略闭环 | `/strategy-loop` · `StrategyLoopView.vue` + `RunInstancesPanel.vue` | `/api/strategy/loop/overview`、`/api/strategy/runs/*`、data audit/backfill、旧paper engine status | 新 `strategy_run_*` 生命周期/独立账本，与旧融合模拟引擎并存；该页同时有数据健康、旧引擎状态和新运行实例 | **保留并定位为运行实例驾驶舱**。旧引擎控制移出此页，避免与旧策略集监控重复启停 |
| 实时模拟 | `/paper-live` · `PaperLiveView.vue` | `/api/strategy/fusion/paper/*`、`/api/strategy/fusion/manual/*` | 旧共享自动模拟账户和手动模拟账户；订单、成交、持仓、事件、日报、watchlist | **保留为模拟交易工作台**。它是账户/订单/持仓操作，不等同于策略运行实例生命周期 |
| 策略实时监控 | `/strategy-monitor` · `StrategySetMonitorView.vue` | `/api/strategy/sets/*`：overview/board/fills/engine/backtest/review/versions | 旧策略集引擎、决策看板、旧账本、回测、复盘归因和版本迭代；使用 `rs_*` 系列表 | **保留为兼容策略集监控**，导航明确标记“策略集模拟监控（兼容）”。在旧账本迁移到新run账本前不可删除 |
| 波动规律 | `/behavior` · `BehaviorView.vue` | `/api/behavior/research/*`、intraday-pattern | `behavior_research.py`、`behavior.py`；候选规律、个券画像和验证证据；不直接生成订单 | **降为高级研究工具**。并入研究中心“规律挖掘”页签规划；不与强势扫描合并，前者是历史统计规律，后者是当日候选扫描 |

## 3. 已确认的重复/冲突点

### 3.1 旧模拟引擎重复启停控制

- `StrategyLoopView.vue` 读取 `/api/strategy/fusion/paper/engine/status`，原先也可调用 start/stop。
- `StrategySetMonitorView.vue` 通过 `startSetsEngine/stopSetsEngine` 控制同一旧策略集引擎。
- 这是同一个全局模拟引擎的两个控制入口，不是两个独立运行实例。

本次已将策略闭环页改为只展示引擎状态，并提供跳转到“策略集模拟监控（兼容）”的管理入口；启停控制统一由策略集监控页管理。

### 3.2 三种运行/模拟概念不可混为一谈

| 概念 | 账本/执行边界 | 当前用途 |
|---|---|---|
| 旧策略集模拟 | `rs_*` 策略集存储与旧策略集引擎 | 旧策略集运行、决策、回测、复盘 |
| 旧融合/手动模拟 | fusion paper/manual 账户和订单接口 | 共享自动模拟账户、手动模拟交易 |
| 新组合运行实例 | `strategy_run_*` 独立账户/订单/成交/事件 | 按组合版本和冻结10只选债快照建立独立运行实例 |

三者的策略版本引用、资金账户、订单和成交数据结构不同。禁止将它们简单合并表、混用盈亏或用一个“运行中”状态代表所有执行器。新运行实例当前仍未达到完整后台自动运行状态，不可因此删除旧模拟引擎。

### 3.3 策略研究能力重叠但尚非同一数据模型

- 回测工作台承担执行回测、融合策略分析、成本压力和样本外验证。
- 策略研究中心承担实验登记、报告和实验比较。
- 历史策略回归是旧融合策略预设的固定对照入口。
- 波动规律研究是规律发现和个券画像。

最终应将后三者作为研究中心的子页签/工具，不应在未迁移API、报告和历史数据之前删除旧页面。

## 4. 本轮导航收敛已实施的变更

1. 研究与验证一级子菜单仅保留：回测与复盘、策略研究与实验、盘中强势扫描。
2. 历史策略回归、波动规律收纳到“更多研究工具”，保留原路由和深链。
3. 策略集旧监控明确命名为“策略集模拟监控（兼容）”，避免用户误以为它就是新组合运行实例监控。
4. 策略闭环页移除旧模拟引擎启停按钮，只展示状态并跳转到统一管理入口。
5. 没有删除任何页面、API、表或后台任务。

## 5. 最终目标信息架构

### 高频交易
- 预警中心
- 图表详情（由代码、信号、订单、成交深链进入；不要求常驻菜单）
- 交易下单
- 持仓同步

### 策略工作台
- **研究与验证**：回测与复盘、策略研究与实验、盘中强势扫描；更多研究工具（历史策略回归、波动规律）
- **策略配置**：组合配置（组合详情内完成策略资产选择和选债池快照）；策略资产库
- **运行与监控**：策略运行闭环（新run实例）；模拟交易（旧手动/共享模拟账户）；策略集模拟监控（兼容）

### 账户与数据 / 系统管理
- 资金持仓、数据审查、系统运维

下一阶段可在完成页面内嵌迁移后，再把策略资产库、选债中心合并进组合配置页；在旧策略集迁移前，继续保留兼容监控入口。

## 6. 删除/隐藏门禁

任何功能只有同时满足以下条件才允许物理删除：
1. 无用户可见入口和深链依赖，或已有等价替代入口并完成迁移。
2. 无前端 API 调用、无后端路由调用、无定时任务/线程/启动钩子依赖。
3. 无活跃账户、订单、成交、运行实例和历史复盘记录依赖。
4. 有迁移脚本、数据对账结果、回滚方案。
5. 对应API契约、数据库迁移、前端构建和浏览器回归全部通过。

本轮只做导航收敛和重复控制入口消除；没有证据支持物理删除旧模块。


## 7. 智能选债中心并入策略组合中心（第二阶段）

本轮前端已完成第一阶段页面整合：

- `StrategyCombinationCenterView.vue` 直接读取当前组合ID和选中组合版本对应的选债策略精确版本。
- 组合详情内显示选债策略名称/ID/版本、目标数量、周期、启用因子数。
- 可展开查看过滤条件、市场状态、启用因子、因子权重和排除条件。
- 在组合详情直接调用现有 `fetchCombinationSelectionPool`、`runCombinationSelectionPool`、`reviewCombinationSelectionRun` API。
- 展示当前选债快照的候选数、排除数、市场状态、规则版本、快照ID、实际名单、评分拆解和入选理由。
- 展示历史快照、名单变化和1/3/5日后续表现复盘。
- 当入选不足10只明确告警，不允许把不足10只的池误认为有效运行池。
- 所有请求按当前组合ID和当前组合版本发起；切换组合/版本会重新加载相应选债池，避免跨组合/跨版本串数据。
- 一级导航删除独立“智能选债”入口，策略组合入口命名为“策略组合与选债”。
- 旧 `/strategy-selection` URL重定向到 `/strategy-combinations`，保留历史书签兼容；原页面源码暂不物理删除。

边界：
- 本轮复用现有选债策略资产和选债池API，没有复制选债算法或新增第二套数据库表。
- 目前组合详情可以查看绑定规则、运行选债、查看名单和复盘；新建/编辑选债规则的完整表单尚未迁入组合中心，仍需下一步整合。
- 旧共享watchlist仍在旧模拟交易体系中使用，不能与新组合独立池混用；旧共享池迁移和退役不属于本轮。
- 尚未运行本机前端构建、后端pytest和浏览器真实联调，不能标记为验收通过。
