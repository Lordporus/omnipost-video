#!/usr/bin/env python
"""3x/day Schedule Gate with deterministic safe jitter for OmniPost Video.

Assigns each daily slot (default 10:00, 15:00, 20:00) a deterministic jittered
timestamp so posts do not hit platforms at identical top-of-hour timestamps,
while ensuring a minimum gap between slots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

try:
    from scripts import settings
except ImportError:
    import settings  # type: ignore[no-redef]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PLANS = ROOT / "drafts"
MAX_LAG_HOURS = 6.0


def now_tz() -> datetime:
    return datetime.now(settings.tzinfo())


def plan_path(date: str) -> Path:
    return PLANS / f"{date}.json"


def compute_slot_jitter(
    date_str: str,
    anchor: str,
    min_minutes: int = 7,
    max_minutes: int = 15,
    attempt: int = 0,
) -> int:
    """Deterministic jitter in [-max_minutes, -min_minutes] U [min_minutes, max_minutes]."""
    if max_minutes <= 0:
        return 0
    min_m = max(0, min(min_minutes, max_minutes))
    seed_str = f"jitter:{date_str}:{anchor}:{attempt}"
    digest = hashlib.sha256(seed_str.encode("utf-8")).hexdigest()
    val = int(digest[:8], 16)
    sign = 1 if (val & 1) else -1
    spread = max_minutes - min_m + 1
    magnitude = min_m + ((val >> 1) % spread)
    return sign * magnitude


def make_plan(date: str | None = None, cfg: dict | None = None) -> dict:
    """Generate or refresh today's 3x/day jittered slot schedule."""
    c = cfg or settings.load()
    tz = settings.tzinfo()
    day = (
        datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=tz)
        if date
        else now_tz().replace(hour=0, minute=0, second=0, microsecond=0)
    )
    date_str = day.strftime("%Y-%m-%d")

    jitter_min = int(c.get("jitter_min_minutes", 7))
    configured_max = c.get("jitter_max_minutes", c.get("jitter_minutes", 15))
    jitter_max = int(configured_max if configured_max is not None else 15)
    jitter_min = max(0, min(jitter_min, jitter_max))
    gap = float(c.get("min_gap_hours", 3.0))

    raw_slots = c.get("slots") or ["10:00", "15:00", "20:00"]

    existing_slots: dict[str, dict] = {}
    p_path = plan_path(date_str)
    if p_path.exists():
        try:
            old_plan = json.loads(p_path.read_text(encoding="utf-8"))
            for s in old_plan.get("slots", []):
                if "slot" in s:
                    existing_slots[s["slot"]] = s
        except Exception:
            pass

    slots: list[dict] = []
    prev: datetime | None = None
    for anchor in raw_slots:
        hh, mm = (int(x) for x in str(anchor).split(":"))
        base = day + timedelta(hours=hh, minutes=mm)
        if hh == 0 and mm == 0:
            base += timedelta(days=1)
        when = base
        for attempt in range(40):
            j = compute_slot_jitter(date_str, str(anchor), jitter_min, jitter_max, attempt)
            when = base + timedelta(minutes=j)
            if prev is None or (when - prev) >= timedelta(hours=gap):
                break
        prev = when
        existing = existing_slots.get(str(anchor), {})
        slots.append({
            "slot": str(anchor),
            "due_at": when.isoformat(),
            "video_id": existing.get("video_id"),
            "completed": bool(existing.get("completed", False)),
            "skipped": existing.get("skipped"),
        })

    plan = {
        "date": date_str,
        "created_at": now_tz().isoformat(),
        "slots": slots,
    }
    PLANS.mkdir(parents=True, exist_ok=True)
    p_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    return plan


def next_due_slot(now: datetime | None = None, max_lag: float = MAX_LAG_HOURS, cfg: dict | None = None) -> dict | None:
    """Return the oldest due, non-completed, non-stale slot from today's plan."""
    c = cfg or settings.load()
    current = now or now_tz()
    date_str = current.strftime("%Y-%m-%d")
    p_path = plan_path(date_str)
    plan = json.loads(p_path.read_text(encoding="utf-8")) if p_path.exists() else make_plan(date_str, cfg=c)

    dirty = False
    due_slot: dict | None = None
    for slot in plan.get("slots", []):
        if slot.get("completed") or slot.get("skipped"):
            continue
        try:
            when = datetime.fromisoformat(slot["due_at"])
        except Exception:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=current.tzinfo)
        if when > current:
            continue
        if (current - when) > timedelta(hours=max_lag):
            slot["skipped"] = f"overdue by {current - when}"
            dirty = True
            continue
        due_slot = {"date": date_str, **slot}
        break

    if dirty:
        p_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
    return due_slot


def mark_slot_completed(date_str: str, slot_anchor: str, video_id: str | None = None) -> None:
    """Mark a slot completed in today's schedule plan."""
    p_path = plan_path(date_str)
    if not p_path.exists():
        make_plan(date_str)
    plan = json.loads(p_path.read_text(encoding="utf-8"))
    for slot in plan.get("slots", []):
        if slot.get("slot") == slot_anchor:
            slot["completed"] = True
            if video_id:
                slot["video_id"] = video_id
            slot["completed_at"] = now_tz().isoformat()
            break
    p_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", nargs="?", default="show", choices=["make-plan", "show", "check"])
    ap.add_argument("--date", default=None)
    args = ap.parse_args()

    if args.cmd == "make-plan":
        print(json.dumps(make_plan(args.date), indent=2))
        return 0
    if args.cmd == "check":
        due = next_due_slot()
        print(json.dumps(due, indent=2) if due else "IDLE")
        return 0
    date_str = args.date or now_tz().strftime("%Y-%m-%d")
    p_path = plan_path(date_str)
    plan = json.loads(p_path.read_text(encoding="utf-8")) if p_path.exists() else make_plan(date_str)
    print(json.dumps(plan, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
