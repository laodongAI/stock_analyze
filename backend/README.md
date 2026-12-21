# Backend — 可转债策略研究与自动模拟交易系统 · 后端服务

> 规范依据：`docs/convertible-bond-quant-platform-design.md`（产品/领域/架构/验收统一基线）
> 与 `backend/ARCHITECTURE.md`（模块化单体架构决策）。迁移状态见 `MIGRATION_INVENTORY.md`。
> 本文描述的是后端源码根目录 `backend/` 的产品职责、架构边界与开发运维规范；
> 文中"已具备"表示仓库存在对应实现，不等同于已通过 Windows 端到端验收。

---

## 1. 产品定位

本系统是**可转债策略研究与自动模拟交易系统**，核心是一条持续运行的策略验证流水线：

```text
历史数据研究 → 策略组合回测 → 实时行情前向模拟 → 每日绩效复盘 → 稳健性评估 → 策略审批
```

### 1.1 业务目标（后端必须支撑）

1. **选股与交易分离**：选股策略回答"买什么"，交易策略回答"何时买、何时卖"；二者独立定义、可组合实验。
2. **自动生产监控池**：每个交易日由生产选股策略自动生成 10 只监控标的并保存全量候选快照（入选/落选原因、评分分项、策略版本、行情时间）；选股失败或数据过期时禁止用过期池新开仓。
3. **组合级隔离账户**：每个策略组合拥有独立账户、资金、持仓、订单、风险预算与绩效；研究实验池不自动替换生产监控池。
4. **回测与模拟共享交易核心**：历史回测与实时模拟使用同一套纯规则与账本语义，差异仅在数据来源、时钟推进与执行适配。
5. **收盘自动复盘**：自动汇总选股质量、交易行为、收益风险、未成交原因与回测/模拟偏差。
6. **样本外评价**：通过真实样本外数据评价策略；样本不足或历史数据不完整时，不得仅按收益率强行排名。

### 1.2 非目标与风险边界（硬性约束）

- 研究与模拟系统，**不承诺收益**，不自动把研究排名第一的策略升级为真实交易策略；不连接真实下单。
- 行情源缺少完整历史盘口、逐笔成交或临停事件时，成交结果**必须标注模型假设**。
- 历史档案缺失不能解释为历史上没有风险事件；**禁止用当前存续转债池冒充历史标的池**，历史回测必须在决策时点重建当时可交易池与公告可见性。
- CI 通过不能替代 Windows 本地真实行情、浏览器和长时间运行验收。

---

## 2. 五大业务中心与后端模块映射

产品按五个业务中心组织，后端模块与路由对应如下：

| 业务中心 | 职责 | 主要后端落点 |
|---|---|---|
| 策略中心 | 选股/交易策略定义、不可变版本、参数、审批、运行实例 | `strategy_v2/domain`、`strategy_v2/application/catalog_service.py`、`api/v1/routers`（strategy 相关） |
| 策略研究中心 | 历史回测、组合实验、消融、市场状态、滚动样本外、成本压力 | `strategy_v2/application/backtest_*`、`application/services/*_backtest.py` |
| 自动模拟交易中心 | 自动选债、策略并行运行、独立账户、持仓、委托、成交、风险 | `application/services/fusion_paper_*`、`strategy_v2/application/execution_*`、`domains/trading` |
| 绩效与复盘中心 | 策略排名、每日复盘、回测/模拟偏差、策略健康度 | `strategy_v2/application/review_*`、`application/services/*_review.py`、`stock_analysis/selfopt.py` |
| 数据与运行监控中心 | 行情新鲜度、数据覆盖、因子质量、任务/Worker 状态、审计 | `stock_analysis/data_audit.py`、`market_sync.py`、`infrastructure/market_data/source_guard.py`、`api/v1/routers/ops.py` |

### 2.1 核心业务对象

`SelectionStrategy`（选股规则/因子/评分权重）、`TradingStrategy`（入场/退出/止损止盈/风险参数）、
`StrategyVersion`（不可变版本 + 完整参数快照）、`StrategyCombination`（选股版本 × 交易版本 + 资金执行配置）、
`ExperimentRun`（回测任务及配置快照）、`PaperInstance`（实时模拟实例，绑定精确组合版本）、
`SelectionSnapshot`（时点全候选与评分证据）、`PaperAccount` / `Order` / `Fill` / `Position` / `EquitySnapshot`（账本对象）、
`DecisionEvent` / `AuditEvent`（可追溯事件）。

### 2.2 策略生命周期

```text
草稿 → 历史验证 → 模拟验证 → 待审批 → 已批准 → 停用
```

- 被实验或交易实例引用的版本**不可原地修改**；改参数/规则/风险约束必须创建新版本。
- 审批精确到策略 ID、版本、市场状态与规则组合。
- 撤销开仓审批只阻止新买入，**不得阻断已有持仓退出**。
- 研究策略账户与正式批准的模拟策略账户明确隔离；手动模拟是独立工作区与独立账户，不得与自动策略账户混用。

---

## 3. 架构：模块化单体与四层边界

