# 可转债预警与交易研究系统（stock_analyze）

面向个人本机使用的可转债行情监控、风险提示、交易辅助与策略研究平台。项目采用 **Python + FastAPI + Vue 3 + SQLite**，以东方财富公开行情为主要数据入口，将实时监控、历史行情沉淀、图表分析、策略回测和交易辅助整合在一个本地 Web 应用中。

> **风险声明**：本项目用于行情观察、交易辅助和量化研究，不构成投资建议，不保证收益。回测结果不代表未来表现，也不等同于真实可成交结果。请先理解数据质量、交易成本、成交约束和策略风险，再决定是否使用。涉及真实账户、持仓、下单或 OCR 的功能尤其需要谨慎。

- **仓库**：[`laodongAI/stock_analyze`](https://github.com/laodongAI/stock_analyze)
- **当前版本**：以仓库 `pyproject.toml` 中的版本为准
- **许可证**：Apache-2.0
- **推荐环境**：Windows 10/11、Python 3.10+、Node.js 22、npm

## 目录

- [项目能力](#项目能力)
- [技术架构](#技术架构)
- [运行环境](#运行环境)
- [安装与启动](#安装与启动)
- [前端开发与生产构建](#前端开发与生产构建)
- [使用说明](#使用说明)
- [数据存储与数据源](#数据存储与数据源)
- [配置项](#配置项)
- [测试与质量检查](#测试与质量检查)
- [主要目录](#主要目录)
- [已知边界与后续完善](#已知边界与后续完善)
- [安全与运行注意事项](#安全与运行注意事项)
- [许可证](#许可证)

## 项目能力

### 1. 行情监控与预警

- 可转债及相关正股行情采集、行情列表与市场状态展示。
- 实时行情同步、缓存和失败后的本地数据回退。
- 分钟 K 线和日线的本地沉淀、增量补齐及多周期数据读取。
- 价格、指标、异动和策略条件驱动的预警能力。
- 后台行情同步、预警扫描、T+0 监控及止损监控等服务。
- 数据源诊断接口，用于排查行情列表源和行情字段异常。

### 2. 图表与技术分析

- 行情详情和多图联动分析。
- 常用技术指标、趋势、拐点、突破及市场过滤信号。
- 1、5、15、30、60 分钟及日线等周期的数据分析能力（具体可用历史深度取决于数据源和本地沉淀）。
- 图表和行情查询采用缓存、增量更新等机制降低重复请求。

### 3. 策略回测与组合研究

回测中心提供单标的、多标的及策略融合相关研究入口，主要包括：

- 日线、分钟线策略回测及交易明细、收益曲线、回撤等指标。
- 可转债标的搜索、筛选、多选和行情覆盖预检。
- 多标的共享资金组合回测：多只证券共用现金账户、持仓账本和组合净值，并支持最大持仓数、单券仓位上限和组合总仓位约束。
- 策略融合、实验比较和相关研究工具。
- 实时模拟与历史策略回归共用策略运行时：行为规则、融合策略条件、创业板指数MACD/量能闸门和分批目标仓位统一计算。
- 模拟操盘工作台提供历史逐Bar回归入口，按已完成Bar确认信号、下一可执行1分钟Bar开盘撮合，并输出收益率、最大回撤、胜率和逐笔交易原因。
- 两种模式仍需继续统一成交量参与率、部分成交、价格边界、上市首日和停牌等执行约束；统一前历史回归结果仅用于研究，不代表实盘模拟可成交结果。
- 统一架构与边界说明见 [策略实时模拟与历史回归统一架构](docs/strategy-runtime-unification.md)。
- 产品、领域模型、前后端架构和分阶段任务统一基线见 [可转债策略研究与自动模拟交易系统统一设计](docs/convertible-bond-quant-platform-design.md)；对应开发任务跟踪见 GitHub Issues [#11–#17](https://github.com/laodongAI/stock_analyze/issues)。
- 前端入口拆分为策略研究、历史策略回归和实时模拟；实时模拟内部区分自动策略与手动交易。交互设计见 [策略验证工作台 UI 设计](docs/strategy-validation-ui.md)。
- 超跌止跌反弹策略：以 15 分钟线为主要信号周期，结合前一已完成交易日的指数状态过滤、风险预算、止损、持有时间约束和移动止盈。
- 超跌反弹策略支持样本外滚动验证和交易成本压力测试入口。
- 回测成交模型考虑信号确认与下一可执行时点、手续费、滑点、停牌/不可交易状态及部分止损场景。

**重要**：当前组合回测尚未完整模拟历史盘口排队和部分成交；成交量单位、历史标的池重建及历史档案数据完整性仍有边界。不能将回测成交视为真实成交。

### 4. 可转债档案与风险信息

- 可转债基础档案、在市/退市状态及相关证券信息。
- 档案历史版本记录和按历史时点查询能力。
- 强赎、赎回、回售等事件的历史版本存储和查询接口。
- 标的池管理、成员快照及行情覆盖信息。

历史档案从系统实际观测并开始同步后逐步积累；`observed_at` 表示系统观测时间，不等同于评级或其他字段的真实生效时间。没有历史记录不能解释为历史上没有相关风险事件，也不能用当前档案值冒充历史值。

### 5. 交易辅助与运维

- 交易面板、持仓同步和相关交易辅助能力。
- 东方财富客户端 GUI 自动化及交易面板 OCR 相关模块（依赖 Windows 桌面环境和客户端状态）。
- 行为规律研究、系统运维和健康检查。
- `/health` 健康检查接口，可查看数据库、缓存/归档依赖和后台运行状态。

> 交易客户端自动化能力与行情/回测服务不是同一层能力。请在模拟或只读环境中先验证，谨慎授权真实账户操作。

## 技术架构

| 层次 | 技术/模块 | 职责 |
|---|---|---|
| 前端 | Vue 3.5、TypeScript、Vite 6 | 页面、交互和数据可视化 |
| UI | Element Plus | 表格、表单、弹窗和布局组件 |
| 图表 | ECharts 5.5 | K 线及统计图表 |
| 状态与路由 | Pinia、Vue Router | 前端状态和页面导航 |
| 后端 | Python 3.10+、FastAPI、Uvicorn | REST API、鉴权、后台服务生命周期 |
| 分析 | pandas、NumPy、SciPy | 行情处理、指标、信号与回测 |
| 存储 | SQLite（WAL） | 行情、档案、策略和运行状态的本地沉淀 |
| 可选依赖 | Redis、MongoDB | 缓存和预警归档；不可用时相关功能按实现降级 |

前后端开发代理关系：

- FastAPI 默认监听 `127.0.0.1:8000`。
- Vite 开发服务器默认监听 `127.0.0.1:5173`，将 `/api` 请求代理到 FastAPI。
- 生产构建输出到 `backend/server/dist/`，由 FastAPI 根路径提供前端页面。

## 运行环境

推荐使用 Windows 10/11。本项目依赖中包含 `pywin32`、`pywinauto` 等 Windows 桌面自动化组件；如果只运行行情分析和回测，部分模块不一定需要桌面自动化，但完整依赖安装和交易客户端集成以 Windows 为目标环境。

| 软件 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（推荐） |
| Python | 3.10 或更高版本 |
| Node.js | 22（与 CI 保持一致） |
| npm | 随 Node.js 安装 |
| Git | 用于获取和更新代码 |
| 东方财富客户端 | 仅在使用相应桌面自动化/持仓同步功能时需要 |
| Redis | 可选；缓存不可用时按实现降级 |
| MongoDB | 可选；预警归档不可用时按实现跳过 |

## 安装与启动

本项目包含 **Python 后端、Vue 前端和 Python 核心业务代码**。三个目录的职责不同，安装依赖时不要混淆：

| 目录/文件 | 作用 | 是否在这里安装环境 |
|---|---|---|
| 仓库根目录（例如 `E:\stock-analyze`） | 项目入口；存放 `main_fastapi.py`、`requirements.txt`、`pyproject.toml` | **Python 虚拟环境建在这里**，Python 依赖也在这里安装 |
| `backend/stock_analysis/` | Python 核心业务包：行情、指标、策略、回测、数据存储等 | 不单独创建虚拟环境，不在这里执行 pip 安装 |
| `backend/server/` | FastAPI 服务端：API 路由、鉴权、应用状态和后台服务 | 不单独创建虚拟环境；使用根目录的 Python 环境 |
| `frontend/` | Vue 3 + TypeScript + Vite 前端工程 | **Node.js/npm 依赖安装在这里**，执行 `npm ci` |
| `backend/server/dist/` | 前端生产构建输出目录，由 FastAPI 托管 | 不手动安装依赖；由前端构建命令生成 |

### 1. 安装基础软件

先在 Windows 安装以下软件，并确保安装后能在 PowerShell 中执行：

- **Git**：用于克隆代码。
- **Python 3.11（推荐）**：项目最低要求 Python 3.10；建议使用 3.11，与 CI 测试版本一致。安装时勾选将 Python 加入 PATH，或确保 `py` 启动器可用。
- **Node.js 22 LTS**：安装 Node.js 后会同时安装 npm。
- **东方财富客户端**：只有使用客户端 GUI 自动化、持仓同步或 OCR 等功能时才需要。

检查安装是否成功：

```powershell
git --version
py -3.11 --version
node --version
npm --version
```

如果 `py -3.11` 不可用，请先安装 Python 3.11，或将下面命令中的版本替换为本机已安装且不低于 3.10 的版本。

### 2. 下载项目并进入仓库根目录

在 PowerShell 中执行：

```powershell
git clone https://github.com/laodongAI/stock_analyze.git
cd stock_analyze
```

如果代码已经下载到其他位置，例如 `E:\stock-analyze`，则进入实际目录：

```powershell
cd E:\stock-analyze
```

**以下 Python 环境创建、Python 依赖安装和后端启动命令，都要求当前目录是仓库根目录。** 可以用下面命令确认：

```powershell
Get-Location
Test-Path .\requirements.txt
Test-Path .\main_fastapi.py
```

后两条命令都应返回 `True`。如果返回 `False`，说明当前不在项目根目录，请先切换到包含 `requirements.txt` 和 `main_fastapi.py` 的目录。

### 3. 在项目根目录创建 Python 虚拟环境

**这一步不要进入 `frontend/`、`backend/server/` 或 `backend/stock_analysis/`。** 保持当前目录为仓库根目录，执行：

```powershell
# 当前目录：stock_analyze 项目根目录
py -3.11 -m venv .venv

# 激活根目录下的虚拟环境
.\.venv\Scripts\Activate.ps1

# 更新 pip
python -m pip install --upgrade pip

# 从根目录的 requirements.txt 安装后端及项目依赖
python -m pip install -r requirements.txt
```

激活成功后，PowerShell 提示符前通常会出现 `(.venv)`。也可以检查 Python 路径：

```powershell
python --version
python -c "import sys; print(sys.executable)"
```

输出的 Python 路径应指向当前项目的 `.venv\Scripts\python.exe`，而不是系统全局 Python。

如果 PowerShell 提示禁止执行激活脚本，只需在**当前 PowerShell 窗口**临时放行后重新激活：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

如果不希望激活虚拟环境，也可以直接使用虚拟环境解释器执行安装和启动，例如：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main_fastapi.py
```

### 4. 在 frontend 目录安装 Node.js 依赖

Python 依赖安装完成后，再安装前端依赖。前端有自己独立的 `package.json` 和 `package-lock.json`，因此需要进入 `frontend/`：

```powershell
# 从项目根目录进入前端目录
cd frontend

# 按 package-lock.json 安装锁定版本
npm ci
```

安装完成后，前端依赖位于 `frontend/node_modules/`。**不要在项目根目录执行 npm ci，也不要在 frontend 目录执行 pip install。**

### 5. 启动后端服务（终端一）

后端使用项目根目录的 Python 虚拟环境。先回到仓库根目录，再启动：

```powershell
cd ..
# 确认当前目录是项目根目录，且提示符前有 (.venv)
python main_fastapi.py
```

如果新开了终端，需要重新激活虚拟环境：

```powershell
cd E:\stock-analyze
.\.venv\Scripts\Activate.ps1
python main_fastapi.py
```

默认地址：

- 后端 API / 健康检查：http://127.0.0.1:8000/health
- 生产模式 Web 页面：http://127.0.0.1:8000/

首次启动会创建或初始化项目根目录下的 `data_cache/` 数据目录，并启动行情同步、预警等后台服务。首次行情同步和交易日历加载可能需要等待。

**必须通过 `python main_fastapi.py` 启动完整服务，不要自行使用多个 Uvicorn worker。** 后台预警引擎、去重状态和部分服务是进程级单例，多 worker 可能导致重复后台任务或状态不一致。

### 6. 开发模式启动前端（终端二）

保留后端终端继续运行。另开一个 PowerShell 窗口，进入前端目录：

```powershell
cd E:\stock-analyze\frontend
npm run dev
```

访问：

- 前端开发页面：http://127.0.0.1:5173/
- 前端发出的 `/api` 请求会由 Vite 代理到 http://127.0.0.1:8000，因此**后端和前端两个终端必须同时运行**。

开发模式下，修改 `frontend/src/` 中的页面代码后，Vite 会自动刷新；通常不需要重新构建生产文件。

### 7. 首次部署完成后的目录结构

完成上述步骤后，关键目录大致如下：

```text
stock_analyze/                 # 仓库根目录；Python 环境和后端启动位置
├─ .venv/                      # Python 虚拟环境（在根目录创建）
├─ main_fastapi.py             # 从根目录启动后端
├─ requirements.txt            # Python 依赖清单（根目录安装）
├─ pyproject.toml
├─ backend/stock_analysis/             # Python 核心业务代码，不单独安装环境
├─ backend/server/                     # FastAPI 服务端代码
│  └─ dist/                    # 前端生产构建输出
└─ frontend/                   # Vue 前端工程
   ├─ node_modules/            # npm ci 在此目录安装
   ├─ package.json
   └─ src/
```

`.venv/` 和 `frontend/node_modules/` 都是本机依赖目录，不需要提交到 Git。
## 前端开发与生产构建

在 `frontend/` 目录执行：

```powershell
# 类型检查 + 生产构建
npm run build

# 仅执行 Vite 构建（不包含 vue-tsc 类型检查）
npm run build:fast

# 本地预览 Vite 构建结果
npm run preview
```

`npm run build` 会将产物输出到项目根目录的 `backend/server/dist/`，供 FastAPI 提供页面。该目录在仓库中已有构建产物；重新构建会清空并重新生成它。请确认目标工作区和发布流程允许后再执行，不要用构建结果覆盖需要保留的部署产物。

## 使用说明

启动系统后，按页面导航进入相应模块：

| 页面 | 主要用途 |
|---|---|
| 预警中心 | 查看市场行情、监控结果和预警信息 |
| 图表详情 | 查看证券 K 线、指标和联动分析 |
| 交易下单 | 交易辅助面板；使用前确认账户和交易环境 |
| 持仓同步 | 查看/同步交易客户端持仓信息 |
| 策略回测 | 配置标的、运行策略、查看交易明细和回测指标 |
| 强势扫描 | 开盘筛选候选转债，查看每次扫描的完整实验档案、人工反馈和后续走势 |
| 波动规律研究 | 研究证券价格波动和行为规律 |
| 系统运维 | 查看服务、行情数据源及运行状态 |


### 可转债开盘强势扫描与实验留档

进入左侧导航的“强势扫描”，运行后系统会自动保存一次完整实验记录。每次扫描的记录独立保存，不会覆盖之前的结果。

每个实验档案包括：

- **扫描元信息**：扫描日期、开始/结束时间、算法版本、Git 提交版本、扫描池数量、有效评分数量和 Top N 数量。
- **算法配置**：因子权重、评分区间、MACD 参数、入选阈值、数据窗口及信号确认时刻。
- **全池标的明细**：不只保存入选的 Top 10；所有扫描过的转债都会保留，包括缺少行情、缺少映射和未达到评分条件的原因。
- **原始输入数据**：转债/正股 15 分钟 Bar、指数日线、数据源周期（15 分钟原始或 5 分钟重采样）、成交量元数据和数据校验 SHA-256。
- **因子计算结果**：开盘涨幅、相对成交量、前两日收益、MACD 动能、正股联动、市场环境、覆盖率和综合分。
- **信号后的结果评价**：可点击“更新后续表现评价”，记录 10:00、10:30、11:30、14:00、15:00 等观察点、当日最大有利/不利波动和下一交易日收盘表现。后续行情单独保存，不会改写当时的信号输入或评分。
- **人工反馈**：对每只标的标注“选得准确、误选、漏选、数据异常、其他”，并补充文字说明；反馈会随实验包导出。

原始信号输入严格截断在上海时间 09:45 首根 15 分钟 Bar 完成时刻；后续行情只用于事后评价。扫描只读取本地数据库，不会对全市场逐券触发网络抓取。

实验记录保存在项目本地 SQLite 数据库 `data_cache/store.db`，相关表为 `strength_scan_run`、`strength_scan_item` 和 `strength_scan_feedback`。原始数据以压缩 JSON 保存，并提供 SHA-256 校验值。

可通过页面“导出完整实验包 JSON”下载记录。将 JSON 文件上传到 ChatGPT，并说明你认为哪些标的选得对、哪些漏掉或误选，我就可以根据当时的输入数据、算法版本、评分细节、后续行情和人工反馈进行复盘与优化。请注意：实验包可能较大，应妥善保存在本地；不要公开分享含有个人账户或其他敏感数据的文件。

主要 API：

| API | 用途 |
|---|---|
| `GET /api/strength-scan/readiness` | 本地行情和正股映射覆盖率 |
| `GET /api/strength-scan?top_n=10` | 执行扫描并自动留档 |
| `GET /api/strength-scan/runs` | 历史实验列表 |
| `GET /api/strength-scan/runs/{run_id}` | 查看实验结果 |
| `GET /api/strength-scan/runs/{run_id}/export` | 导出完整实验包 |
| `POST /api/strength-scan/runs/{run_id}/evaluate` | 更新后续行情评价 |
| `POST /api/strength-scan/runs/{run_id}/feedback` | 保存单只标的人工反馈 |

### 超跌止跌反弹策略

回测中心的“超跌止跌反弹”入口面向可转债短线研究：

- 主周期：15 分钟；指数日线作为市场状态过滤辅助。
- 关注近期低位区域、超跌动能和结构性止跌确认。
- 默认止损不超过 2%，并结合账户风险预算限制仓位。
- 弱势市场缩小仓位，极弱市场不新开仓。
- 支持反弹失败退出、最长持有时间和移动止盈。
- 组合模式允许选择多只转债共用资金池，并查看组合及分券结果。
- 回测后可运行滚动样本外验证和成本压力测试。

策略参数和回测结果应以页面实际返回为准。止损是策略触发规则，不是亏损上限保证；跳空、停牌、流动性不足等情况可能导致实际亏损超过设定比例。

## 数据存储与数据源

### 数据来源

- 东方财富公开行情接口：实时列表、K 线和分时数据等。
- AkShare：用于部分证券数据及相关数据适配。
- 其他数据适配模块：按具体功能使用相应数据源。

外部数据源的接口字段、可用历史长度、访问频率和返回口径可能变化。系统包含多主机回退、超时、重试、缓存及本地数据回退，但这些机制不能保证外部数据源始终可用或数据完整。

### 本地数据目录

运行数据默认放在项目根目录的 `data_cache/`，其中包括：

- `store.db`：SQLite 主数据库（WAL 模式），保存行情、证券档案、快照和其他业务数据。
- `app.pid`：单实例运行锁等运行状态。
- 其他缓存或数据源沉淀文件。

回测输出和图表默认放在 `results/`。日志可能写入日志目录或日志文件，具体由运行配置决定。

上述目录已列入 `.gitignore`，不应将真实账户数据、持仓信息、OCR 内容、数据库、缓存和日志提交到公共仓库。升级代码前请自行做好重要数据的独立备份；不要把删除运行目录当作常规升级步骤。

## 配置项

常用环境变量如下：

| 环境变量 | 默认值 | 说明 |
|---|---:|---|
| `SA_PORT` | `8000` | FastAPI 服务监听端口 |
| `STOCK_FETCH_INITIAL_BARS` | `100` | 本地无分钟线沉淀时首拉目标 K 线根数 |
| `STOCK_FETCH_OVERLAP_BARS` | `2` | 增量抓取回看根数，用于覆盖最后一根边界数据 |
| `STOCK_FETCH_MAX_GAP_BARS` | `2000` | 缺口超过该值时转为全量可得历史回补 |
| `STOCK_FETCH_MINUTE_TTL` | `10` | 分钟线缓存 TTL（秒） |

PowerShell 临时设置示例：

```powershell
$env:SA_PORT = "8000"
$env:STOCK_FETCH_INITIAL_BARS = "160"
python main_fastapi.py
```

环境变量只对当前终端会话及其启动的进程生效。调整抓取参数会影响首次数据拉取量、网络访问和本地存储增长，应结合机器资源与数据源限制设置。

## 测试与质量检查

### 后端测试

在项目根目录、虚拟环境已激活时：

```powershell
python -m pytest
```

只运行某一类测试：

```powershell
python -m pytest tests/test_oversold_rebound.py
python -m pytest tests/test_oversold_rebound_portfolio.py
python -m pytest tests/test_portfolio_shared_cash.py
python -m pytest tests/test_dynamic_backtest_universe.py
```

### 前端类型检查与构建

```powershell
cd frontend
npm ci
npm run build
```

### 后端目录迁移验证

迁移后的 `backend/server` 和 `backend/stock_analysis` 由统一的 `backend/` Python 源码根加载。运行完整验证：

```powershell
.\scripts\verify_backend_layout.ps1
```

验证通过后，再执行带清理开关的命令，删除根目录的旧 `server/` 和 `stock_analysis/`：

```powershell
.\scripts\verify_backend_layout.ps1 -CleanupLegacy
```

清理脚本会先验证模块实际从 `backend/` 导入、执行完整 pytest 和前端构建；任何一步失败或旧目录存在本地修改，都会中止清理。

### CI

GitHub Actions 在推送到 `main` 或针对 `main` 的 Pull Request 时运行：

- Ubuntu 后端测试：安装依赖并执行 `python -m pytest`。
- Ubuntu 前端检查：执行 `pnpm install --frozen-lockfile` 和 `pnpm run build`。

以 GitHub Actions 页面显示的最新提交运行结果为准；本地通过不代表远端 CI 已通过。

## 主要目录

```text
stock_analyze/
├─ main.py                       # 命令行分析与回测入口
├─ main_fastapi.py               # Web 服务入口（推荐）
├─ pyproject.toml                # Python 项目与工具配置
├─ requirements.txt              # Python 依赖锁定
├─ backend/stock_analysis/               # 行情、指标、策略、回测、存储等核心逻辑
│  ├─ data.py                    # 行情数据源与抓取
│  ├─ bonds.py                   # 可转债数据与档案
│  ├─ store.py                   # SQLite 本地沉淀
│  ├─ backtest.py                # 单标的回测引擎
│  ├─ portfolio.py               # 多标的共享资金组合引擎
│  ├─ oversold_rebound.py        # 超跌反弹策略
│  └─ strategy_fusion.py         # 策略融合相关逻辑
├─ backend/server/                       # FastAPI 应用、鉴权、路由和服务生命周期
│  ├─ app.py
│  ├─ state.py
│  ├─ routers/
│  └─ dist/                      # Vue 生产构建产物
├─ frontend/                     # Vue 3 + TypeScript 前端
│  ├─ src/
│  ├─ package.json
│  └─ vite.config.ts
├─ scripts/                      # 性能基准、诊断等脚本
├─ tests/                        # 后端自动化测试
├─ data_cache/                   # 运行时数据库与行情缓存（本地生成，不入库）
└─ results/                      # 回测结果与图表（本地生成，不入库）
```

## 已知边界与后续完善

项目持续演进中。以下事项需要在理解回测结果时特别留意：

1. **部分成交与盘口排队**：当前组合回测没有完整模拟历史盘口深度、排队顺序和部分成交；不能据此估算精确实盘成交量。
2. **成交量单位**：行情源成交量字段需要按证券类型、周期和来源持续校验；未确认的单位不应直接用于成交参与率假设。
3. **历史动态标的池**：系统已有标的池管理、成员快照和档案历史能力，但不能据此认为所有历史日期的全市场成员都已完整重建。缺少历史快照或历史档案证据时，不应使用当前状态回填过去。
4. **档案历史语义**：档案历史是系统观测版本，不必然等于业务字段的真实生效历史；强赎等事件记录不完整时，空记录不代表无风险。
5. **极端行情与止损**：跳空、停牌、涨跌停、流动性枯竭和数据延迟都可能使实际退出价偏离回测假设，单笔亏损可能超过策略止损比例。
6. **实盘适用性**：策略在完成更广泛的真实数据验证、样本外评估、成本敏感性分析和人工复核前，应仅用于研究或模拟验证。

## 安全与运行注意事项

- 默认只监听本机回环地址 `127.0.0.1`，不要未经鉴权、网络隔离和安全评估就暴露到公网或局域网。
- 不要把券商账号、密码、Cookie、访问令牌、真实持仓截图、OCR 日志或个人信息提交到 Git。
- 交易客户端自动化可能产生真实下单或持仓变更影响；请先使用模拟环境验证，确认每一步操作和风控限制。
- 后台服务采用单实例设计。不要通过多个进程或多个 worker 重复启动同一套服务。
- 停止服务请使用启动终端的正常中断流程；避免强制结束进程导致 SQLite WAL 或运行锁状态需要人工排查。
- 升级前先检查 Git 工作区状态，并独立备份重要本地数据；不要删除 `data_cache/`、`results/` 或覆盖已有 `backend/server/dist/`，除非已确认这些内容可以重建或已有备份。

## 许可证

本项目采用 [Apache License 2.0](LICENSE)。
