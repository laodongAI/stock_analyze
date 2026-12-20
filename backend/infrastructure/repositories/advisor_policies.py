"""Versioned display settings. No order permissions are stored here."""
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
import sqlite3

from pydantic import BaseModel, ConfigDict, Field, model_validator

from application.services.risk_advisor import SHANGHAI


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Tier(Strict):
    callDays: int = Field(ge=1, le=30, strict=True)
    exitDays: int = Field(ge=1, le=30, strict=True)
    callRemaining: int = Field(ge=1, le=30, strict=True)
    resetDays: int = Field(ge=1, le=30, strict=True)
    weakDays: int = Field(ge=1, le=30, strict=True)
    floorMonths: int = Field(ge=1, le=30, strict=True)
    premium: float = Field(gt=0, le=500, strict=True)
    swing: float = Field(gt=0, le=100, strict=True)
    drop: float = Field(gt=0, le=100, strict=True)
    hotRatio: float = Field(gt=0, le=20, strict=True)


class Groups(Strict):
    equity: Tier
    balanced: Tier
    debt: Tier


class Limits(Strict):
    block: int = Field(ge=1, le=90, strict=True)
    reduce: int = Field(ge=2, le=92, strict=True)
    tighten: int = Field(ge=3, le=95, strict=True)
    cooldown: int = Field(ge=180, le=300, strict=True)
    maxWeight: float = Field(gt=0, le=100, strict=True)
    sectorWeight: float = Field(gt=0, le=100, strict=True)
    maxSpread: float = Field(gt=0, le=200, strict=True)
    discount: float = Field(ge=0, le=0.2, strict=True)

    @model_validator(mode="after")
    def ordered(self):
        if not self.block < self.reduce < self.tighten or self.maxWeight > self.sectorWeight:
            raise ValueError("评分阈值须递增，单券上限不得高于行业上限")
        return self


class Policy(Strict):
    version: str = Field(min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_.-]+$")
    operator: str = Field(min_length=1, max_length=48)
    effective_from: date
    groups: Groups
    limits: Limits


def history(store, policy=None, today=None):
    path = Path(store).with_name("advisor_policies.db")
    if policy is None and not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() if path.is_absolute() else str(path),uri=True,timeout=3)) as db:
        if policy is not None:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS policies (
                version TEXT PRIMARY KEY, effective_from TEXT UNIQUE, body TEXT NOT NULL, created_at TEXT NOT NULL)""")
            last = db.execute("SELECT MAX(effective_from) FROM policies").fetchone()[0] or "2026-12-20"
            now = datetime.now(SHANGHAI)
            if (policy.effective_from <= (today or now.date()) or policy.effective_from.isoformat()<=last
                    or policy.version=="SR-M1"):
                raise ValueError("版本必须唯一，生效日须晚于今日和末版")
            db.execute("INSERT INTO policies VALUES(?,?,?,?)",
                       (policy.version,policy.effective_from.isoformat(),policy.model_dump_json(),now.isoformat()))
            db.commit()
        return [dict(Policy.model_validate_json(row[0]).model_dump(mode="json"), created_at=row[1])
                for row in db.execute("SELECT body,created_at FROM policies ORDER BY effective_from")]
