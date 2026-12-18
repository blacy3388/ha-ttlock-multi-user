"""Pure stable-slot allocation for managed TTLock PIN users (no HA imports).

SREX user_id is a 1-based integer; manager record ids are hex. A stable
slot per record keeps the numeric id valid across deletions and PIN
replacement. Kept dependency-free so it is unit-testable offline.
"""

from __future__ import annotations

from typing import Any


def backfill_slots(records: list[dict[str, Any]]) -> bool:
    """Assign slots to records missing one, in created_at order.

    Returns True if any record changed (caller persists).
    """
    used = {
        int(r["slot"])
        for r in records
        if isinstance(r.get("slot"), int) and r["slot"] > 0
    }
    changed = False
    for record in sorted(records, key=lambda r: str(r.get("created_at") or "")):
        slot = record.get("slot")
        if isinstance(slot, int) and slot > 0:
            continue
        record["slot"] = allocate_slot(used)
        used.add(record["slot"])
        changed = True
    return changed


def allocate_slot(used: set[int], explicit: int | None = None) -> int:
    """Return `explicit` if given (transient duplicates allowed during
    add-then-delete PIN replacement), else the lowest free positive int."""
    if explicit is not None:
        if not isinstance(explicit, int) or explicit <= 0:
            raise ValueError("slot must be a positive integer")
        return explicit
    slot = 1
    while slot in used:
        slot += 1
    return slot


def used_slots(records: list[dict[str, Any]]) -> set[int]:
    return {
        int(r["slot"])
        for r in records
        if isinstance(r.get("slot"), int) and r["slot"] > 0
    }
