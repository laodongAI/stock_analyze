# Backend V2

本目录是新后端架构的根包，采用分层架构和渐进迁移。

## 边界

- backend/strategy_v2/domain：纯 Python 领域层，不依赖 FastAPI、SQLite、pandas 或外部服务。
- backend/strategy_v2/application：业务用例和端口接口。
- backend/strategy_v2/infrastructure：仓储、行情、成交和事件适配器。
- backend/strategy_v2/api：FastAPI 路由与 API schema。
- server/：当前 V1 FastAPI 应用组装、鉴权、中间件和兼容路由。
- stock_analysis/：当前 V1 核心业务、行情数据、数据库和策略逻辑。

V2 API 当前由 server/app.py 显式挂载，以避免在迁移期重复启动第二个 FastAPI 实例。等 V2 use cases、鉴权和部署验证齐全后，再将应用组装入口迁入 backend/app；此时保留 server 作为兼容导入层。

## 运行约束

当前生产入口仍为根目录 main_fastapi.py。V2 节点目录 API 为只读发现接口，不提供真实下单，不启动任何新后台轮询，不改变现有 SQLite schema。

## 开发约束

- 领域层保持纯 Python。
- 通过 Protocol 注入仓储/市场数据/执行端口。
- 禁止把 SQL、HTTP request 或 FastAPI Request 放入领域对象。
- 新业务测试放在 tests/strategy_v2。
- 每次新增节点必须有版本、参数 schema、输出契约、缺失值行为和单元测试。
