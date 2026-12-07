# 策略组合中心前端交互契约 v1

## 页面入口

- Hash 路由：`/#/strategy-combinations`
- 侧栏入口：策略组合中心
- 与策略目录、策略研究、策略实时监控分工：
  - 策略目录：浏览策略资产及历史来源；
  - 组合中心：创建/版本化绑定四类策略、管理生命周期；
  - 研究/回测：生成可追溯验证报告；
  - 实时模拟：管理已批准组合版本的模拟运行实例和交易账本。

## 四类策略固定引用

| kind | 中文名称 | 责任 |
|---|---|---|
| selection | 选债策略 | 候选池过滤、评分、排名、监控池 |
| buy | 买入策略 | 买入信号、确认条件、分批建仓 |
| sell | 卖出策略 | 止损、止盈、利润保护、退出 |
| risk | 风控策略 | 单笔风险、仓位、组合回撤、异常保护 |

前端选择值采用 `strategy_id@version`，不可仅传策略名称或“最新版本”。

## 组合字段

- strategy_id / name / description
- refs.selection / refs.buy / refs.sell / refs.risk：每项均包含 strategy_id、version、name、kind
- account.initial_cash
- account.max_single_position_pct
- account.max_total_exposure_pct
- account.max_trade_loss_pct（前端初始限制不超过2%，后端仍需独立校验）
- account.max_drawdown_pct
- version / parent_version / digest / reason / lifecycle

## 生命周期与门禁

目标流程：draft → research → backtest_validated → paper_validating → pending_approval → approved；允许按规则停用。前端不自行决定审批通过。

- 回测验证必须引用真实回测报告。
- 模拟验证必须引用真实模拟运行/报告，且绑定固定组合版本。
- 审批必须校验当前版本范围内真实有效的 backtest、paper、risk_review 三类证据。
- approved 之后不能修改版本快照或悄悄替换四类引用。
- 版本回滚必须复制旧版本定义并生成新版本号。

## 当前页面实现边界

`StrategyCombinationCenterView.vue` 已实现组合总览布局、四类绑定选择、账户风控参数、版本选择/复制、生命周期操作入口和加载/错误/空状态。

当前前端仅为交互契约原型：本地生成的草稿和状态变化不写数据库；UI 明确显示“未持久化”，并阻止伪造模拟验证和审批成功。由于当前策略目录尚无 buy/sell/risk 类型资产，选择器会明确显示缺少资产，不会把旧 trading 策略自动复制成买入/卖出两类。

后续后端接口完成后，必须移除本地状态实现，替换为真实 API；不允许同时保留“假成功”路径。

## 后续 API 契约（建议）

- GET `/api/strategy/combination-center/overview`
- GET `/api/strategy/assets?kind=selection|buy|sell|risk`
- POST `/api/strategy/combinations`：创建组合 v1
- POST `/api/strategy/combinations/{id}/versions`：从指定父版本创建新版本
- GET `/api/strategy/combinations/{id}/versions`
- GET `/api/strategy/combinations/{id}/versions/{version}`
- POST `/api/strategy/combinations/{id}/versions/{version}/lifecycle`
- GET `/api/strategy/combinations/{id}/versions/{version}/audit`
- POST `/api/strategy/combinations/{id}/versions/{version}/paper-runs`
- GET `/api/strategy/combinations/{id}/paper-runs`

所有写入请求必须带 actor/reason；审批请求必须带 evidence IDs；后端以数据库中的证据记录为准。

## 前端验收场景

1. 页面加载目录成功、失败、空数据时分别展示正确状态。
2. 创建时四类策略均独立选择；类型不匹配/缺失时禁止保存。
3. 每类策略选择必须固定到明确版本；同一策略多个版本不得混淆。
4. 修改组合参数必须生成新版本，父版本指向上一版本；旧版本摘要不变。
5. 组合列表含多个组合时，版本选择只显示当前组合版本。
6. 单笔风险超过2%、资金/仓位参数越界时禁止提交。
7. 模拟验证、审批没有真实证据时必须阻止，不显示成功状态。
8. 窄屏布局无横向溢出；重复点击保存不会产生重复版本。
9. 后端接通后，Playwright 通过真实浏览器请求完成创建、版本切换、审批失败/成功、模拟运行创建和刷新后状态持久化验证。
