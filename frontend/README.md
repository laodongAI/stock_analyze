# Frontend 服务与开发说明

本目录是 stock_analyze 的 Vue 3 + TypeScript + Vite 前端工程。前端依赖和构建命令均在本目录执行；Python 依赖和 FastAPI 服务由仓库根目录/ `backend/` 管理。

## 1. 技术栈与环境

- Node.js 22
- pnpm 9（CI 使用 pnpm 9 和 `pnpm-lock.yaml`）
- Vue 3、TypeScript、Vue Router、Pinia
- Element Plus、ECharts、KLineCharts
- Vite 6

请使用 pnpm，不要使用 npm 安装依赖：仓库提交的是 `pnpm-lock.yaml`，没有 `package-lock.json`。使用 npm 安装会造成依赖锁定不一致。

## 2. 安装 pnpm 与前端依赖

先安装 Node.js 22，再在 PowerShell 中检查版本：

```powershell
node --version
npm --version
```

安装 pnpm 9：

```powershell
npm install --global pnpm@9
pnpm --version
```

进入前端目录并按 lockfile 安装：

```powershell
cd E:\\stock-analyze\\frontend
pnpm install --frozen-lockfile
```

首次安装会创建 `node_modules/`。日常更新代码后，如果 lockfile 没有变化，不需要重复安装；若依赖清单或 lockfile 变化，再执行上述安装命令。

## 3. 开发模式启动

开发模式需要同时运行 FastAPI 后端和 Vite 前端。

**终端一：启动后端**

```powershell
cd E:\\stock-analyze
.\\.venv\\Scripts\\Activate.ps1
python main_fastapi.py
```

后端默认地址：<http://127.0.0.1:8000>。

**终端二：启动前端**

```powershell
cd E:\\stock-analyze\\frontend
pnpm dev
```

前端默认地址：<http://127.0.0.1:5173>。

Vite 配置已将 `/api` 代理到 `http://127.0.0.1:8000`。开发时浏览器访问 5173，API 请求由 Vite 转发到后端。若只启动前端而没有启动后端，页面可能加载成功，但需要服务端数据的功能会请求失败。

如需更换端口，请修改 `vite.config.ts` 并同步检查后端地址和代理配置；当前默认端口为 5173/8000。

## 4. 构建命令

所有命令在 `frontend/` 目录执行：

```powershell
# Vue/TypeScript 类型检查 + Vite 生产构建（推荐）
pnpm run build

# 只执行 Vite 构建，不执行 vue-tsc 类型检查
pnpm run build:fast

# 本地预览已构建的静态前端
pnpm run preview
```

脚本定义：

| 命令 | 实际动作 |
|---|---|
| `pnpm dev` | 启动 Vite 开发服务器 |
| `pnpm run build` | `vue-tsc --noEmit && vite build` |
| `pnpm run build:fast` | `vite build` |
| `pnpm run preview` | 启动 Vite preview 服务 |

Vite 生产输出目录配置为 `../backend/server/dist/`。构建会清空并重新生成该目录，因此请确保没有需要保留的本地构建产物或未备份文件。

## 5. 生产启动方式

生产环境不通过 Vite dev server 提供页面。推荐流程：

1. 在 `frontend/` 安装依赖并执行 `pnpm run build`。
2. 确认 `../backend/server/dist/index.html` 已生成。
3. 回到仓库根目录，激活 Python 虚拟环境并启动 FastAPI：

```powershell
cd E:\\stock-analyze
.\\.venv\\Scripts\\Activate.ps1
python main_fastapi.py
```

4. 浏览器访问 <http://127.0.0.1:8000/>。

FastAPI 从 `backend/server/dist/` 提供首页和静态资源。若首页返回 503 且提示前端尚未构建，请重新执行前端生产构建。

## 6. 代码目录

- `src/`：页面、组件、路由、状态管理和前端业务代码。
- `public/`：Vite 原样复制的静态资源（如有）。
- `package.json`：前端依赖和 npm scripts。
- `pnpm-lock.yaml`：CI/本地统一使用的依赖锁文件。
- `vite.config.ts`：开发服务器端口、API 代理、别名和生产输出目录。
- `node_modules/`：本地安装目录，不提交到 Git。

## 7. 验证与常见问题

推荐在提交前执行：

```powershell
cd E:\\stock-analyze\\frontend
pnpm install --frozen-lockfile
pnpm run build
```

| 现象 | 处理 |
|---|---|
| `pnpm: command not found` | 执行 `npm install --global pnpm@9`，重新打开终端并检查 PATH |
| frozen lockfile 检查失败 | 检查 `package.json` 与 `pnpm-lock.yaml` 是否同步；不要改用 npm 绕过锁文件 |
| 类型检查失败 | 根据 `vue-tsc` 报错修复类型；不要用 `build:fast` 代替正式验收 |
| 页面能打开但接口报错 | 确认 FastAPI 在 127.0.0.1:8000 运行；检查 Vite `/api` proxy |
| FastAPI 首页提示未构建 | 确认构建输出在 `backend/server/dist/index.html` |
| 构建后旧页面仍显示 | 强制刷新浏览器并检查静态资源请求；确认 FastAPI 使用的是当前工作区的 dist |

完整后端环境、双数据库约束、FastAPI 启动和 Windows 验收流程见 [Backend 服务与开发说明](../backend/README.md)。
