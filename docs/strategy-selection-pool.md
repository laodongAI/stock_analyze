# 组合独立选债池实现说明

## 范围

本模块为每个不可变策略组合版本建立独立的可转债监控池。池数据的隔离键为 `combination_id + combination_version`，因此不同组合可以同时选中同一只债券，但不会共享或覆盖彼此的名单、历史快照和变更记录。

## 数据流程

1. 读取组合不可变版本及其精确绑定的选债策略版本。
2. 复用 `paper_watchlist.rank_watchlist_candidates` 取得本地分钟线证据、信用档案和候选排序。
3. 按选债版本中的价格、成交额、溢价率、历史长度、正股联动等条件过滤。
4. 使用版本化因子开关和权重重新计算评分。
5. 若启用市场状态规则，调用既有创业板指15分钟MACD/量能闸门；指数数据不可用时失败关闭。市场状态映射为 bull、range、bear、high_risk。
6. 只把评分前10名标记为入选。合格候选不足10只时，状态为 `insufficient_candidates`，不得将不足10只的池当成可运行池。
7. 在单个SQLite事务内写入运行快照、所有候选/排除原因和相对上一快照的变化事件。

## 评分证据

- 开盘首个15分钟：只取当日09:30开始且由三个完整5分钟Bar组成的首个15分钟Bar。
- 前两日量价：使用已落库日线的近两日价格变化和成交量相对前两日均值。
- MACD：15分钟柱体变化/加速度及5分钟MACD。
- KDJ底拐、二次探底：分别计分，启停互不影响。
- 波段结构：检查最近完成15分钟Bar的高点和低点是否同步抬高。
- 股债联动：比较债券与正股最近15分钟变化。
- 市场状态：复用 `growth_index_market_gate`，数据不可用时不生成假状态。

## 持久化表

- `strategy_combo_selection_run`：组合版本、选债版本、行情时点、规则摘要、市场状态、候选/排除/入选数量和运行状态。
- `strategy_combo_selection_item`：本次候选排名、入选标记、评分因子、原因和原始快照。
- `strategy_combo_selection_change`：进入、移出、排名变化事件，记录前后排名和对应运行快照。

`ensure_schema()` 会为既有数据库补充 `excluded_count` 和 `market_state` 列，并创建变更历史表及索引。

## API

- `GET /api/strategy/combinations/{id}/selection-pool?version={version}`：读取精确组合版本的当前池、快照历史和变更历史。
- `POST /api/strategy/combinations/{id}/selection-pool/run`：运行该组合版本的选债。
- `GET /api/strategy/combinations/{id}/selection-pool/runs/{run_id}/review`：查看候选和后续表现。

## 后续表现口径

1/3/5日表现只读取选债日期之后的已落库日线，避免把选债日尚未完成的日线当作未来结果。每个期限输出收盘收益、区间最高收益和区间最低收益；数据未满期限时标记为待观察。复盘使用一次批量SQL读取候选债券的未来日线，避免逐券查询。

## 当前边界

- 该模块完成了独立选债、持久化、替换历史和表现复盘接口。
- 它尚未把四类领域策略版本直接接入旧 `strategy_set_live` 的模拟交易会话。旧引擎仍按 `rs_strategy_version` 的策略集版本运行；不能把新组合的选债池显示为已自动驱动模拟账户。
- GitHub Actions 当前任务记录显示 runner 未分配（`runner_id=0`、无执行步骤），因此后端 pytest 和前端构建尚未得到有效执行结果。完成代码提交不等于运行验收通过。