`backend/` 是 Python 后端**唯一源码根目录**。架构边界与依赖方向详见 `ARCHITECTURE.md`，此处为摘要。

### 3.1 目录职责

- `backend/app/`：FastAPI 应用装配（`create_app`）、ASGI lifespan、中间件、配置与后台服务监督（`worker_supervisor.py`）。进程装配与生命周期唯一属主。
- `backend/api/`：HTTP 路由、请求/响应 DTO、鉴权适配与错误映射。仅传输层，不含业务逻辑。
- `backend/application/`：应用用例、服务编排、事务与端口（`ports/`）。行情 Provider 契约在 `ports/market_data.py`。
- `backend/domains/`：领域模型与业务规则（`market` 指标语义、`bonds` 生命周期与交易规则、`selection`、`strategy`、`trading` 风控与账本规则）。
- `backend/infrastructure/`：SQLite 持久化、行情 Provider、Redis/指标缓存、熔断守卫、密钥保护、调度与可观测性适配。
- `backend/strategy_v2/`：V2 策略子系统（临时有界上下文），正按层吸收进统一架构，**不是最终独立架构根**。
- `backend/stock_analysis/`：V1 历史业务包（兼容入口与待拆分职责），不是第二架构根。
- `backend/server/`：兼容模块与前端静态构建目录 `dist/`；不得再写入业务逻辑。

### 3.2 依赖方向（强制）

```text
api → application → domain
infrastructure → application ports / domain
```

不可协商规则：路由中不写业务逻辑；API/领域代码不直接访问 SQL/Redis；domain 与 application 不导入 FastAPI；
领域间不循环依赖（跨域调用走 application 契约）；不建 `common.py` 垃圾场；
每次迁移必须保持数据路径、数据库 schema、API 契约与策略版本语义不变。

---

## 4. 统一交易核心（domains/trading + strategy_v2 execution）

### 4.1 事件驱动与因果性约束

- 只使用**决策时点已完成的 Bar** 和当时可见的数据；1 分钟 Bar 按起始时间解释，聚合 5/15 分钟 Bar 必须完整结束后才可用于决策。
- 正股与指数数据按时间截断；收盘确认信号后只允许**下一可执行时点**成交。
- 所有信号、订单、成交都记录策略版本、数据时间与执行配置。

### 4.2 订单状态机与成交约束

```text
created → accepted → partially_filled → filled
分支终态：cancelled / expired / rejected
```

- 状态变化必须持久化事件，使用唯一事件 ID 或幂等键；**重复消费不得重复扣款或重复增加持仓**。
- 成交量参与率、最小交易单位、价格边界、滑点、手续费与最低费用统一口径；停牌、临停、上市首日信息不足时**保守拒绝**。
- 部分成交后现金、冻结资金与剩余委托数量必须一致；卖出以当前剩余持仓为基准防止超卖。

### 4.3 账户恒等关系（可核对）

- 可用现金 + 冻结现金 + 持仓市值 = 账户权益（按系统定义与估值时点）。
- 订单累计成交数量 = Fill 汇总数量；持仓数量 = 买入成交 − 卖出成交。
- 已实现/未实现盈亏、费用与资金流水口径明确；**缺失行情不得以 0 估值伪造完整权益**。
- 只有期初/期末权益与资金流水完整时才报告完整账户收益；仅统计已实现盈亏时必须明确标注，不得称"总收益率"。

---

## 5. 数据源与后台服务

### 5.1 行情降级链

- 三级降级：**东财 → 新浪 → 腾讯**（`stock_analysis/bonds.py`、`data.py`、`sina_source.py`、`tencent_source.py`）。
- 每类外部源有独立熔断与冷却（`infrastructure/market_data/source_guard.py`，状态落盘 `data_cache/source_guard.json`）；熔断期间不发起请求，恢复后渐进放量。
- 转债事件采集：东财数据中心强赎/回售/退市 → `bond_profile_event_history`（`stock_analysis/cb_events.py`，交易日内每 6 小时幂等同步）。

### 5.2 后台服务（由 worker_supervisor 统一启停）

行情同步（交易时段 10 秒轮询落 `market_tick`）、预警引擎、T+0 拐点监控、条款/公告同步、转债事件同步、
持仓自动同步、融合策略模拟引擎、策略集实时模拟与自动迭代、WAL checkpoint 维护。
长耗时回测由 Backtest Worker 执行，**禁止在 HTTP 请求路径内运行 CPU 密集型历史回测**。

### 5.3 数据库边界

- V1 业务库：`data_cache/store.db`；V2 策略库：`data_cache/strategy_v2.db`（以配置为准）。
- 两库**物理独立**；Unit of Work 以单库为作用域，不假设跨文件原子性。禁止合并文件、复制表覆盖或未完成备份验收时运行正式迁移。
- `data_cache/`、`results/`、日志目录属运行数据，不入库；不提交真实账户、持仓、数据库或日志。

### 5.4 可观测性与单实例

- 统一 trace_id 贯穿实验提交、策略决策、风控、订单、成交与账户变更；关键事件记录策略版本、标的、行情时间、决策原因码、风控结果与异常引用。
- 后台行情/预警/模拟由进程级 supervisor 管理，运行时使用 `data_cache/app.pid` **单实例锁**；同一份运行数据只允许一个完整服务进程。

