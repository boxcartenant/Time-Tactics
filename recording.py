"""Recording: a per-tick log of Actions for one Version. Append while
live; sealed (a fixed end tick) once its version jumps. Replaying is
just looking up the action at a tick -- physics does the rest, which is
what gives ghosts correct "target already gone" behavior for free (a
shot just misses; see ReplayController in actions.py)."""
from actions import Action


class Recording:
    def __init__(self, start_tick):
        self.start_tick = start_tick
        self.end_tick = None
        self._actions = {}

    def append(self, tick, action):
        self._actions[tick] = action

    def seal(self, end_tick):
        self.end_tick = end_tick

    def action_at(self, tick):
        return self._actions.get(tick, Action())
