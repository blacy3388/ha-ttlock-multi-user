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


# --- Managed slot pool (3.19.0) -------------------------------------
# Each lock has a managed slot pool (default 20, admin-set 10-50).
# Slots are the stable SREX user_id numbers 1..pool. A slot is
# occupied while a real PIN record holds it (active, expired awaiting
# cleanup, or pending cleanup); a dummy/randomised record's slot is
# free to reuse (only the number is reused, as a new lock entry).
# Records above the pool (pre-pool users, or pool shrunk afterwards)
# are never touched: they keep working, they just do not create free
# pool slots, and new adds fill gaps inside the pool first.

SLOT_POOL_DEFAULT = 20
SLOT_POOL_MIN = 10
SLOT_POOL_MAX = 50


def clamp_slot_pool(value: Any) -> int:
    """Coerce an admin/options value into [SLOT_POOL_MIN, SLOT_POOL_MAX]."""
    try:
        pool = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return SLOT_POOL_DEFAULT
    return max(SLOT_POOL_MIN, min(SLOT_POOL_MAX, pool))


def _is_dummy(record: dict[str, Any]) -> bool:
    return bool(record.get("randomized")) or (
        record.get("cleanup_state") == "randomized"
    )


def _slot_of(record: dict[str, Any]) -> int | None:
    slot = record.get("slot")
    return int(slot) if isinstance(slot, int) and slot > 0 else None


def occupied_slots(records: list[dict[str, Any]]) -> list[int]:
    """Sorted slots held by real (non-dummy) PIN records."""
    return sorted(
        {s for r in records if not _is_dummy(r) and (s := _slot_of(r))}
    )


def pool_status(records: list[dict[str, Any]], pool: Any) -> dict[str, Any]:
    """Pool accounting for the sensor/panel.

    slots_used_count counts every occupied slot (including legacy
    slots above the pool); slots_free counts only reusable slots
    inside 1..pool (empty numbers plus dummy-held numbers), so it is
    exactly how many more users can be added before the pool is full.
    """
    pool = clamp_slot_pool(pool)
    occupied = occupied_slots(records)
    occupied_in_pool = [s for s in occupied if s <= pool]
    dummy = [r for r in records if _is_dummy(r)]
    return {
        "slot_pool": pool,
        "slots_used": occupied,
        "slots_used_count": len(occupied),
        "slots_free": pool - len(occupied_in_pool),
        "dummy_count": len(dummy),
        "pool_full": len(occupied_in_pool) >= pool,
    }


def plan_next_slot(
    records: list[dict[str, Any]], pool: Any
) -> tuple[int, dict[str, Any] | None] | None:
    """Lowest available slot inside the pool, or None when full.

    "Available" is an empty number or a dummy-held number, whichever
    is lowest (gap-filling first). Returns (slot, dummy_record) where
    dummy_record is the record to forget once the new PIN is on the
    lock, or None for an empty number. Existing users above the pool
    never block gap-filling inside it.
    """
    pool = clamp_slot_pool(pool)
    occupied = set(occupied_slots(records))
    dummy_by_slot = {
        s: r for r in records if _is_dummy(r) and (s := _slot_of(r))
    }
    for slot in range(1, pool + 1):
        if slot not in occupied:
            return slot, dummy_by_slot.get(slot)
    return None