---

## 6. 环境与启动

Python 依赖清单位于**仓库根目录**（`requirements.txt`、`pyproject.toml`），不要在 `backend/` 下另建虚拟环境。

### 6.1 环境要求

- Windows 10/11（完整行情、OCR、桌面交易辅助依赖依赖 Windows；`pywin32`、`pywinauto` 等不适用普通 Linux）。
- Python 3.11（最低 3.10）、Git；Redis / MongoDB 为可选外部服务，缺失时相关功能按实现降级。

### 6.2 安装依赖（仓库根目录）

```powershell
cd E:\stock-analyze
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 6.3 启动后端（必须从仓库根目录）

```powershell
cd E:\stock-analyze
.\.venv\Scripts\Activate.ps1
python main_fastapi.py
```

默认监听 `127.0.0.1:8000`；可用 `$env:SA_PORT` 修改端口。`main_fastapi.py` 会把 `backend/` 加入模块搜索路径并调用 `app.worker_supervisor.main()`。不要从 `backend/` 目录直接运行该脚本，也不要使用多个 Uvicorn worker。

- 健康检查：<http://127.0.0.1:8000/health>
- 生产前端（已构建时）：<http://127.0.0.1:8000/>

### 6.4 前端联调与生产构建

```powershell
# 开发联调（另开窗口，/api 代理到 8000）
cd E:\stock-analyze\frontend
pnpm install --frozen-lockfile
pnpm dev          # http://127.0.0.1:5173

# 生产构建：先 vue-tsc 类型检查再 vite build，产物写入 backend/server/dist/
pnpm run build
# 仅快速验证构建（跳过类型检查）
pnpm run build:fast
```

FastAPI 的 `GET /` 从 `backend/server/dist/` 提供 `index.html` 并挂载 `/assets`。生产使用构建产物，不要把 Vite dev server 当生产服务。

---

## 7. 测试与验收

### 7.1 命令（仓库根目录、虚拟环境已激活）

```powershell
# 完整后端测试
python -m pytest -q

# 指定测试文件
python -m pytest tests/strategy_v2/test_cross_asset_alignment.py -q

# ASGI 装配冒烟检查
$env:PYTHONPATH = "backend;."
python -c "from app.main import create_app; app = create_app(); print('routes:', len(app.routes))"
```

### 7.2 Windows 迁移验收脚本

```powershell
.\scripts\verify_migration_windows.ps1
```

记录提交与工具版本，执行 ASGI 装配检查、完整 pytest、前端锁文件安装与生产构建，分项日志写入 `artifacts/verification/windows-<timestamp>/`；全部退出码为 0 才成功。该脚本不代为创建 Python 环境，运行前需准备好虚拟环境与 pnpm 9。

### 7.3 验收原则（产品基线要求）

- 实验结果必须区分：收益类、风险类、交易质量、成本、稳健性（分月/市场状态/滚动样本外/成本压力）、可信度（样本数、覆盖率、缺失字段、成交模型假设）。
- 回测与模拟必须可逐信号、逐订单、逐成交、逐费用对账；策略健康度不得按单日收益判断。
- **禁止仅凭目录搬迁或静态测试代码宣称迁移完成**；删除兼容包或旧入口前，必须完成真实 Windows 全量 pytest、前端构建、API 冒烟、双数据库备份/结构核对，以及代表性选债、组合、模拟成交与复盘证据。

---

## 8. 当前迁移状态

- `backend/app`、`backend/api` 已承接 FastAPI 装配与路由职责，兼容导入路径仍保留。
- `backend/stock_analysis` 的 V1 职责仍按领域/应用/基础设施逐步拆分。
- `backend/strategy_v2` 仍需按层吸收进统一架构。
- V1/V2 策略语义、组合绑定、成交账本与复盘尚未完成全域同输入等价验收。

---

## 9. 故障排查

| 现象 | 检查项 |
|---|---|
| `ModuleNotFoundError: app` 或 `stock_analysis` | 是否在仓库根目录经 `main_fastapi.py` 启动；`backend/` 是否被误删/移动 |
| 根路径 503"前端尚未构建" | 在 `frontend/` 执行 `pnpm install --frozen-lockfile` 与 `pnpm run build` |
| 5173 可开但 API 失败 | 确认 8000 后端在运行，检查 Vite `/api` 代理与后端日志 |
| 提示已有实例运行 | 检查现有进程与 `data_cache/app.pid`；确认旧进程已退出再处理锁文件，不要并发启动 |
| SQLite locked / 数据异常 | 停止重复进程，保留数据库与 WAL/SHM 文件，先备份再排查；不要直接删除数据库文件 |
| 东财接口频繁失败 | 属熔断保护（`data_cache/source_guard.json`），新浪/腾讯自动续供；持续异常再看 `logs/` 与数据监控中心 |
| 构建或测试失败 | 保存完整终端输出与 `artifacts/verification/` 分项日志，记录 Git commit、Python、Node、pnpm 版本 |
