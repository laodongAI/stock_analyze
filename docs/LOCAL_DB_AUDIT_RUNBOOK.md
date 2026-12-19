# 本地双 SQLite 数据库只读审计运行手册

## 目的与安全边界

本步骤用于解除总任务表 P0-05 / P6-03 的本地数据库证据阻塞。它不执行 schema migration，不创建业务表，不修改订单、成交、持仓、资金或策略数据。

项目当前源码中的默认数据库路径：

- V1 旧版 Store：`data_cache/store.db`（由 `backend/stock_analysis/store.py` 固定解析，未读取 `V1_MARKET_DB_PATH`）。
- V1 行情数据库在 V2 Composition Root 中：`V1_MARKET_DB_PATH` 环境变量；未设置时为 `data_cache/store.db`（`backend/app/strategy_v2_composition.py`）。
- V2 策略数据库：`STRATEGY_V2_DB_PATH` 环境变量；未设置时为相对进程工作目录的 `data_cache/strategy_v2.db`（`backend/app/strategy_v2_composition.py` / `backend/infrastructure/persistence/sqlite/paths.py`）。

**配置一致性检查：** 如果设置了 `V1_MARKET_DB_PATH`，必须与 V1 Store 实际 `data_cache/store.db` 指向同一文件；若不是同一文件，两个 V1 访问入口可能读写不同数据库，必须把两个路径都单独审计并报告差异。设置了 `STRATEGY_V2_DB_PATH` 时也必须审计该变量指向的真实文件，不要误审默认路径。

审计工具：`backend/infrastructure/persistence/sqlite/schema_audit.py`。它使用 SQLite 只读连接采集 schema、列、索引、外键、schema fingerprint、page/freelist、journal mode、user_version；`--row-counts` 会逐表 COUNT。备份通过 SQLite online backup API 完成，并对备份执行 integrity_check。

## Windows PowerShell 操作

请在项目根目录 `E:\\stock-analysis` 执行。先确认服务进程不会在审计过程中执行数据库迁移；在线备份允许数据库正常运行，但为了账本核对的一致性，建议先停止 FastAPI/Worker，并确认没有其他进程写入这两库。

```powershell
$ErrorActionPreference = "Stop"
$env:PYTHONPATH = "$PWD\\backend"

# 若 V2 使用默认路径：
$v1 = "data_cache\\store.db"
$v2 = "data_cache\\strategy_v2.db"

# V1_MARKET_DB_PATH 仅被 V2 Composition Root 使用；若它与 V1 Store 默认路径不同，需另外审计两个文件。
if ($env:V1_MARKET_DB_PATH) {
    $v1 = $env:V1_MARKET_DB_PATH
}

# 若设置了 STRATEGY_V2_DB_PATH，请替换上面的 $v2：
if ($env:STRATEGY_V2_DB_PATH) {
    $v2 = $env:STRATEGY_V2_DB_PATH
}

if (!(Test-Path $v1)) { throw "V1 database not found: $v1" }
if (!(Test-Path $v2)) { throw "V2 database not found: $v2" }

New-Item -ItemType Directory -Force "data_cache\\audit_backups","data_cache\\audit_reports" | Out-Null

# 分别创建一致性备份并采集 schema + 全表行数。
python -m infrastructure.persistence.sqlite.schema_audit $v1 --backup-to "data_cache\\audit_backups\\store.audit.db" --row-counts --output "data_cache\\audit_reports\\store.schema.json"
if ($LASTEXITCODE -ne 0) { throw "V1 audit failed" }

python -m infrastructure.persistence.sqlite.schema_audit $v2 --backup-to "data_cache\\audit_backups\\strategy_v2.audit.db" --row-counts --output "data_cache\\audit_reports\\strategy_v2.schema.json"
if ($LASTEXITCODE -ne 0) { throw "V2 audit failed" }

# 对两份审计副本进行 schema 和 row-count 差异报告。
python -m infrastructure.persistence.sqlite.schema_audit "data_cache\\audit_backups\\store.audit.db" "data_cache\\audit_backups\\strategy_v2.audit.db" --row-counts --output "data_cache\\audit_reports\\comparison.json"
if ($LASTEXITCODE -ne 0) { throw "Database comparison failed" }

Get-ChildItem "data_cache\\audit_reports"
```

## 需要回传的文件

请将以下三个 JSON 报告附到当前项目对话中：

- `data_cache/audit_reports/store.schema.json`
- `data_cache/audit_reports/strategy_v2.schema.json`
- `data_cache/audit_reports/comparison.json`

不要把数据库备份文件提交到 Git。备份和报告可能包含账户、策略和交易活动元数据，应按私密数据保管。

## 后续核验

拿到报告后，继续执行：

1. 核对两库 schema、表/索引/外键、行数、WAL/journal 状态和 user_version。
2. 识别 Fusion Paper、Manual Paper、V1 Run、Strategy Set Live、V2 Paper 的实际账本表和写入方。
3. 对每套账本做只读的资金/冻结资金/订单/成交/持仓/费用/FIFO 分配对账。
4. 对历史策略版本、组合、快照、回测和 Paper run 做引用完整性核验。
5. 形成备份恢复验证记录；任何迁移写入必须等 P0 审计门禁通过后才执行。

**注意：** schema 快照和行数本身不代表账本平衡。不得仅凭本报告就宣称 P0-05 或 P6-03 完成。
