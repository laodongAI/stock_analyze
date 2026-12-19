# 离线行情与券商证据核验

在仓库根目录使用 Python 模块命令。原始行情、券商文件、回执和数据库只留本机。以下流程不会启用下单。

## XTP-Pro 一档交易阶段

`scripts.audit_xtp_status` 读取规范化 JSONL，按标的和时点独立核对最新快照，以及历史 RS 成交对应的一分钟窗口起止时点。无外部文件时仍能统计缺口。

```powershell
python -m scripts.audit_xtp_status data_cache
python -m scripts.audit_xtp_status data_cache --export $exportPath --sha256 $expectedDigest
```

导出方应保留原始记录、接口版本和采集时钟依据。把原始交易所标识转换为 SH 或 SZ，保留 ticker 的六位字符串以及原始 ticker_status。交易所时间和原始接收时间都用带 +08:00 的 ISO 时间。禁止拿文件生成时间替代接收时间。以下两行是测试样例。

```jsonl
{"source":"xtp_pro_l1","exchange":"SH","ticker":"111024","exchange_at":"2026-12-18T10:01:00+08:00","received_at":"2026-12-18T10:01:00.100+08:00","ticker_status":"T111"}
{"source":"xtp_pro_l1","exchange":"SZ","ticker":"123267","exchange_at":"2026-12-18T10:01:00+08:00","received_at":"2026-12-18T10:01:00.100+08:00","ticker_status":"T0"}
```

- 每行一个 JSON 对象，UTF-8 编码。SHA-256 使用导出方另行留存的小写十六进制摘要。摘要只核对文件完整性，无法证明来源身份。
- 代码依据中泰证券 XTP-Pro《API 常见问题》第 4.8 节的 ticker_status 字段说明。当前仅把符合时间约束的沪市 T111 和深市 T0 记为连续交易候选。沪市债券二档 instrument_status、其他来源以及未覆盖状态不放行。字段参考见 XTP 开发者文档的“API 常见问题”和“行情服务接入前指引”。
- 同一代码同一交易所时间重复、字段不齐、缺时区、交易所不匹配、接收早于交易所时间及摘要不符均拒绝。仅取同日不晚于核对时点的最新记录。新记录尚未接收时保守返回 NOT_YET_RECEIVED，超过 120 秒返回 STALE，禁止跨午休或进入收盘集合竞价后沿用连续状态。
- 只读核对，始终返回 `execution_enabled=false`。端点候选不足以排除窗口内临停，也不提供涨跌停证据。接入真实样本后还需验证交易日历、采集链路、逐时点状态连续性、档案及限价。禁止直接把候选结果回写 market_tick。

## 行情缺口复核

`scripts.reconcile_market_windows` 的输入文件名为 `{sina或tencent}-{stock或bond}-{六位代码}-{1或5}.json`。每个文件是对应供应商 minute_window 返回的单日记录数组，字段为 datetime、open、high、low、close、volume。使用收盘时点标签，日期必须与命令参数一致。先用 SQLite 在线备份保存两库，再预览写入。只允许在采集库执行补采。

```powershell
python -m scripts.reconcile_market_windows data_cache/store.db $folder 2026-12-18
python -m scripts.reconcile_market_windows data_cache/store.db $folder 2026-12-18 --apply
python -m scripts.sync_market_v2 data_cache/store.db data_cache/market_v2.db
python -m scripts.recover_market_periods data_cache/market_v2.db $folder 2026-12-18 --audit
```

只补原始记录。缺失的 5 分钟线要求两源同价同量且位于已知日线区间。688 开头股票的腾讯成交量仅在全日 48 根合计除以 100 与日线一致时换算，入库保留新浪原记录。转债 1 分钟线要求腾讯全日量与日线一致，且完整五根合计与东财和腾讯 5 分钟线逐项一致。09:30 集合竞价量只参与全日量校验。腾讯记录保留原来源，V2 撮合可信量白名单未扩大。同步返回 4 时应单独检查 data_alerts。

## 券商 OCR 独立读取与回退

```powershell
python -m scripts.sync_broker_snapshot data_cache/store.db data_cache/broker_evidence_v2.db
```

使用专用空目标或同源的既有专用库。只提取必要字段和手续费，不复制股东标识和整段 OCR。旧记录变更、删除、目标漂移或来源切换均停止刷新，需复核。缺成交编号的行只计数，不生成候选。

在隔离进程为 `V2_BROKER_EVIDENCE_DB_PATH` 指定上述专用库可切换读取。校验以采集库快照读取开始时刻为准，超过 900 秒、摘要不符或库不可用时报错，禁止自动回落。刷新时间只代表同步时间，不能证明券商数据新鲜。撤销该进程的配置后恢复原 V1 读取路径，行情库配置保持独立。正式切换前仍需部署持续刷新、核实账户归属与成交标识，完成断流及恢复演练。
