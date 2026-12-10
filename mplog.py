"""The shared log of runs: who did what, and when.

A RUN is one stretch of one player's life: they start at a tick (at a spot,
with a kit) and each tick thereafter they press some controls. That's all a
ghost needs, so every player's runs are everything anyone else needs to put
them into their own world. The log holds all players' runs and is replicated
to every machine by a handful of small messages (see net.GAME_KINDS).

Pure data and rules: no sockets, no pygame. Everything here is exercised by
mplog_test.py without a network.

Vocabulary
  extent   the first tick of a run that has no action yet (start + actions so far).
           A viewer whose own clock reaches a run's extent has caught up with it.
  group    runs that share a group id belong to players who are playing
           synchronously and wait for one another; a player who pauses or
           jumps gets a group of their own.
  live     the run's owner is still adding to it.
"""
from __future__ import annotations
from collections import Counter

from net import decode_action, encode_action
from recording import Recording


class Run:
    def __init__(self, player, run_no, version_id, start_tick, spawn, hp, ammo, inventory, group=0):
        self.player = player
        self.run_no = run_no                        # per player: 0, 1, 2 ... (a jump or a retake starts a new run)
        self.version_id = version_id                # which version of that player's timeline this is
        self.start_tick = start_tick
        self.spawn = tuple(spawn)
        self.hp = hp
        self.ammo = dict(ammo)                      # weapon -> rounds (None = unlimited)
        self.inventory = Counter(inventory)
        self.group = group
        self.live = True
        self.recording = Recording(start_tick)
        self.extent = start_tick

    @property
    def key(self):
        return (self.player, self.run_no)

    def add(self, tick, action):
        self.recording.append(tick, action)
        self.extent = max(self.extent, tick + 1)

    def truncate(self, end_tick):
        self.recording.truncate(end_tick)
        self.extent = min(self.extent, max(end_tick, self.start_tick))

    # --- wire form
    def to_msg(self):
        return {"p": self.player, "n": self.run_no, "v": self.version_id, "s": self.start_tick,
                "pos": list(self.spawn), "hp": self.hp, "ammo": self.ammo, "inv": dict(self.inventory),
                "g": self.group}

    @classmethod
    def from_msg(cls, m):
        return cls(m["p"], m["n"], m["v"], m["s"], m["pos"], m["hp"], m["ammo"], m["inv"], m["g"])


class SharedLog:
    def __init__(self):
        self.runs = {}              # (player, run_no) -> Run
        self.now = {}               # player -> the latest tick we know they have reached
        self.paused = set()

    # --- building
    def add_run(self, run):
        self.runs[run.key] = run
        self.now[run.player] = max(self.now.get(run.player, 0), run.start_tick)
        return run

    def current_run(self, player):
        numbers = [n for (p, n) in self.runs if p == player]
        return self.runs[(player, max(numbers))] if numbers else None

    def runs_of(self, player):
        return [r for (p, _n), r in sorted(self.runs.items()) if p == player]

    def others(self, me):
        return [r for (p, _n), r in sorted(self.runs.items()) if p != me]

    # --- the replication messages
    def apply(self, msg):
        """Apply a message from another machine. Returns the Run that is new or changed (or None)."""
        kind = msg["type"]
        if kind == "run_start":
            run = Run.from_msg(msg["run"])
            old = self.current_run(run.player)
            if old is not None and old.key != run.key:
                old.live = False
            return self.add_run(run)
        if kind == "run_actions":
            run = self.runs.get(tuple(msg["k"]))
            if run is None:
                return None
            for offset, data in enumerate(msg["a"]):
                run.add(msg["t"] + offset, decode_action(data))
            self.now[run.player] = max(self.now.get(run.player, 0), msg.get("now", run.extent))
            return run
        if kind == "run_end":
            run = self.runs.get(tuple(msg["k"]))
            if run is None:
                return None
            run.truncate(msg["end"])
            run.live = False
            return run
        if kind in ("pause", "unpause"):
            run = self.current_run(msg["p"])
            if run is None:
                return None
            run.group = msg["g"]
            self.now[run.player] = max(self.now.get(run.player, 0), msg["tick"])
            (self.paused.add if kind == "pause" else self.paused.discard)(run.player)
            return run
        return None

    # --- views
    def snapshot_extents(self, me):
        """How much of every other player's every run is known right now. A viewer who jumps or
        scrubs works from a frozen snapshot, so what they see doesn't change under their cursor."""
        return {r.key: r.extent for r in self.others(me)}

    def frontier(self):
        """The most-future tick any player has reached."""
        return max(self.now.values(), default=0)


# --- message builders (what a machine sends about its own runs)

def msg_run_start(run):
    return {"type": "run_start", "run": run.to_msg()}


def msg_run_actions(run, from_tick, actions, now):
    return {"type": "run_actions", "k": list(run.key), "t": from_tick,
            "a": [encode_action(a) for a in actions], "now": now}


def msg_run_end(run, end_tick):
    return {"type": "run_end", "k": list(run.key), "end": end_tick}


def msg_pause(player, tick, group):
    return {"type": "pause", "p": player, "tick": tick, "g": group}


def msg_unpause(player, tick, group):
    return {"type": "unpause", "p": player, "tick": tick, "g": group}
