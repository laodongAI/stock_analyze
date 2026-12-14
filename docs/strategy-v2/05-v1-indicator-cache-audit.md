# V1 指标与缓存实现审计（Strategy V2 F1-03 输入）

审计对象：`main` 分支当前可见实现。本文只记录源码可确认的行为；未执行测试的项目不标记为已通过。

## 1. 已有实现清单

| 文件 | 已有能力 | V2 复用建议 |
|---|---|---|
| `stock_analysis/indicators.py` | MACD、RSI、KDJ、ATR 的 pandas 全量计算 | 作为公式兼容基准；通过 adapter 调用或抽取纯计算实现 |
| `stock_analysis/incremental_indicators.py` | MACD/KDJ/RSI 末根增量更新；历史前缀指纹不一致时全量回退；替换未完成 Bar 时从上一根状态重算 | 优先复用其算法与一致性测试，但将缓存状态、key 和数据契约移入 V2 |
| `stock_analysis/indicator_cache.py` | MACD/KDJ/RSI 全量结果 LRU 缓存，容量 128，基于 OHLC 内容指纹 | 只借鉴 LRU/统计思路；修复 key 和并发语义后再复用 |
| `tests/test_incremental_indicators.py` | 全量/增量数值对照，覆盖追加、当前 Bar 修订、历史修订回退、RSI 周期和非 RangeIndex | 迁移为 V2 的回归基准，保留 V1 行为兼容测试 |
| `tests/test_indicator_cache.py` | 相同内容命中、当前 Bar 改变失效、RSI 周期 key、LRU 容量 | 增加 index、跨标的/周期、并发、可变返回值测试 |
| `scripts/benchmark_incremental_indicators.py` | 合成数据下全量与增量末根计算耗时和末值数值一致性 | 保留作为算法微基准；补充真实样本和 p50/p95/p99 |

## 2. 当前公式口径（必须作为版本化契约）

### MACD
- EMA fast=12、slow=26，均使用 pandas `ewm(span=..., adjust=False)`。
- DIF = EMA12 - EMA26；DEA = EMA9(DIF)。
- HIST = 2 * (DIF - DEA)，不是未乘 2 的差值。
- 输出字段：dif、dea、hist。

### KDJ
- RSV 窗口 n=9，rolling min/max 使用 `min_periods=1`。
- high_n == low_n 时 RSV 使用 50。
- K、D 使用 `ewm(alpha=1/3, adjust=False)`；J = 3K - 2D。
- 输出字段：k、d、j。

### RSI
- 默认 n=14，使用 Wilder 平滑（`ewm(alpha=1/n, adjust=False)`）。
- 当前实现当 down=0 或比值无效时以 50 填充。此行为与常见 RSI 单边上涨时取 100 的实现不同；V2 首版必须保留为显式兼容配置，不能悄悄改变历史策略含义。
- 输出字段：rsi。

### ATR
- True Range = max(high-low, abs(high-prev_close), abs(low-prev_close))。
- 当前实现使用 rolling(n, min_periods=1).mean()，即简单移动平均口径；不是 Wilder ATR。
- V2 必须将平滑方法和 warmup 明确写入指标版本。

## 3. 已发现的架构缺口和风险

1. **V1 全量缓存没有把 index/timestamp 纳入 key。** `indicator_cache.py` 的 key 包含长度、dtype、RSI 周期和 OHLC 指纹，但返回对象携带原 DataFrame index。不同时间轴但 OHLC 序列相同的输入可能复用旧 index 的结果，造成对齐风险。V2 key 必须包含规范化 Bar 时间戳/索引指纹。
2. **V1 全量缓存没有 single-flight。** 同一 key 并发 miss 时多个线程可能重复计算。V2 应增加同 key 计算合并，并保证锁不覆盖不同 key 的计算。
3. **V1 全量缓存返回可变 pandas 对象。** 文档要求调用方只读，但没有运行时保护。调用方原地修改可能污染缓存。V2 应返回不可变结果对象、只读数组或防御性副本，并增加污染测试。
4. **V1 增量缓存 key 依赖调用者传入的字符串。** 缺少由类型系统强制的 symbol/market/timeframe/source revision/price basis/indicator version 结构。V2 必须使用强类型 CacheKey，不能依赖自由拼接字符串。
5. **V1 增量算法目前覆盖 MACD/KDJ/RSI。** ATR、成交量均值/量比、正股/转债相对强弱尚未纳入同一服务。
6. **指标结果没有统一质量/时间契约。** 当前 DataFrame/Series 不统一携带 as_of、closed_bar、source_revision、warmup_complete、validity 等元数据。
7. **没有独立的预热生命周期管理器。** 当前有递推状态缓存，但尚无按策略依赖图计算 warmup、启动前补数、READY 门禁、断线补数和恢复流程。
8. **现有 benchmark 使用合成数据并只比较末值。** 它是微基准，不足以证明真实行情全量结果一致、历史时点无未来函数或多标的吞吐表现。

## 4. V2 F1-03 实施决策

- 不重写公式，不直接把 V1 pandas DataFrame 作为 V2 领域对象。
- 新增 V2 纯计算协议：输入为带时间索引、价格口径和 source revision 的 OHLCV Bar 序列；输出为带指标版本和质量元数据的结果。
- 将现有公式封装为首批兼容版本，例如 `macd.pandas_12_26_9.v1`、`kdj.rolling9_ema13.v1`、`rsi.wilder14_fill50.v1`、`atr.sma14.v1`。标识仅示例，最终注册名以实现为准。
- 将公式实现与 V1 数据读取分离：V1 adapter 负责取数，indicator service 负责纯计算，feature provider 负责按 as_of 取值。
- 先迁移 MACD/KDJ/RSI/ATR 并逐值对照；再增加 volume ratio、正股/转债相对强弱。
- 缓存层必须位于指标计算服务之上，缓存 key 包含指标实现版本和完整输入版本；不能让 cache 逻辑散落在各节点。
- warmup bars 由指标定义提供，再由表达式依赖图聚合；未 READY 的 run 不产生可执行信号。

## 5. F1-03/F1-04/F1-05 验收用例

- 相同 OHLCV、相同 timestamp、相同口径和版本，输出相同。
- 相同 OHLCV 但不同 timestamp，结果 index 必须正确且不可复用旧 index。
- 相同价格序列但不同 symbol/market/timeframe/source revision 不串缓存。
- 参数、指标版本、复权口径、数据修订变化时缓存失效。
- 缓存返回对象被调用方尝试修改，不得污染后续请求。
- 同 key 并发只执行一次；不同 key 可并发计算。
- 当前未收盘 Bar 反复变化，只替换尾部计算状态；确认收盘后追加下一 Bar。
- 历史 Bar 修订必须使后续递推状态重算。
- 增量输出与全量输出逐 Bar 对齐；未来 Bar 注入不能改变历史 as_of 的指标值。
- warmup 未完成、行情过期、Bar 缺口和数据质量失败均不得进入 READY。

## 6. 审计边界

本次审计依据源码内容，不代表已运行测试或生产性能测量。所有数值一致性、并发行为和缓存性能仍须在 Windows/CI 环境执行对应测试并保存结果。
