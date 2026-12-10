"""WorldLedger: a generic, append-only log of things that happened,
timestamped by tick. This is the piece that makes the timeline system
extensible -- every mechanic (damage, progress markers, and someday
things like weapon changes or drops) is just another `kind` of event
logged here, not a bespoke field bolted onto World.

Two things are built on top of the generic log because they're used
constantly: `markers_as_of` (for retake stability checks) and
`damage_sum` (for the shared player-lineage HP pool). Adding a new kind
of timeline event -- e.g. "weapon_dropped" -- means calling `log()` with
that kind and writing one small query helper if you need one, not
touching this class's shape or World's.
"""
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class LedgerEvent:
    tick: int
    kind: str
    payload: Any = None


class WorldLedger:
    def __init__(self):
        self.events = []

    def clear(self):
        self.events = []

    def log(self, tick: int, kind: str, payload=None):
        self.events.append(LedgerEvent(tick, kind, payload))

    def events_of(self, kind: str, up_to_tick: Optional[int] = None):
        return [e for e in self.events
                if e.kind == kind and (up_to_tick is None or e.tick <= up_to_tick)]

    # --- damage / shared HP pool -----------------------------------------
    def log_damage(self, tick, amount, target="player_lineage", source=None):
        self.log(tick, "damage", {"amount": amount, "target": target, "source": source})

    def damage_sum(self, up_to_tick, target="player_lineage"):
        return sum(e.payload["amount"] for e in self.events_of("damage", up_to_tick)
                   if e.payload.get("target") == target)

    # --- progress markers / stability checks ------------------------------
    def log_marker(self, tick, key):
        self.log(tick, "marker", {"key": key})

    def markers_as_of(self, up_to_tick):
        return frozenset(e.payload["key"] for e in self.events_of("marker", up_to_tick))
