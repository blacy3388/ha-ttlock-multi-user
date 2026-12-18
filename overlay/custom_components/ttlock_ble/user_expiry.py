"""Pure expiry/cleanup helpers for managed TTLock PIN users (no HA imports).

A temporary PIN stays on the lock after its end time until something
removes it. Cleanup deletes it properly; when the lock refuses the
delete, the entry is overwritten in place with a crypto-random 9-digit dummy
PIN ("randomized": a dummy/inactive user in the same slot) so the
old digits stop working. The dummy PIN is discarded after writing
(never stored/logged/shown); only the slot number is reused for the
next guest, as a new lock entry, while the dummy entry remains on
the lock unknown. Applies to temporary and permanent PINs alike. When neither works (usually Bluetooth
unreachable) the record stays "pending_cleanup" and is retried.

Kept dependency-free so the status logic is unit-testable offline.
PIN values are never returned by the public helpers here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import secrets
from typing import Any, Callable

STATUS_ACTIVE = "active"
STATUS_EXPIRED = "expired"
STATUS_PENDING_CLEANUP = "pending_cleanup"
STATUS_RANDOMIZED = "randomized"

CLEANUP_PENDING = "pending"
CLEANUP_RANDOMIZED = "randomized"

ACCESS_TEMPORARY = "temporary"

RANDOM_PIN_DIGITS = 9  # TTLock maximum PIN length


def _naive_local(value: datetime) -> datetime:
    """Wall-clock local time; stored start/end are lock-local naive."""
    if value.tzinfo is not None:
        return value.astimezone().replace(tzinfo=None)
    return value


def parse_record_datetime(value: Any) -> datetime | None:
    """Parse a stored ISO start/end into naive lock-local time."""
    if isinstance(value, datetime):
        return _naive_local(value)
    if not value:
        return None
    text = str(value).strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return _naive_local(datetime.fromisoformat(text))
    except ValueError:
        return None


def is_expired(record: dict[str, Any], now: datetime) -> bool:
    """True when a temporary record's end time has passed."""
    if record.get("access_type") != ACCESS_TEMPORARY:
        return False
    end = parse_record_datetime(record.get("end"))
    return end is not None and end <= _naive_local(now)


def is_randomized(record: dict[str, Any]) -> bool:
    """True when the entry is a dummy: overwritten with an unknown random PIN."""
    return bool(record.get("randomized")) or (
        record.get("cleanup_state") == CLEANUP_RANDOMIZED
    )


def record_status(record: dict[str, Any], now: datetime) -> str:
    """Derive the display status; time passing alone flips to expired."""
    if is_randomized(record):
        return STATUS_RANDOMIZED
    if record.get("cleanup_state") == CLEANUP_PENDING or record.get(
        "delete_requested"
    ):
        return STATUS_PENDING_CLEANUP
    if is_expired(record, now):
        return STATUS_EXPIRED
    return STATUS_ACTIVE


def needs_cleanup(record: dict[str, Any], now: datetime) -> bool:
    """True when cleanup should (re)try delete/randomise for a record.

    Randomized (dummy) records are done: the PIN was discarded, and
    the record is kept only so its slot number can be reused.
    """
    if is_randomized(record):
        return False
    return (
        is_expired(record, now)
        or record.get("cleanup_state") == CLEANUP_PENDING
        or bool(record.get("delete_requested"))
    )


def choose_reusable(
    records: list[dict[str, Any]], access_type: str
) -> dict[str, Any] | None:
    """Pick a dummy record whose slot NUMBER the next guest reuses.

    The dummy PIN was discarded, so the dummy entry itself cannot
    be modified/deleted; the guest gets a new lock entry in the
    same slot number. Same-type dummy preferred, lowest slot first
    (keeps slot numbering tidy; type no longer affects the lock op).
    """
    candidates = [r for r in records if is_randomized(r)]
    if not candidates:
        return None

    def sort_key(record: dict[str, Any]) -> tuple[int, int]:
        slot = record.get("slot")
        return (
            0 if record.get("access_type") == access_type else 1,
            slot if isinstance(slot, int) and slot > 0 else 1 << 30,
        )

    return sorted(candidates, key=sort_key)[0]


