# 可转债历史特征覆盖率只读审计

日期：2026-12-18  
状态：诊断代码已编写，尚未在用户本机 V1 数据库运行。

## 目标

该工具只读 V1 market database，不更新档案、不补写事件、不修复行情、不触碰 V2 strategy_v2.db。它回答三个尚不能从源码本身证明的问题：

1. 历史强赎/回售事件的真实覆盖率、事件状态分布、日期字段覆盖和观测时间范围；
2. market_tick 中 premium、convert_value、best_bid/best_ask 的非空率、异常值和单位一致性；
3. bond_profile_history 中 expire_date 的历史样本覆盖率。

## 运行

```powershell
python scripts/audit_bond_feature_coverage.py --database data_cache/store.db --start 2026-01-01 --end 2026-12-18
```

可用重复 --code 参数限制标的；--sample-limit 限制单位/档案样本扫描量。

## 口径

- premium 的源码口径为 percentage_point：EastMoney f237 直接映射，fallback 为 (price / convert_value - 1) * 100。
- convert_value 的 fallback 单位为 CNY_per_100_face。
- premium 单位推断基于历史 premium 与同一 Tick 的 price/convert_value 公式匹配；样本不足或匹配不一致时输出 insufficient_sample/mixed_or_unverified，不自动纠正历史值。
- bid/ask 报价覆盖、交叉盘口和非正盘口分别统计。
- 事件类型按 call/redemption/put/resale 等规范值及历史中文/英文别名分组；多行 code/type 只能标记为多行候选。审计现在动态检查实际表列并报告行主键、候选事件身份列和 raw JSON 列；id 仅是存储行主键，不自动视为 issuer event ID。
- expire_date 覆盖率是有界样本统计，不代表全历史精确覆盖率。

## 当前已知代码修正

V1BondFeatureProvider 的事件 SQL 与类型分类已补齐 canonical call/put，避免漏读 V1 写入契约允许的两类事件。新增测试代码覆盖 call/put 事件和同类型后续状态版本。

## 验收限制

当前没有本机 store.db 访问权，没有执行此审计脚本。真实覆盖率、历史异常值和事件版本完整性仍待用户本机只读报告；不得据此提前开放策略构建器节点。


## 真实 schema 补充

缺失的可选日期列不再导致 SQL 缺列失败。报告包含 schema_columns、event_identity.candidate_columns、row_primary_key_columns、raw_json_column；候选身份列仍需核对 Provider 写入契约，revision_chain_status 保持 not_proven。尚未读取本机真实 schema。
