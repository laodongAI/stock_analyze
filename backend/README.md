# Backend 服务与开发说明

`backend/` 是 Python 后端的唯一源码根目录，采用模块化单体结构。架构边界、依赖方向和迁移规则见 [ARCHITECTURE.md](ARCHITECTURE.md)；迁移状态见 [MIGRATION_INVENTORY.md](MIGRATION_INVENTORY.md)。

## 1. 目录职责

- `backend/app/`：FastAPI 应用装配、ASGI lifespan、中间件、配置和后台服务监督。
- `backend/api/`：HTTP 路由、请求/响应 DTO、鉴权和 API 适配。
- `backend/application/`：应用用例、服务编排和端口。
- `backend/domains/`：逐步提取中的领域模型和业务规则。
- `backend/infrastructure/`：SQLite、行情 Provider、缓存和外部系统适配。
- `backend/strategy_v2/`：仍在按层迁移的 V2 策略子系统，尚非最终独立架构根。
- `backend/stock_analysis/`：V1 历史业务包，仍有兼容入口和待拆分职责。
- `backend/server/`：保留的兼容模块及前端静态构建目录 `dist/`；不是新的业务代码入口。

Python 依赖清单和项目配置目前位于**仓库根目录**的 `requirements.txt`、`pyproject.toml`。不要在 `backend/` 下另建虚拟环境或维护第二份依赖清单。

## 2. 环境要求

主要开发/运行目标为 Windows 10/11：

- Python 3.11（项目声明最低 Python 3.10）。
- Git。
- 完整行情、OCR 和桌面交易辅助依赖需要 Windows 环境；`pywin32`、`pywinauto`、`pyautogui` 等组件不适用于普通 Linux 运行环境。
- Redis、MongoDB 是可选外部服务；相关功能按当前实现降级。完整服务仍以实际健康检查和日志为准。

## 3. 安装 Python 依赖（在仓库根目录执行）

PowerShell：

```powershell
# 先进入包含 main_fastapi.py、requirements.txt 的仓库根目录
cd E:\\stock-analyze

# 创建并激活虚拟环境
py -3.11 -m venv .venv
.\\.venv\\Scripts\\Activate.ps1

# 安装依赖
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

# 确认解释器来自项目虚拟环境
python --version
python -c "import sys; print(sys.executable)"
```

如果 PowerShell 阻止激活脚本，可在当前终端临时放行：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\\.venv\\Scripts\\Activate.ps1
```

也可以不激活环境，直接使用 `.venv\\Scripts\\python.exe` 执行 pip 和启动命令。

## 4. 启动 FastAPI 后端

必须从**仓库根目录**启动，使用根目录的虚拟环境：

```powershell
cd E:\\stock-analyze
.\\.venv\\Scripts\\Activate.ps1
python main_fastapi.py
```

默认监听 `127.0.0.1:8000`：

- 健康检查：<http://127.0.0.1:8000/health>
- API：<http://127.0.0.1:8000/api/...>
- 生产前端：<http://127.0.0.1:8000/>

也可用环境变量修改端口：

```powershell
$env:SA_PORT = "8001"
python main_fastapi.py
```

`main_fastapi.py` 会把仓库的 `backend/` 加入 Python 模块搜索路径，并调用 `app.worker_supervisor.main()`。不要从 `backend/` 目录直接运行该脚本，也不要使用多个 Uvicorn worker。

**单实例要求：** 后台行情同步、预警引擎、模拟策略和 WAL 维护由进程级 supervisor 管理，运行时使用 `data_cache/app.pid` 单实例锁。同一份运行数据只能启动一个完整服务进程；不要再额外启动第二个 Uvicorn 实例。

## 5. 前后端联调

先启动后端（上一节），再打开第二个 PowerShell 窗口启动前端：

```powershell
cd E:\\stock-analyze\\frontend
pnpm install --frozen-lockfile
pnpm dev
```

Vite 默认监听 <http://127.0.0.1:5173>，并将 `/api` 请求代理到 `http://127.0.0.1:8000`。因此开发联调时两个服务都必须保持运行。

## 6. 前端生产构建与服务托管

在 `frontend/` 目录运行：

