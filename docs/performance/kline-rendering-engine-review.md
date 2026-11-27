# K线渲染引擎专项评估与迁移方案

> 状态：评估完成，进入双引擎验证阶段。本文不表示已经完成 K 线引擎替换。

## 1. 结论

不建议继续把 ECharts 作为高频 K 线主渲染引擎。建议采用：

- **KLineChart 10.x 作为主 K 线候选引擎**：Canvas 渲染，内置 MA/MACD/KDJ/RSI/VOL 等指标、多个 pane、画线/标注 overlay，并提供历史分页与实时订阅数据接口。
- **ECharts 保留用于非高频分析图**：净值曲线、回测统计、风险分布、仪表盘和普通关系图。
- **TradingView Lightweight Charts 作为性能对照组**：它的 series.update() 对最后一根 K 线做追加/覆盖，避免每次 tick 全量 setData()；但指标、绘图工具和项目专属叠加层需要自行实现。

不采用一次性全量替换。先对真实行情数据和四图并行场景做基准测试，再逐步切换。

## 2. 当前 ECharts 路径的问题

当前 EastMoneyPanels.vue 已避免每次 10 秒刷新都重建坐标轴和面板，但 updateData() 仍然：

1. 从完整 ohlc 数组重新提取全部 close；
2. 对完整成交量序列重新计算 VMA5/VMA10；
3. 将完整 OHLC、MA、VOL、MACD、KDJ、RSI 数组再次传给 setOption()；
4. 依赖 ECharts 对全量数组做数据 diff，而不是只把最后一根 bar 交给图表。

ECharts appendData() 官方文档目前列出的增量渲染系列类型不包括 candlestick，因此不能把 appendData() 直接当成蜡烛图的追加方案。参见：
https://echarts.apache.org/en/api.html#echartsInstance.appendData

## 3. 候选引擎对比

| 维度 | ECharts 5 | KLineChart 10.x | Lightweight Charts 5.x |
|---|---|---|---|
| 核心渲染 | Canvas | HTML Canvas | Canvas |
| 蜡烛图定位 | 通用可视化组件 | 专用金融 K 线 | 专用金融图表 |
| 实时最后一根更新 | 需要更新 series 数据 | setDataLoader 的 subscribeBar 推送单 bar | series.update(bar) |
| 历史分页 | 业务侧实现 | getBars 支持前后分页 | 需要业务侧管理 |
| 常见技术指标 | 需自行计算 | 内置 MA、MACD、KDJ、RSI、VOL 等 | 需自行计算/接入 |
| 绘图工具 | 需自行开发 | 内置多种 overlay | 需自定义 primitive / 插件 |
| 多指标 pane | grid + 多坐标轴 | 原生 pane / indicator | v5 pane API |
| 现有业务迁移 | 无迁移 | 中等 | 中高 |
| 建议定位 | 保留普通分析图 | 主 K 线首选验证对象 | 性能对照与简化图表备选 |

参考：
- KLineChart 数据接入：https://klinecharts.com/guide/data-integration
- KLineChart API/指标/overlay：https://klinecharts.com/en-US/guide
- Lightweight Charts 实时更新：https://tradingview.github.io/lightweight-charts/docs/5.2
- Lightweight Charts 更新建议：https://tradingview.github.io/lightweight-charts/examples/data/realtime-updates

## 4. 目标架构

~~~text
FastAPI 行情接口
  ├─ /api/quad       首次历史数据
  ├─ /api/quad_tail  当前 bar 增量（现有）
  └─ 后续 WebSocket  实时 tick/bar 推送
          |
          v
统一 KLineData Adapter
  ├─ 时间戳统一为毫秒，明确 Asia/Shanghai
  ├─ OHLC 顺序统一为 open/high/low/close
  ├─ 成交量单位/成交额独立字段
  ├─ bar 时间、来源、完整性状态
  └─ 同时间戳覆盖，不同时间戳追加
          |
          v
KLineChart
  ├─ 主图：K线 / MA / VWAP / 信号 / 峰谷 / 支撑阻力
  ├─ 子图：VOL / MACD / KDJ / RSI
  ├─ 历史分页：按需加载更早数据
  └─ 实时订阅：只推送最后一根 bar
          |
          v
Vue 业务层
  ├─ 证券切换 / 周期切换 / 四图联动
  ├─ 买卖点 / 风险事件 / 交易快捷面板
  └─ 图表交互与交易状态解耦
~~~

## 5. 必须保留的业务能力

- 1/5/15/30/60 分钟、日线、周线；1 分钟分时与蜡烛视图。
- 转债、正股、上证、创业板四图布局与独立周期。
- MA、VWAP、VOL、MACD、KDJ、RSI。
- 买卖信号、历史预警、峰谷、支撑/阻力、多周期线。
- 十字光标联动、缩放、拖动、回到最新、历史向前分页。
- 证券切换后必须取消旧订阅，不能把上一只证券的迟到数据画到新图。
- 行情源和成交量单位元数据不能在图表适配时丢失。

## 6. 基准测试设计

同一台 Windows 11 机器、同一份本地行情数据、相同窗口尺寸与指标配置，对 ECharts、KLineChart、Lightweight Charts 做 A/B 测试。

数据集：
- 2,000 根 bar：常规分钟图；
- 10,000 根 bar：长历史/缩小视图；
- 4 张图同时显示：转债、正股、上证、创业板；
- 连续 1,000 次更新：覆盖当前 bar 与追加新 bar 两种情况。

记录指标：
- 首次可交互耗时（P50/P95）；
- 最后一根 bar 更新耗时（P50/P95）；
- 缩放/拖动/十字光标交互帧率；
- 证券切换耗时；
- 四图并行时 CPU、内存和长任务；
- 10 分钟连续刷新后内存增长；
- 历史分页期间视窗是否跳动；
- 指标和 OHLC 是否与后端数据一致。

验收目标（作为项目目标，不是当前实测数据）：
- 增量 bar 更新 P95 < 16ms；
- 首屏 2,000 bar P95 < 500ms；
- 四图同时交互不出现持续主线程长任务；
- 证券切换不出现旧数据闪现；
- 缩放、拖动、十字光标期间无明显掉帧；
- 10 分钟刷新后内存无持续线性增长。

## 7. 实施阶段

1. **基线记录**：在现有 ECharts 页面记录以上指标，固定数据集和测试步骤。
2. **双引擎 POC**：新增独立 KLineChart 组件，不改动原 EastMoneyPanels；用同一 /api/quad 和 /api/quad_tail 数据适配。
3. **业务能力补齐**：完成四图、指标、峰谷、SR、预警和买卖点覆盖。
4. **影子对比**：开发环境可并排或切换两种引擎，逐项比较数据和交互。
5. **灰度切换**：通过配置选择图表引擎，保留 ECharts 回退路径。
6. **默认切换**：达到性能和功能验收门槛后，将 KLineChart 设为默认 K 线引擎；ECharts 继续服务分析图。

## 8. 版本与许可证

KLineChart 使用 Apache-2.0；npm 当前版本应在实施时锁定精确版本并检查包内 NOTICE/第三方许可。不要使用 CDN 运行时加载，依赖应进入 pnpm lockfile，保证离线部署和构建可复现。

参考：
- https://www.npmjs.com/package/klinecharts
- https://github.com/klinecharts/KLineChart
