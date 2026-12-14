# Backend

本目录是项目唯一的 Python 后端源码根目录。V1 与 V2 后端代码在同一 Python 源码根下组织，运行入口仍位于仓库根目录。

## 边界

- `backend/strategy_v2/domain`：纯 Python 领域层，包含版本化节点注册、受限 AST 解释器和静态类型检查。
- `backend/strategy_v2/application`：业务用例和端口接口（逐步建设）。
- `backend/strategy_v2/infrastructure`：SQLite 资产/版本仓储，以及后续行情、成交和事件适配器。
- `backend/strategy_v2/api`：FastAPI 路由与 API schema。
- `server/`：当前 V1 FastAPI 应用组装、鉴权、中间件和兼容路由。
- `stock_analysis/`：当前 V1 核心业务、行情数据、数据库和策略逻辑。

V2 API 当前由 `server/app.py` 显式挂载，以避免迁移期重复启动第二个 FastAPI 实例。V2 use cases、鉴权和部署验证齐全后，再将应用组装入口迁入 `backend/app`；保留 `server` 作为兼容导入层。

## 已实现的 V2 策略基础能力

- `GET /api/v2/strategy/nodes`：版本化节点目录。
- `GET /api/v2/strategy/features`：带静态类型的特征目录。
- `GET /api/v2/strategy/operators`：AND/OR/NOT、IN/NOT_IN、比较和 BETWEEN 运算符目录。
- `POST /api/v2/strategy/expressions/validate`：AST 静态校验，检查闭合字段集、节点版本、参数 schema、特征白名单、操作符元数和类型兼容性；策略根节点必须返回 boolean。
- `POST /api/v2/strategy/assets`：创建策略资产及首个不可变版本。
- `POST /api/v2/strategy/assets/{asset_id}/versions`：基于修改后的表达式追加新版本。
- `GET /api/v2/strategy/assets`：按策略类型分页查询资产。
- `GET /api/v2/strategy/assets/{asset_id}`、`.../versions`、`.../versions/{version}`：资产和历史版本查询。

版本记录包含表达式 JSON、元数据、节点/特征/周期依赖、父版本、创建时间和 SHA-256 内容哈希。SQLite 触发器禁止更新或删除版本记录。默认数据库为独立文件 `data_cache/strategy_v2.db`，可通过 `STRATEGY_V2_DB_PATH` 指定；不会写入 V1 的 `data_cache/store.db`。

## 运行约束

当前生产入口仍为根目录 `main_fastapi.py`。V2 不提供真实下单，不启动新后台轮询，不修改 V1 SQLite schema。尚未完成的策略套装、审批、统一回测/模拟 runtime 和复盘不会被描述为已交付。

## 开发约束

- 领域层保持纯 Python；SQL 只存在于 infrastructure。
- 通过 Protocol/ports 注入仓储、行情和执行适配器。
- 新节点必须有版本、参数 schema、输出契约、缺失值行为和单元测试。
- 表达式保存前必须通过静态校验；运行时不得执行用户 Python 代码。
- 策略版本只追加，不原位编辑；修改内容必须生成新版本。
- 新业务测试放在 `tests/strategy_v2`。
