# 性能基线与增量指标验收

## 目标与原则

本目录定义图表、SQLite、行情同步和指标计算的统一验收方法。性能优化不得改变 OHLC、MACD、KDJ、RSI 数值口径或交易信号结果。所有结论必须记录硬件、数据量、运行时长和样本数；没有真实采样数据时不得填写“性能已达标”。

## 1. 更新代码并运行回归测试

在项目根目录执行：

```powershell
git pull --ff-only origin main
python -m pytest tests/test_market_tick_diagnostics.py tests/test_market_tick_health.py tests/test_performance_metrics.py tests/test_incremental_indicators.py tests/test_indicator_cache.py tests/test_market_sync.py -q
```

前端构建：

```powershell
cd frontend
npm run build
cd ..
```

## 2. SQLite 查询计划与真实落库诊断

```powershell
New-Item -ItemType Directory -Force logs | Out-Null
python scripts/diagnose_market_tick.py --skip-count > logs/performance-db.json
```

查看 JSON 中的 `query_plans`：

- `daily_bar_by_asset_code_order_date` 应使用 `daily_bar` 复合主键索引，不应出现全表扫描或额外临时排序。
- `minute_bar_by_asset_code_period_order_dt` 应使用 `minute_bar` 复合主键索引。
- `market_tick_by_code_time_range_order_ts` 应使用 `idx_tick_code_ts`。
- `market_tick_by_time_range_order_ts` 应使用时间索引或以 `ts` 开头的主键索引。
- `SCAN`、`USE TEMP B-TREE FOR ORDER BY` 需要结合 SQL 和数据规模分析；不能仅凭出现一个关键词就盲目建索引。

当前已存在的索引结构原则上覆盖了上述查询路径，本阶段不预先新增索引。只有真实执行计划与耗时证明存在问题，才评估新索引的写入、磁盘和维护成本。

`market_tick_health` 的关键字段：

- `latest_age_seconds`：最新实际落库快照的年龄。
- `latest_snapshot_rows` / `latest_snapshot_codes`：最新一轮快照的行数和证券数。
- `last_hour_rows` / `last_hour_codes`：最近一小时实际沉淀量。
- 缺少 `market_tick` 表时会明确报告不可用，不推断其他表没有行情。

## 3. 行情同步验收

启动服务后打开：

`http://localhost:5173/api/ops/performance`

接口需要系统登录 Cookie。重点交叉比较：

- `market_sync.thread_alive`：同步线程是否存活。
- `market_sync.last_ts` / `last_rows` / `error`：进程内最近一次同步情况。
- `tick_store`：持久化的同步状态。
- `tick_database`：直接查询数据库得到的最新快照与最近一小时写入量。

交易时段内，若线程存活但数据库最新时间持续变旧、最近一小时行数不再增加，应判定同步链路异常。非交易时段、节假日和数据源降级时，不能按 10 秒刷新周期判定故障。

## 4. 图表和全链路性能基线

打开一个可转债详情页，保持同一证券、周期、浏览器窗口尺寸和网络环境。建议每轮至少观察 5 分钟：

1. 首次打开，等待主图和三个小图稳定，记录 `chart.*.render_settle`。
2. 等待连续 10 秒刷新，记录 `api.quad_tail`、`refresh.tail_total`、`chart.*.set_option` 和 `chart.*.render_settle`。
3. 主图和小图分别缩放、拖动时间轴，记录 `chart.*.zoom_settle`。
4. 切换证券和周期，观察是否出现长任务、明显掉帧或图表重置。
5. 至少观察 10 分钟的 `browser.heap_used_mb` 和后端 `process.rss_mb`，比较开始、峰值和结束值。
6. `browser.long_task` 用于定位浏览器主线程超过 50ms 的长任务。

前端样本约每 15 秒批量上报，Chromium 堆内存约每 30 秒采样。浏览器不支持 `performance.memory` 时，前端堆内存指标会缺失；这不代表内存为零。

## 5. EMA / MACD / KDJ / RSI 增量计算

先运行合成数据基准：

```powershell
python scripts/benchmark_incremental_indicators.py --bars 500 1000 5000 --rounds 40
```

脚本会逐轮修改最后一根 K 线，比较全量 pandas 计算和增量计算的中位耗时，并检查末根指标数值一致性。

增量实现的安全策略：

- 相同证券、周期和 RSI 参数才复用状态。
- 当前 K 线被反复修订时，从上一根已确认 K 线的状态重新计算，不能把上次临时值作为递推起点。
- 只追加一根新 K 线时，从上一根最终状态继续。
- 历史前缀发生修订、回补或索引变化时自动全量回退。
- 缺失/非有限行情值走全量计算路径。

**默认未启用线上增量路径。** 合成基准和数值一致性测试通过，并且在本机真实数据规模下确认耗时确有下降后，才在启动后端的 PowerShell 会话中设置：

```powershell
$env:ENABLE_INCREMENTAL_CHART_INDICATORS = "1"
```

然后启动后端。需要关闭时：

```powershell
Remove-Item Env:ENABLE_INCREMENTAL_CHART_INDICATORS -ErrorAction SilentlyContinue
```

上线前至少对比 500、1000、5000 根数据；如果增量中位耗时没有稳定达到全量的 1.2 倍以上，保持关闭。启用后继续观察 `incremental_indicators` 中的 `append`、`replace`、`fallback` 和 `hit` 计数。

## 6. 性能数据解读

`/api/ops/performance` 返回：

- `performance.metrics`：最近最多 512 次样本的 count、errors、avg、P50、P95、max。涵盖 `market.fetch_*`、`db.load_*` / `db.merge_*` / `db.append_market_tick`、`indicator.*`、`chart.*` 和 `api:/api/...`。API 路由耗时包括 FastAPI 响应构造/JSON 序列化，不包含浏览器接收后的绘制时间。
- `performance.gauges`：浏览器堆内存等数值型观测量。
- `indicator_cache`：原有内容指纹缓存命中/未命中。
- `incremental_indicators`：增量计算路径命中、追加、末根替换和全量回退次数。
- `process`：后端 RSS 和线程数。

对比前后版本时，必须固定证券、周期、K 线数量、浏览器视口、刷新轮数和运行时长。P95 样本不足 30 次时只作观察，不作为性能门禁。


## 7. 全市场组合回测真实性能基线

在本机服务启动、行情数据库已准备好后执行：

```powershell
python scripts/benchmark_backtest.py --all-active --start-date 2024-01-01 --end-date 2026-11-18
```

也可用固定样本复现：

```powershell
python scripts/benchmark_backtest.py --codes 110001,110002,123001 --period daily
```

脚本通过同源 API bootstrap 获取鉴权 Cookie，从完整在市档案读取标的，并在请求执行期间每 100ms 采样一次后端 RSS，记录耗时、峰值 RSS、加载标的数、总 Bar 数和跳过原因。报告写入 `logs/backtest-benchmark-*.json`。

注意：
- 这是本机真实数据与硬件的基准，不使用 CI 合成数据替代。
- 峰值 RSS 为 100ms 采样估计值，极短瞬时峰值可能被漏采。
- 请固定日期范围、标的池、周期和服务启动状态重复运行至少 3 次，报告中位耗时和最大峰值。
- 全市场结果必须同时检查 `skipped_count`；存在跳过标的时不能把收益结果称为完整全市场回测。
