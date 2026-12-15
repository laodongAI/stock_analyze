"""Infrastructure repository for FIFO reduction of manual-paper stop protection."""
from __future__ import annotations

from typing import Any


class ManualPaperStopProtectionRepository:
    """Adjust active protective-stop quantities in the same sell-fill transaction."""

    def reduce_active_stops_fifo(
        self, conn: Any, account_id: str, code: str, quantity: int, updated_at: str,
        *, exclude_stop_id: str | None = None,
    ) -> int:
        remaining_to_unprotect = max(0, int(quantity))
        protected = conn.execute(
            """SELECT stop_id,requested_quantity,filled_quantity
               FROM fusion_manual_stop
               WHERE account_id=? AND code=? AND status='active'
                 AND (? IS NULL OR stop_id<>?)
               ORDER BY created_at,stop_id""",
            (account_id, code, exclude_stop_id, exclude_stop_id),
        ).fetchall()
        for stop_id, stop_requested, stop_filled in protected:
            unfilled = max(0, int(stop_requested) - int(stop_filled))
            reduce = min(remaining_to_unprotect, unfilled)
            if reduce <= 0:
                continue
            adjusted = max(int(stop_filled), int(stop_requested) - reduce)
            stop_status = "cancelled" if adjusted <= int(stop_filled) else "active"
            conn.execute(
                """UPDATE fusion_manual_stop
                   SET requested_quantity=?,status=?,updated_at=? WHERE stop_id=?""",
                (adjusted, stop_status, updated_at, stop_id),
            )
            remaining_to_unprotect -= reduce
            if remaining_to_unprotect <= 0:
                break
        return remaining_to_unprotect


__all__ = ["ManualPaperStopProtectionRepository"]
