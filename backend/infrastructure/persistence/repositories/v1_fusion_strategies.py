"""SQLite repository for immutable V1 fusion-strategy definitions."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from typing import Callable


class SQLiteV1FusionStrategyRepository:
    """Persistence adapter for the existing fusion_strategy_version table."""

    def __init__(
        self, connection_factory: Callable[[], sqlite3.Connection],
        logger: logging.Logger | None = None,
    ):
        self._connection_factory = connection_factory
        self.log = logger or logging.getLogger(__name__)

    def _conn(self) -> sqlite3.Connection:
        return self._connection_factory()

    def save_fusion_strategy(self, strategy_id: str, name: str, description: str,
                             config: dict, execution: dict) -> dict:
        """以不可变版本方式保存融合策略定义，返回新版本号。"""
        import json as _json
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM fusion_strategy_version WHERE strategy_id=?",
                (strategy_id,),
            ).fetchone()
            version = int(row[0]) + 1
            conn.execute(
                """INSERT INTO fusion_strategy_version
                   (strategy_id,version,name,description,config_json,execution_json,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (strategy_id, version, name.strip(), description.strip(),
                 _json.dumps(config, ensure_ascii=False, allow_nan=False),
                 _json.dumps(execution, ensure_ascii=False, allow_nan=False), now),
            )
        return {"strategy_id": strategy_id, "version": version, "name": name.strip(),
                "description": description.strip(), "created_at": now}
    
    
    def list_fusion_strategies(self, limit: int = 100) -> list[dict]:
        """每个策略只返回最新版本，按最近更新时间倒序。"""
        import json as _json
        rows = self._conn().execute(
            """SELECT v.strategy_id,v.version,v.name,v.description,v.config_json,
                      v.execution_json,v.created_at
               FROM fusion_strategy_version v
               JOIN (SELECT strategy_id,MAX(version) AS version
                     FROM fusion_strategy_version GROUP BY strategy_id) latest
                 ON latest.strategy_id=v.strategy_id AND latest.version=v.version
               ORDER BY v.created_at DESC LIMIT ?""",
            (max(1, min(int(limit), 200)),),
        ).fetchall()
        result = []
        for row in rows:
            try:
                result.append({
                    "strategy_id": row[0], "version": row[1], "name": row[2],
                    "description": row[3], "config": _json.loads(row[4]),
                    "execution": _json.loads(row[5]), "updated_at": row[6],
                })
            except (TypeError, ValueError):
                self.log.warning("融合策略定义JSON损坏 strategy_id=%s version=%s", row[0], row[1])
        return result
    
    
    def list_fusion_strategy_versions(self, limit: int = 500) -> list[dict]:
        """列出策略的全部不可变版本，供历史回归明确选择历史版本。"""
        import json as _json
        rows = self._conn().execute(
            """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
               FROM fusion_strategy_version ORDER BY created_at DESC,strategy_id,version DESC
               LIMIT ?""",
            (max(1, min(int(limit), 2000)),),
        ).fetchall()
        result = []
        for row in rows:
            try:
                result.append({
                    "strategy_id": row[0], "version": row[1], "name": row[2],
                    "description": row[3], "config": _json.loads(row[4]),
                    "execution": _json.loads(row[5]), "updated_at": row[6],
                })
            except (TypeError, ValueError):
                self.log.warning("融合策略版本JSON损坏 strategy_id=%s version=%s", row[0], row[1])
        return result
    
    
    def get_fusion_strategy(self, strategy_id: str, version: int | None = None) -> dict | None:
        """读取指定版本；version为空时读取最新版本。"""
        import json as _json
        if version is None:
            row = self._conn().execute(
                """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
                   FROM fusion_strategy_version WHERE strategy_id=?
                   ORDER BY version DESC LIMIT 1""", (strategy_id,),
            ).fetchone()
        else:
            row = self._conn().execute(
                """SELECT strategy_id,version,name,description,config_json,execution_json,created_at
                   FROM fusion_strategy_version WHERE strategy_id=? AND version=?""",
                (strategy_id, int(version)),
            ).fetchone()
        if not row:
            return None
        try:
            return {"strategy_id": row[0], "version": row[1], "name": row[2],
                    "description": row[3], "config": _json.loads(row[4]),
                    "execution": _json.loads(row[5]), "created_at": row[6]}
        except (TypeError, ValueError):
            raise ValueError("保存的融合策略配置JSON损坏")


__all__ = ["SQLiteV1FusionStrategyRepository"]
