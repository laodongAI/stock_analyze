# V2 代码分层与模块边界

## 1. 目标目录

目标采用 frontend + backend 双边界。迁移期保留现有 server 与 stock_analysis，避免一次性移动导致 import、部署和数据访问回归。

- frontend/src/api：通用 HTTP 请求基础设施。
- frontend/src/modules/strategy-v2：V2 业务模块，包含 api、types、components、composables、stores。
- frontend/src/components：跨业务复用组件，尤其统一 K 线图。
- frontend/src/views：页面容器，不承载复杂领域规则。
- backend/strategy_v2/domain：纯领域模型、节点注册、AST 解释器。
- backend/strategy_v2/application：用例编排、事务边界、ports。
- backend/strategy_v2/infrastructure：SQLite、行情、执行和事件适配器。
- backend/strategy_v2/api：FastAPI router 与 request/response schema。
- server：V1 FastAPI 兼容入口，迁移期保留。
- stock_analysis：V1 行情/研究/交易模块，逐个适配到 V2。
- tests/strategy_v2：V2 独立领域和契约测试。

## 2. 前端规范

- Vue 3 Composition API + script setup + TypeScript，禁止新增 Options API 页面。
- 页面只负责布局和页面状态；API DTO、领域类型、状态映射下沉到业务模块。
- 复杂交互使用 composables；跨页面共享状态使用 Pinia；服务端数据以 API 为准，避免 Pinia 复制全量历史数据。
- API 使用统一 apiGet/apiPost，每个业务模块维护 request/response 类型和 DTO mapper。
- 图表通过共享 ECharts composable/组件封装，统一 resize、dispose、增量更新、窗口加载和交互事件。
- 使用稳定 key、受控表单、显式 loading/empty/error 状态；避免深层 watch 和大对象深拷贝。
- 大数据表格分页或虚拟滚动；K 线首屏有限窗口，历史按游标加载，最新数据增量更新。
- CSS 使用 scoped + design tokens，避免全局选择器污染和重复样式。

## 3. 后端规范

- Python 3.10+；领域层只用标准库和纯 Python，不导入 FastAPI、SQLite、pandas 或网络客户端。
- API 层负责 Pydantic 校验、鉴权、HTTP 状态码和 DTO 映射，不放业务规则。
- Application 层负责编排用例和事务边界，通过 Protocol/ports 注入仓储、行情和执行接口。
- Domain 层使用 dataclass、Enum、Protocol 和纯函数；对象尽量不可变，版本摘要确定性生成。
- Infrastructure 层实现 SQLite 仓储、行情数据适配器、历史/模拟成交适配器；SQL 不泄漏到领域层。
- 依赖方向单向：API → Application → Domain；Infrastructure 实现 Application/Domain 定义的 ports。
- 使用显式异常类型、结构化日志和运行 correlation id；禁止裸 except 吞异常。
- 不使用 eval/exec/dynamic import 执行策略；策略 DSL 只能调用白名单注册节点。
- 所有外部 IO 设置超时；批量查询、索引和窗口化读取；禁止 API 无界读取全量历史表。

## 4. 设计模式使用边界

| 模式 | 适用位置 | 目的 |
|---|---|---|
| Registry + Strategy | NodeRegistry / 节点 evaluator | 新增节点不修改核心解释器 |
| Composite | 表达式 AST | AND/OR/NOT 嵌套组合 |
| Specification | 规则校验/策略准入 | 复用业务条件并可解释 |
| Factory | 节点/运行时/成交适配器创建 | 隔离创建细节 |
| Ports & Adapters | Application 与基础设施 | 回测/模拟/行情/仓储可替换 |
| Repository + Unit of Work | 版本/套装/运行持久化 | 隔离 SQL 并保证事务 |
| State Machine | 版本审批、订单、运行生命周期 | 禁止非法状态跳转 |
| Event Log / Outbox | 运行决策、订单、复盘 | 审计、幂等、重启恢复 |

不为了使用模式而堆抽象。每个接口必须对应真实替换点、测试隔离点或一致性边界。

## 5. 当前首个垂直切片

已提交到 V2 分支：
- 版本化 NodeDefinition 与线程安全 NodeRegistry。
- 节点参数 JSON Schema 子集校验。
- 受限 AST evaluator：AND/OR/NOT、IN/NOT_IN、EQ/NE/GT/GTE/LT/LTE/BETWEEN。
- 三值逻辑 TRUE/FALSE/UNKNOWN；缺失特征返回 UNKNOWN。
- 表达式最大深度/节点数限制；不执行用户代码。
- 初始内置特征节点：MACD histogram、KDJ-J、volume ratio、stock/bond relative strength。
- FastAPI 节点、特征、运算符目录 API；表达式静态校验 API。
- 策略资产创建、版本追加、资产/版本历史读取 API。
- SQLite append-only 策略版本表，含父版本、依赖快照、SHA-256 内容哈希和防 UPDATE/DELETE 触发器。
- 独立 Vue 3 V2 工作台路由、菜单入口、节点目录表格和类型化 API client。
- V2 独立单元测试。

尚未实现：
- 指标计算本身的统一服务和历史数据预热。
- 完整指标计算服务与统一 point-in-time feature provider；当前静态特征目录仍需和真实指标服务逐项对齐。
- 表达式编辑器的通用节点参数 schema 动态表单和可视化 AST 编辑体验。
- 策略套装、精确绑定四类策略版本、审批和发布生命周期。
- 统一回测/模拟 runtime、订单账本和复盘。
- Windows 本地测试、浏览器交互验收和真实数据验证；当前 GitHub Actions 后端/前端 job 仍显示 failure，尚未取得日志根因。

## 6. 质量门禁

每个新增模块必须包含：
1. 单元测试（正常、边界、异常、缺失数据）。
2. 契约测试（API/仓储/执行适配器）。
3. 类型检查与 lint。
4. 性能基准（涉及行情窗口、指标计算、K 线渲染或批量查询时）。
5. 与 V1 同条件对照证据（涉及策略结果或交易执行时）。

GitHub CI 负责可重复的 Linux 测试；Windows 本地验收负责实际数据路径、SQLite、东财 GUI 依赖和运行环境。两者不可互相替代。
