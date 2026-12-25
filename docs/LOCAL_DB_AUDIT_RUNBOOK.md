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

请在项目根目录 E:\\stock-analysis 执行。先停止 FastAPI/Worker，并确认没有其他进程写入数据库。以下命令只做 SQLite online backup、只读 schema/row-count 采集和 PostgreSQL 只读查询；不运行 migration runner，不执行任何 DDL。

~~~powershell
$ErrorActionPreference = "Stop"
$env:PYTHONPATH = "$PWD\\backend"

# V1 Store 当前固定使用 data_cache/store.db。
$v1Store = (Resolve-Path "data_cache\\store.db").Path

# V1_MARKET_DB_PATH 只被 V2 Composition Root 用作 V1 行情库路径。
# 若它与 V1 Store 不同，必须将两个文件分别审计。
$v1Market = $v1Store
if ($env:V1_MARKET_DB_PATH) {
    if ([System.IO.Path]::IsPathRooted($env:V1_MARKET_DB_PATH)) {
        $v1Market = (Resolve-Path $env:V1_MARKET_DB_PATH).Path
    } else {
        $v1Market = (Resolve-Path (Join-Path $PWD $env:V1_MARKET_DB_PATH)).Path
    }
}

$v2Configured = "data_cache\\strategy_v2.db"
if ($env:STRATEGY_V2_DB_PATH) {
    $v2Configured = $env:STRATEGY_V2_DB_PATH
}
if ([System.IO.Path]::IsPathRooted($v2Configured)) {
    $v2 = (Resolve-Path $v2Configured).Path
} else {
    $v2 = (Resolve-Path (Join-Path $PWD $v2Configured)).Path
}

New-Item -ItemType Directory -Force "data_cache\\audit_backups","data_cache\\audit_reports" | Out-Null

# 1. V1 Store 必须独立审计。
python -m infrastructure.persistence.sqlite.schema_audit $v1Store --backup-to "data_cache\\audit_backups\\store.audit.db" --row-counts --output "data_cache\\audit_reports\\store.schema.json"
if ($LASTEXITCODE -ne 0) { throw "V1 Store audit failed" }

# 2. 若 V1_MARKET_DB_PATH 与 V1 Store 不同，额外审计其真实文件。
$v1MarketDiffers = [System.StringComparer]::OrdinalIgnoreCase.Compare(
    [System.IO.Path]::GetFullPath($v1Store),
    [System.IO.Path]::GetFullPath($v1Market)
) -ne 0
if ($v1MarketDiffers) {
    python -m infrastructure.persistence.sqlite.schema_audit $v1Market --backup-to "data_cache\\audit_backups\\v1_market.audit.db" --row-counts --output "data_cache\\audit_reports\\v1_market.schema.json"
    if ($LASTEXITCODE -ne 0) { throw "V1 market audit failed" }
}

# 3. V2 Strategy DB 独立审计。
python -m infrastructure.persistence.sqlite.schema_audit $v2 --backup-to "data_cache\\audit_backups\\strategy_v2.audit.db" --row-counts --output "data_cache\\audit_reports\\strategy_v2.schema.json"
if ($LASTEXITCODE -ne 0) { throw "V2 audit failed" }

# 4. 输出 Store 与 V2 对照；若 V1 行情库不同，再额外输出 Store/Market 对照。
python -m infrastructure.persistence.sqlite.schema_audit "data_cache\\audit_backups\\store.audit.db" "data_cache\\audit_backups\\strategy_v2.audit.db" --row-counts --output "data_cache\\audit_reports\\comparison_store_vs_strategy_v2.json"
if ($LASTEXITCODE -ne 0) { throw "Store/V2 comparison failed" }

if ($v1MarketDiffers) {
    python -m infrastructure.persistence.sqlite.schema_audit "data_cache\\audit_backups\\store.audit.db" "data_cache\\audit_backups\\v1_market.audit.db" --row-counts --output "data_cache\\audit_reports\\comparison_store_vs_v1_market.json"
    if ($LASTEXITCODE -ne 0) { throw "Store/V1 market comparison failed" }
}

# 5. 生成本地 PostgreSQL migration 文件的预期 SHA256。
# runner 对每个 SQL 文件先 strip()，再计算 SHA256；这里保持相同算法。
@'
from pathlib import Path
import hashlib, json
root = Path("backend/infrastructure/persistence/postgres/migrations")
rows = []
for path in sorted(root.glob("*.sql")):
    sql = path.read_text(encoding="utf-8").strip()
    rows.append({
        "name": path.name,
        "version": int(path.name[:4]),
        "checksum": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
    })
