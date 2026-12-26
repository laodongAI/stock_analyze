# 本机数据库服务管理与只读审计

本目录仅用于本机 Windows 开发环境。

## 已知 MySQL 配置

- Server: D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe
- Option file: F:\mysql_data\my.ini
- Data directory: F:\mysql_data\Data
- Port: 3306
- Error log option: DESKTOP-TN903P3.err

_common.ps1 只解析 my.ini 的 [mysqld] / [server] 配置段，忽略 [client] 等段落。因此不同段中的两个 port=3306 不会被误判为重复；同一服务段中的重复选项会在状态报告中显示。

## MySQL

运行以下命令：

    .\scripts\db\status_mysql.ps1
    .\scripts\db\start_mysql.ps1
    .\scripts\db\stop_mysql.ps1

启动使用 --defaults-file，不重复启动已识别的目标进程；端口被其他 PID 占用时拒绝启动。停止只通过 mysqladmin shutdown 请求正常关闭，不使用 Stop-Process -Force。默认交互式提示 root 密码；如已配置 mysql_config_editor login-path，可传入 -LoginPath 名称。

## 统一服务管理

    .\scripts\db\manage_database_services.ps1 -Action status
    .\scripts\db\manage_database_services.ps1 -Action start
    .\scripts\db\manage_database_services.ps1 -Action stop

MySQL 使用上述精确路径。MongoDB / Redis 当前只自动识别名称匹配的 Windows 服务（MongoDB、Redis、Memurai）；不会猜测用户本机脚本路径，也不会按端口强制结束进程。服务名不同时可显式传入：

    .\scripts\db\manage_database_services.ps1 -Action start -MongoServiceName "实际 MongoDB 服务名" -RedisServiceName "实际 Redis 服务名"

如果 MongoDB 或 Redis 不是 Windows 服务，管理器会报告未配置或 LISTENING_UNMANAGED 并跳过。需先审查既有 .bat/.cmd/.ps1 管理脚本，再将真实路径和参数契约纳入，不能自动执行未知脚本。

启动顺序：MySQL → MongoDB → Redis。停止顺序：Redis → MongoDB → MySQL。停止数据库前应先人工停止使用它们的应用进程。

## 只读环境审计

可选配置 MySQL 审计 login-path（在本机执行，按 MySQL 客户端提示输入密码，不要把密码放在命令行）：

    & "D:\Program Files\MySQL\MySQL Server 8.3\bin\mysql_config_editor.exe" set --login-path=stock-analyze-audit --host=127.0.0.1 --user=只读审计账号 --password

建议该账号只有读取 information_schema 和目标库元数据所需权限。然后执行：

    .\scripts\db\audit_database_environment.ps1

MongoDB 使用 mongosh 读取 listDatabases/hello 元数据；Redis 使用 redis-cli INFO 与 DBSIZE，不读取 key 名称和值。客户端缺失或认证失败会明确标记为跳过/失败，不会输出凭据。

报告：
- data_cache/database_audit/database_environment_audit.json
- data_cache/database_audit/database_environment_audit.txt

脚本不创建数据库/表，不运行迁移，不改 SQLite，不执行 PostgreSQL 操作。


## MongoDB 7.0 / Redis 3.2.100（显式路径与非服务进程）

默认路径来自用户提供的本机安装位置：

- MongoDB Server：D:\Program Files\MongoDB\Server\7.0\bin\mongod.exe
- MongoDB 配置：D:\Program Files\MongoDB\Server\7.0\bin\mongod.cfg
- MongoDB Shell：D:\Program Files\MongoDB\Server\7.0\bin\mongosh.exe（如未安装在此路径，可用 -MongoShellExe 指定）
- Redis Server：D:\tools\Redis-x64-3.2.100\redis-server.exe
- Redis CLI：D:\tools\Redis-x64-3.2.100\redis-cli.exe
- Redis 配置：优先自动识别安装目录中的 `redis.windows.conf`、`redis.conf`、`redis.windows-service.conf`；若都不存在，运行 `ensure_redis_config.ps1` 创建本地配置。

审计使用 MongoDB/Redis 的绝对路径，不依赖 PATH。MongoDB 通过目标 mongod.exe --version 获取版本，并从 mongod.cfg 读取端口；mongosh 可用且服务监听时，只查询 listDatabases(nameOnly) 和 hello 元数据。Redis 通过同目录 redis-cli.exe 查询 INFO server、INFO persistence、DBSIZE，不读取 key 名和值。

统一管理器支持 Windows 服务及非服务进程。非服务启动按显式 executable/config 执行；状态与启停前后均核对可执行文件路径、命令行配置路径和端口监听 PID。正常停止分别使用 MongoDB admin shutdown 和 Redis SHUTDOWN，不调用 Stop-Process。若认证未配置或服务端要求密码，优雅关闭可能失败；脚本不把密码放入命令行，也不强杀进程。

常用命令：

    .\scripts\db\manage_database_services.ps1 -Action status
    .\scripts\db\manage_database_services.ps1 -Action start
    .\scripts\db\manage_database_services.ps1 -Action stop

Redis 如果使用配置文件，必须显式传入：

    .\scripts\db\manage_database_services.ps1 -Action status -RedisConfig "完整配置文件路径"

首次只执行 -Action status 并核对进程 PID 与监听 PID；不要直接把首次 start/stop 当作验收。代码提交不代表本机 PowerShell 5.1 验收通过。


安全补充：即使检测到同名 Windows 服务，也会先核对服务 ImagePath 是否指向配置的 executable/config；停止前还必须确认该目标进程确实拥有配置端口的监听 PID。只读审计也只有在目标进程拥有监听 PID 时才查询对应 MongoDB/Redis 元数据，避免把其他程序占用的端口误认成目标数据库。