def generate_random_pin(
    existing: set[str],
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> str:
    """Crypto-random 9-digit dummy PIN (TTLock maximum length).

    Never equal to an existing/old PIN (callers pass every managed
    PIN, including the one being replaced), never a trivial value
    such as 000000000, a repeated digit, or a straight sequence.
    The caller must discard it as soon as it is written to the
    lock: never store it plain, log it (even at debug), or show it.
    """
    trivial = {"123456789", "987654321"} | {d * 9 for d in "0123456789"}
    for _ in range(100):
        pin = str(100_000_000 + randbelow(900_000_000))
        if pin not in existing and pin not in trivial:
            return pin
    raise RuntimeError("could not generate a unique random PIN")


def status_counts(
    records: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """Counts per status plus the slots still occupied on the lock."""
    counts = {
        STATUS_ACTIVE: 0,
        STATUS_EXPIRED: 0,
        STATUS_PENDING_CLEANUP: 0,
        STATUS_RANDOMIZED: 0,
    }
    for record in records:
        counts[record_status(record, now)] += 1
    slots = sorted(
        {
            int(r["slot"])
            for r in records
            if isinstance(r.get("slot"), int) and r["slot"] > 0
        }
    )
    return {**counts, "total": len(records), "slots_used": slots}


def is_not_exist_error(text: str) -> bool:
    """True when an error means the PIN is already gone from the lock."""
    low = text.lower()
    return (
        "password_not_exist" in low
        or "credentialnotfound" in low
        or "not on the lock anymore" in low
        or "does not hold" in low
    )


def is_already_exists_error(text: str) -> bool:
    """True when an error means the PIN is already on the lock."""
    low = text.lower()
    return (
        "password_exist" in low
        or "credentialalreadyexists" in low
        or "already exists on the lock" in low
    )



# --- Dummy PIN rotation scheduling (3.19.0) -------------------------
# Dummy entries should ideally get a fresh random PIN weekly so a
# dummy PIN can never be guessed/brute-forced over time. In-place
# rotation is NOT possible with the current stack, verified against
# connection.py: async_modify_passcode(code, new_code=...) wraps the
# SDK's client.passcodes.modify(code, ...) which identifies the entry
# by its OLD code. There is no keyboardPwdId/passcode-id based modify
# or delete anywhere in the connection layer, and records store no
# such id. The dummy PIN is deliberately discarded after writing
# (never stored plain), so the entry cannot be modified later.
# Adding a brand-new dummy entry every week instead would consume a
# passcode place per dummy per week and fill the lock, so that is
# explicitly not done. What is implemented: each dummy record tracks
# last_rotated (when its dummy PIN was set), the weekly due date is
# computed and surfaced (sensor/panel/public users), and every
# cleanup pass re-evaluates due dummies and reports them. If a future
# SDK/firmware exposes modify-by-id (or dummy PINs are stored
# encrypted with the key outside the store file), rotation can then
# run in the same cleanup pass and update last_rotated.
# Risk note: a dummy PIN is crypto-random 9 digits (900M space) and
# unknown to everyone, so weekly rotation is defence-in-depth, not a
# fix for a known exposure.

DUMMY_ROTATION_INTERVAL_DAYS = 7
DUMMY_ROTATION_LIMITATION = (
    "Dummy PINs cannot be rotated in place: the dummy PIN is "
    "discarded (never stored) and the lock/SDK modify call needs the "
    "old code — there is no passcode-id based modify. Weekly "
    "rotation due dates are tracked and reported instead; adding a "
    "new dummy entry every week would fill the lock's passcode "
    "memory, so it is not done."
)


def dummy_last_rotated(record: dict[str, Any]) -> datetime | None:
    """When the dummy PIN was last set (rotation baseline)."""
    for field in ("last_rotated", "randomized_at", "created_at"):
        parsed = parse_record_datetime(record.get(field))
        if parsed is not None:
            return parsed
    return None


def dummy_rotation_status(
    record: dict[str, Any], now: datetime
) -> dict[str, Any] | None:
    """Weekly rotation schedule/status for a dummy record, else None."""
    if not is_randomized(record):
        return None
    last = dummy_last_rotated(record)
    due_at = (
        last + timedelta(days=DUMMY_ROTATION_INTERVAL_DAYS)
        if last is not None
        else None
    )
    return {
        "last_rotated": last.isoformat(timespec="seconds") if last else None,
        "next_rotation_due": (
            due_at.isoformat(timespec="seconds") if due_at else None
        ),
        "rotation_due": bool(
            due_at is not None and due_at <= _naive_local(now)
        ),
        "rotation_interval_days": DUMMY_ROTATION_INTERVAL_DAYS,
        "rotatable": False,
        "rotation_limitation": DUMMY_ROTATION_LIMITATION,
    }


def dummy_rotation_summary(
    records: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """Aggregate dummy rotation state for sensor/cleanup reporting."""
    statuses = [
        s
        for r in records
        if (s := dummy_rotation_status(r, now)) is not None
    ]
    due = [s for s in statuses if s["rotation_due"]]
    upcoming = sorted(
        s["next_rotation_due"] for s in statuses if s["next_rotation_due"]
    )
    return {
        "dummy_count": len(statuses),
        "rotation_interval_days": DUMMY_ROTATION_INTERVAL_DAYS,
        "rotatable": False,
        "rotation_due_count": len(due),
        "next_rotation_due": upcoming[0] if upcoming else None,
        "limitation": DUMMY_ROTATION_LIMITATION,
    }