print(json.dumps(rows, ensure_ascii=False, indent=2))
'@ | python - | Out-File -Encoding utf8 "data_cache\\audit_reports\\postgres_expected_migrations.json"

Get-ChildItem "data_cache\\audit_reports"
~~~

## PostgreSQL 只读状态核验

PostgreSQL migration runner 的 apply() 会创建 audit.schema_migrations 并执行尚未应用的迁移；**本次严禁运行 migration_runner.apply() 或任何 migration 命令**。只读取当前数据库状态。

如果 SA_POSTGRES_DSN 未设置，记录“本机未配置 PostgreSQL DSN”，不要据此推断数据库为空或迁移未执行。

若已配置 DSN 且安装 PostgreSQL client tools，在 PowerShell 执行：

~~~powershell
if (!$env:SA_POSTGRES_DSN) {
    Write-Host "SA_POSTGRES_DSN 未配置；PostgreSQL 实际状态仍为未知。"
} else {
    psql "$env:SA_POSTGRES_DSN" -X -v ON_ERROR_STOP=1 -c "BEGIN READ ONLY; SELECT current_database() AS database_name, current_user AS database_user, current_setting('server_version') AS server_version, current_schema() AS current_schema; SELECT to_regclass('audit.schema_migrations') AS migration_table; COMMIT;" |
        Tee-Object "data_cache\\audit_reports\\postgres_connection_and_migration_table.txt"

    # 仅当上一步确认 audit.schema_migrations 存在时再执行。
    psql "$env:SA_POSTGRES_DSN" -X -v ON_ERROR_STOP=1 -c "BEGIN READ ONLY; SELECT version,name,checksum,applied_at FROM audit.schema_migrations ORDER BY version; COMMIT;" |
        Tee-Object "data_cache\\audit_reports\\postgres_applied_migrations.txt"

    # 用户 schema、列、索引和约束清单；排除 PostgreSQL 系统 schema。
    psql "$env:SA_POSTGRES_DSN" -X -v ON_ERROR_STOP=1 -c "BEGIN READ ONLY; SELECT table_schema,table_name,column_name,data_type,is_nullable,column_default FROM information_schema.columns WHERE table_schema NOT IN ('pg_catalog','information_schema') ORDER BY table_schema,table_name,ordinal_position; SELECT schemaname,tablename,indexname,indexdef FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog','information_schema') ORDER BY schemaname,tablename,indexname; SELECT n.nspname AS schema_name,c.relname AS table_name,con.conname,pg_get_constraintdef(con.oid) AS definition FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') ORDER BY n.nspname,c.relname,con.conname; COMMIT;" |
        Tee-Object "data_cache\\audit_reports\\postgres_schema_inventory.txt"
}
~~~

将 postgres_applied_migrations.txt 中的 version/name/checksum 与 postgres_expected_migrations.json 对照。checksum 不匹配、版本缺口、未知迁移、迁移表不存在或 DSN 未配置都必须明确记录为未核验/阻塞，不得自动修复。

可选：如果安装 pg_dump，可使用 pg_dump --schema-only --no-owner --no-privileges 导出 schema；不要执行 restore。

## 需要回传的文件

请将以下三个 JSON 报告附到当前项目对话中：

- `data_cache/audit_reports/store.schema.json`
- `data_cache/audit_reports/strategy_v2.schema.json`
- `data_cache/audit_reports/comparison_store_vs_strategy_v2.json`
- 若 V1_MARKET_DB_PATH 与 V1 Store 不同：`v1_market.schema.json` 和 `comparison_store_vs_v1_market.json`
- `postgres_expected_migrations.json`
- `postgres_connection_and_migration_table.txt`
- `postgres_applied_migrations.txt`（仅在 audit.schema_migrations 存在时）
- `postgres_schema_inventory.txt`

不要把数据库备份文件提交到 Git。备份和报告可能包含账户、策略和交易活动元数据，应按私密数据保管。

## 后续核验

拿到报告后，继续执行：

1. 核对两库 schema、表/索引/外键、行数、WAL/journal 状态和 user_version。
2. 识别 Fusion Paper、Manual Paper、V1 Run、Strategy Set Live、V2 Paper 的实际账本表和写入方。
3. 对每套账本做只读的资金/冻结资金/订单/成交/持仓/费用/FIFO 分配对账。
4. 对历史策略版本、组合、快照、回测和 Paper run 做引用完整性核验。
5. 形成备份恢复验证记录；任何迁移写入必须等 P0 审计门禁通过后才执行。

**注意：** schema 快照和行数本身不代表账本平衡。不得仅凭本报告就宣称 P0-05 或 P6-03 完成。
