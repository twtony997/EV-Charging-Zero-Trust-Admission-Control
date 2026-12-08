"""Station-side charging-limit composer (worked example of Section 5.3 and Table 4 of the article).

State the composer retains
--------------------------
rated_w           hardware rating of the station
csms_profiles     ChargingStationMaxProfile entries set by the CSMS, by stack level
external          active admitted external constraints, by constraint identifier:
                  owner, purpose, value, validity interval, grant under which it was admitted
version           incremented on every recomputation
effective_w       the composite limit currently in force, and which entry binds it

When the effective limit is recomputed
--------------------------------------
- an external constraint is admitted, replaced, withdrawn or its control is transferred
- a CSMS profile is set or cleared
- an entry reaches the start or the end of its validity interval (timer)
A denied request never reaches the composer: no recomputation, version unchanged.

Composition rule
----------------
1. Within ChargingStationMaxProfile the valid entry with the highest stack level leads
   (OCPP 2.0.1 Part 2, K Section 3.4-3.5).
2. Several admitted external constraints are merged into one 
   ChargingStationExternalConstraints value by taking their minimum.
   This merge is a design choice of the prototype, not a rule taken from OCPP.
3. The composite limit is the lowest of the rating, 
   the leading CSMS profile and the merged external constraint (SC.01).

Simplifications: single-period constant limits in W at station level (evseId 0);
transactions and TxProfile/TxDefaultProfile are not emulated.
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable, Optional

from .common import epoch, now_iso

MAX_PROFILE = "ChargingStationMaxProfile"
EXTERNAL = "ChargingStationExternalConstraints"


def _t(value: Optional[str]) -> Optional[float]:
    return None if value is None else epoch(value)


class Composer:
    def __init__(self, station_id: str, rated_w: float,
                 on_event: Optional[Callable[[dict], None]] = None,
                 on_external_change: Optional[Callable[[Optional[float], Optional[float]], None]] = None):
        self.station_id = station_id
        self.rated_w = float(rated_w)
        self.csms_profiles: dict[int, dict] = {}
        self.external: dict[str, dict] = {}
        self.version = 0
        self.effective_w = float(rated_w)
        self.binding = "rated"
        self.external_w: Optional[float] = None
        self.seq = 0
        self._on_event = on_event
        self._on_external_change = on_external_change
        self._timer: Optional[asyncio.TimerHandle] = None
        self._next_boundary = 0.0

    # ------------------------------------------------------------------ CSMS profiles

    def set_csms_profile(self, stack_level: int, limit_w: float, valid_from: Optional[str],
                         valid_to: Optional[str], grant_id: Optional[str] = None) -> None:
        self.csms_profiles[int(stack_level)] = {
            "purpose": MAX_PROFILE, "stack_level": int(stack_level), "limit_w": float(limit_w),
            "valid_from": valid_from, "valid_to": valid_to, "grant": grant_id, "set_at": now_iso(),
        }
        self.recompute("csms_profile_set", f"stack level {stack_level}: {float(limit_w):g} W")

    def clear_csms_profile(self, stack_level: Optional[int] = None) -> int:
        keys = [k for k in self.csms_profiles if stack_level is None or k == int(stack_level)]
        for k in keys:
            del self.csms_profiles[k]
        if keys:
            self.recompute("csms_profile_cleared", f"{len(keys)} profile(s)")
        return len(keys)

    # ------------------------------------------------------------------ external constraints

    def put_external(self, constraint_id: str, owner: str, limit_w: float, direction: str,
                     valid_from: Optional[str], valid_to: Optional[str], grant: Optional[str],
                     cause: str) -> None:
        self.external[constraint_id] = {
            "constraint_id": constraint_id, "owner": owner, "purpose": EXTERNAL, "limit_w": float(limit_w),
            "direction": direction, "valid_from": valid_from, "valid_to": valid_to, "grant": grant,
            "admitted_at": now_iso(),
        }
        self.recompute(cause, f"{constraint_id} by {owner}: {float(limit_w):g} W")

    def withdraw_external(self, constraint_id: str, by: str) -> bool:
        if constraint_id not in self.external:
            return False
        del self.external[constraint_id]
        self.recompute("constraint_withdrawn", f"{constraint_id} by {by}")
        return True

    def transfer_external(self, constraint_id: str, new_owner: str, grant: Optional[str]) -> bool:
        entry = self.external.get(constraint_id)
        if entry is None:
            return False
        old = entry["owner"]
        entry["owner"], entry["grant"] = new_owner, grant
        self.recompute("control_transferred", f"{constraint_id}: {old} -> {new_owner}")
        return True

    def reset(self) -> None:
        self.csms_profiles.clear()
        self.external.clear()
        self.recompute("reset", "state cleared by the test harness")

    # ------------------------------------------------------------------ composition

    @staticmethod
    def _active(entry: dict, now: float) -> bool:
        start, end = _t(entry.get("valid_from")), _t(entry.get("valid_to"))
        return (start is None or start <= now) and (end is None or now < end)

    def recompute(self, cause: str, detail: str = "") -> dict:
        now = time.time()
        expired = [cid for cid, e in self.external.items() if _t(e.get("valid_to")) is not None and _t(e["valid_to"]) <= now]
        for cid in expired:
            del self.external[cid]
        expired_profiles = [k for k, p in self.csms_profiles.items()
                            if _t(p.get("valid_to")) is not None and _t(p["valid_to"]) <= now]
        for k in expired_profiles:
            del self.csms_profiles[k]

        candidates: list[tuple[float, str]] = [(self.rated_w, "rated")]
        valid_profiles = [p for p in self.csms_profiles.values() if self._active(p, now)]
        if valid_profiles:
            leading = max(valid_profiles, key=lambda p: p["stack_level"])
            candidates.append((leading["limit_w"], f"csms:{MAX_PROFILE}"))
        active_external = [e for e in self.external.values() if self._active(e, now)]
        previous_external = self.external_w
        if active_external:
            lowest = min(active_external, key=lambda e: e["limit_w"])
            self.external_w = lowest["limit_w"]
            candidates.append((lowest["limit_w"], f"external:{lowest['constraint_id']}"))
        else:
            self.external_w = None

        # The most restrictive entry binds; on a tie the more specific source is reported.
        order = {"external": 0, "csms": 1, "rated": 2}
        self.effective_w, self.binding = min(candidates, key=lambda c: (c[0], order[c[1].split(":")[0]]))
        self.version += 1
        self.seq += 1
        event = {
            "seq": self.seq, "t": now_iso(), "t_wall": now, "station_id": self.station_id,
            "cause": cause, "detail": detail, "version": self.version,
            "effective_w": self.effective_w, "binding": self.binding, "external_w": self.external_w,
            "expired": expired,
            "active_constraints": [dict(e) for e in sorted(self.external.values(), key=lambda e: e["constraint_id"])],
            "csms_profiles": [dict(p) for p in sorted(self.csms_profiles.values(), key=lambda p: p["stack_level"])],
        }
        if self._on_event is not None:
            self._on_event(event)
        if self.external_w != previous_external and self._on_external_change is not None:
            self._on_external_change(previous_external, self.external_w)
        self._schedule(now)
        return event

    def _schedule(self, now: float) -> None:
        """Arm a timer for the next start or end of a validity interval."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        boundaries = []
        for entry in list(self.external.values()) + list(self.csms_profiles.values()):
            for key in ("valid_from", "valid_to"):
                t = _t(entry.get(key))
                if t is not None and t > now:
                    boundaries.append(t)
        if not boundaries:
            return
        self._next_boundary = min(boundaries)
        delay = max(self._next_boundary - now, 0.0) + 0.005
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._timer = loop.call_later(delay, self._on_timer)

    def _on_timer(self) -> None:
        self._timer = None
        now = time.time()
        if now < self._next_boundary:        # woke early: no entry has started or expired yet
            self._schedule(now)
            return
        self.recompute("validity_boundary", "an entry started or expired")

    def state(self) -> dict:
        return {
            "station_id": self.station_id,
            "version": self.version,
            "rated_w": self.rated_w,
            "effective_w": self.effective_w,
            "binding": self.binding,
            "external_w": self.external_w,
            "active_constraints": [dict(e) for e in sorted(self.external.values(), key=lambda e: e["constraint_id"])],
            "csms_profiles": [dict(p) for p in sorted(self.csms_profiles.values(), key=lambda p: p["stack_level"])],
        }
