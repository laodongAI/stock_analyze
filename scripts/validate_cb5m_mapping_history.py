"""Validate versioned CB5M mapping-history files; this command never writes a DB."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse


SHA256 = re.compile(r"^[a-f0-9]{64}$")
REQUIRED = {
    "bond_code", "underlying_code", "valid_from", "recorded_at",
    "source_id", "source_version", "source_url", "source_document_id",
    "evidence_sha256", "mapping_id", "change_id",
}
OPTIONAL = {"valid_to", "recorded_to"}


def _aware(value: str, field: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field}_TIMEZONE_REQUIRED")
    return parsed


def _day(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field}_INVALID") from exc


def validate_document(document: dict) -> dict:
    if set(document) != {"schema_version", "mapping_set_id", "source_version", "content_sha256", "records"}:
        raise ValueError("MANIFEST_FIELDS_INVALID")
    if document["schema_version"] != 1:
        raise ValueError("SCHEMA_VERSION_UNSUPPORTED")
    if not document["mapping_set_id"] or not document["source_version"]:
        raise ValueError("MANIFEST_IDENTITY_MISSING")
    records = document["records"]
    if not isinstance(records, list):
        raise ValueError("RECORDS_MUST_BE_ARRAY")
    canonical = json.dumps(records, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if not SHA256.fullmatch(str(document["content_sha256"])) or digest != document["content_sha256"]:
        raise ValueError("CONTENT_SHA256_MISMATCH")

    seen_ids: set[str] = set()
    normalized = []
    for index, row in enumerate(records):
        if not isinstance(row, dict) or not REQUIRED.issubset(row) or not set(row).issubset(REQUIRED | OPTIONAL):
            raise ValueError(f"RECORD_{index}_FIELDS_INVALID")
        for field in ("bond_code", "underlying_code"):
            if not re.fullmatch(r"\d{6}", str(row[field])):
                raise ValueError(f"RECORD_{index}_{field.upper()}_INVALID")
        start = _day(row["valid_from"], f"RECORD_{index}_VALID_FROM")
        end = _day(row["valid_to"], f"RECORD_{index}_VALID_TO") if row.get("valid_to") else None
        recorded = _aware(row["recorded_at"], f"RECORD_{index}_RECORDED_AT")
        recorded_to = _aware(row["recorded_to"], f"RECORD_{index}_RECORDED_TO") if row.get("recorded_to") else None
        if end is not None and end <= start:
            raise ValueError(f"RECORD_{index}_VALID_INTERVAL_INVALID")
        if recorded_to is not None and recorded_to <= recorded:
            raise ValueError(f"RECORD_{index}_SYSTEM_INTERVAL_INVALID")
        if not all(str(row[key]).strip() for key in ("source_id", "source_version", "source_document_id", "mapping_id", "change_id")):
            raise ValueError(f"RECORD_{index}_PROVENANCE_MISSING")
        if not SHA256.fullmatch(str(row["evidence_sha256"])):
            raise ValueError(f"RECORD_{index}_EVIDENCE_HASH_INVALID")
        parsed_url = urlparse(str(row["source_url"]))
        if parsed_url.scheme != "https" or not parsed_url.netloc:
            raise ValueError(f"RECORD_{index}_SOURCE_URL_MUST_BE_HTTPS")
        if row["mapping_id"] in seen_ids:
            raise ValueError("MAPPING_ID_DUPLICATE")
        seen_ids.add(row["mapping_id"])
        normalized.append((row, start, end, recorded, recorded_to))

    # Reject conflicting mappings whose business and system-time intervals
    # overlap. Adjacent half-open intervals are permitted.
    for index, left in enumerate(normalized):
        a, a_start, a_end, a_recorded, a_recorded_to = left
        for b, b_start, b_end, b_recorded, b_recorded_to in normalized[index + 1:]:
            if a["bond_code"] != b["bond_code"] or a["underlying_code"] == b["underlying_code"]:
                continue
            business_overlap = (a_end is None or b_start < a_end) and (b_end is None or a_start < b_end)
            system_overlap = (a_recorded_to is None or b_recorded < a_recorded_to) and (b_recorded_to is None or a_recorded < b_recorded_to)
            if business_overlap and system_overlap:
                raise ValueError("MAPPING_BITEMPORAL_CONFLICT")

    return {"valid": True, "record_count": len(records), "content_sha256": digest,
            "mapping_set_id": document["mapping_set_id"], "database_write": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    document = json.loads(args.path.read_text(encoding="utf-8"))
    print(json.dumps(validate_document(document), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
