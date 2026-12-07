# 策略组合中心交互与API契约 v2

## 页面职责

- 路由：`/#/strategy-combinations`
- 策略目录：浏览策略资产、来源、参数和历史版本。
- 策略组合中心：固定绑定四类策略版本，管理组合版本、生命周期、证据与模拟账户实例。
- 策略研究/回测：后续为组合版本产生可追溯的回测报告。
- 模拟运行：后续把已批准组合版本绑定到独立模拟账户和交易账本。

## 四类策略固定引用

| kind | 职责 |
|---|---|
| selection | 选债、过滤、评分、排序和监控池 |
| buy | 买入信号、确认条件、分批建仓 |
| sell | 止损、止盈、利润保护和退出 |
| risk | 单笔风险、仓位、组合回撤和异常保护 |

前端选择值采用 `strategy_id@version`。不允许只保存策略名称或动态 latest。

## 组合数据契约

- `strategy_id`、`name`、`description`
- `refs.selection/buy/sell/risk`：各包含 `strategy_id`、`version`
- `account.initial_cash`
- `account.max_single_position_pct`
- `account.max_total_exposure_pct`
- `account.max_trade_loss_pct`：必须大于0且不超过2%
- `account.max_drawdown_pct`
- `version`、`parent_version`、`digest`、`lifecycle`

## 已接通的真实 API

- GET `/api/strategy/combination-center/overview`
- GET `/api/strategy/assets?kind=selection|buy|sell|risk`
- POST `/api/strategy/assets`
- POST `/api/strategy/assets/import-legacy`：幂等导入六套 rs_* 预设为24项类型化资产，不自动审批或启用模拟
- POST `/api/strategy/combinations`
- POST `/api/strategy/combinations/{id}/versions`
- POST `/api/strategy/combinations/{id}/versions/{version}/lifecycle`
- GET `/api/strategy/combinations/{id}/versions/{version}/audit`
- POST `/api/strategy/combinations/{id}/versions/{version}/risk-review`
- GET `/api/strategy/definitions/{id}/versions`
- GET `/api/strategy/definitions/{id}/versions/{version}/events`
- GET `/api/strategy/definitions/{id}/versions/{version}/evidence`
- POST `/api/strategy/definitions/{id}/versions/{version}/paper-runs`

所有写入请求由后端重新校验类型、版本、参数范围和生命周期；页面前端校验不能替代服务端校验。

## 生命周期门禁

流程：draft → research → backtest_validated → paper_validating → pending_approval → approved；可按规则停用。

- 四类组合进入 backtest_validated 前，必须有当前组合版本的有效 backtest 证据。
- 进入 paper_validating 仍必须具有当前版本的 backtest 证据。
- pending_approval 和 approved 必须同时具有当前版本的 backtest、paper、risk_review 三类有效证据。
- 风控预审由服务端执行：检查四类策略引用及状态、买入/卖出/风控规则内容、选债监控数量为10、单笔风险与止损阈值不超过2%、仓位和回撤边界；失败结果不会被登记为有效证据。
- backtest/paper 证据必须由后续真实回测/模拟运行服务生成；不得由用户输入任意ID伪造。
- 运行实例固定引用组合ID/版本，并创建独立 PAPER_ONLY 账户。configured 状态仅表示账户已配置，不表示引擎正在运行。

## 旧策略迁移规则

迁移适配器将六套 `rs_*` 预设拆分为 selection/buy/sell/risk 四类快照；保留旧策略集、旧参数和旧账本。导入资产默认 research，不会自动进入已批准或模拟状态。当前类型化快照是迁移基础，尚未意味着旧运行时已经完全消费四类独立资产。

## 前端当前能力与边界

页面已连接真实 API，支持：
- 旧策略迁移；
- 组合创建和四类策略精确版本绑定；
- 新版本创建、版本切换、父版本展示和父/子版本字段差异；
- 账户/风险参数校验；
- 生命周期状态操作、审计一致性、事件时间线；
- 风控预审和证据列表；
- 独立模拟账户创建入口。

尚未接通组合级 backtest/paper 报告生成。因此没有真实报告时，审批必须失败；独立模拟账户创建也不等于启动交易引擎。页面不应显示虚假的审批成功或运行中状态。

## 必须继续完成的验收

1. 页面加载、空数据、API失败和重试。
2. 迁移六套策略，检查24项资产类型、来源和research状态；重复迁移不新增重复版本。
3. 四类引用缺失、错类型、错版本时服务端拒绝且事务回滚。
4. 创建组合、刷新页面、确认数据库持久化；创建v2、切换v1/v2、比较摘要。
5. 生命周期缺少backtest/paper/risk证据时拒绝；跨版本证据拒绝。
6. 风控预审通过和失败两种路径；失败报告不得进入有效证据列表。
7. 真实回测/模拟报告产生后，完整验证pending_approval、approved及审计事件。
8. 已批准组合创建独立模拟账户，确认账户隔离和固定组合版本；运行引擎接通后验证启动/暂停/停止。
9. Playwright真实浏览器操作、Windows本地API/SQLite联调、窄屏布局和性能基线。