```powershell
pnpm install --frozen-lockfile
pnpm run build
```

构建脚本先执行 Vue/TypeScript 类型检查，再执行 Vite 构建；产物写入 `backend/server/dist/`。FastAPI 的 `GET /` 从该目录提供 `index.html`，并挂载 `/assets` 静态资源。

若只想快速验证 Vite 构建（不执行类型检查）：

```powershell
pnpm run build:fast
```

生产使用时，构建完成后启动唯一 FastAPI 服务并访问 <http://127.0.0.1:8000/>。不要把 Vite dev server 当成生产服务。

## 7. 测试与验证命令

在仓库根目录、Python 虚拟环境已激活时：

```powershell
# 完整后端测试
python -m pytest -q

# 指定测试文件
python -m pytest tests/strategy_v2/test_strategy_file_import.py -q

# ASGI 应用装配冒烟检查
$env:PYTHONPATH = "backend;."
python -c "from app.main import create_app; app = create_app(); print('routes:', len(app.routes))"
```

在 `frontend/` 目录：

```powershell
pnpm install --frozen-lockfile
pnpm run build
```

项目提供 Windows 迁移验收脚本（从仓库根目录执行）：

```powershell
.\\scripts\\verify_migration_windows.ps1
```

脚本会记录当前提交和工具版本，执行 ASGI 装配检查、完整 pytest、前端锁文件安装及生产构建，并把分项日志写入 `artifacts/verification/windows-<timestamp>/`。只有全部命令退出码为 0 才返回成功。若前端依赖已按当前 lockfile 安装，可使用 `-SkipFrontendInstall` 跳过安装步骤。

该脚本不会替你创建 Python 虚拟环境或安装根目录 Python 依赖；运行前必须先激活并准备好 Python 环境，且安装 pnpm 9。

## 8. 数据库与运行目录边界

- V1 业务数据库：仓库根目录 `data_cache/store.db`。
- V2 策略数据库：通过 V2 配置选择的独立数据库文件（通常为 `data_cache/strategy_v2.db`）。
- 两个数据库必须保持物理独立；不要合并文件、复制表覆盖、手工改库或在未完成备份与迁移验收时运行正式迁移。
- `data_cache/`、`results/` 和日志目录属于运行数据，不是源码目录。不要提交真实账户、持仓、数据库或日志文件。

## 9. 当前迁移状态与兼容要求

后端源码仍处于迁移过程中：

- `backend/app/` 和 `backend/api/` 已承接 FastAPI 装配与路由职责，但兼容导入路径仍需保留。
- `backend/stock_analysis/` 的 V1 职责仍在按领域、应用和基础设施拆分。
- `backend/strategy_v2/` 仍需按层吸收进统一架构。
- V1/V2 策略语义、组合绑定、成交账本和复盘尚未完成全域同输入等价验收。

**禁止仅凭目录搬迁或静态测试代码宣称迁移完成。** 删除兼容包或旧入口之前，必须完成真实 Windows 环境全量 pytest、前端构建、API 冒烟、双数据库备份/结构核对，以及代表性选债、组合、模拟成交和复盘证据。

## 10. 故障排查

| 现象 | 检查项 |
|---|---|
| `ModuleNotFoundError: app` 或 `stock_analysis` | 是否在仓库根目录启动；是否通过 `main_fastapi.py` 启动；是否误删/移动 `backend/` |
| 根路径返回 503“前端尚未构建” | 进入 `frontend/` 执行 `pnpm install --frozen-lockfile` 和 `pnpm run build` |
| 5173 页面能开但 API 失败 | 确认 8000 后端正在运行，检查 Vite `/api` 代理和后端日志 |
| 服务提示已有实例运行 | 检查现有服务进程和 `data_cache/app.pid`；确认旧进程已正常退出后再处理锁文件，不要直接并发启动 |
| SQLite locked 或数据异常 | 停止重复服务进程，保留数据库及 WAL/SHM 文件，先备份再排查；不要直接删除数据库文件 |
| 构建或测试失败 | 保存完整终端输出及 `artifacts/verification/` 分项日志，并记录 Git commit、Python、Node、pnpm 版本 |

