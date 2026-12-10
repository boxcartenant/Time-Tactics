"""The generic activation system shared by every gating object in a
level: doors, terminals, kill-gates, mixing pads, targets, platforms,
text notifications, and any future canonical object that needs to be
switched on/off by level logic.

Vocabulary (as specified by design):
- `activated` is the object's own on/off state. What "activation"
  physically means is up to the subclass (a door opens; a terminal
  lights up when interacted with; a mixing pad lights up when its
  recipe is present).
- A PREREQUISITE gates whether this object can be activated *at all* --
  while any prerequisite isn't activated, this object is DISABLED: it
  can't be turned on, directly or via a consequent, and if it was
  already on, it is forced back off the moment a prerequisite drops.
- A COREQUISITE must be activated alongside this object for this
  object's "requisites" to count as met. Unlike a prerequisite, a
  corequisite doesn't block this object's own activated/disabled state
  -- a terminal still lights up on its own even if its partner hasn't
  been hit yet. It only gates whether this object's consequents fire.
  Each corequisite link independently picks one of two checks:
    - CONTINUOUS: the other object must be activated *right now*,
      re-checked every tick, for as long as that's true -- no time
      limit on how far apart the two activations happened.
    - SYNC_WINDOW: the other object must be activated *and* the two
      must have each most recently activated within window_seconds of
      each other -- the classic "hit both within N seconds" puzzle.
      If either side later re-activates on its own (deactivating and
      activating again), its timestamp resets and a fresh sync is
      needed.
- A CONSEQUENT is another Activatable this object turns on once its
  own requisites (self.activated AND all corequisites satisfied) are
  met. ONE_SHOT consequents never get undone once triggered; CONTINUOUS
  ones get switched back off the moment the requisites stop being met.

Nothing here touches World directly except through the `_on_activated`/
`_on_deactivated` hooks, which subclasses override for side effects
(freezing pawns, unlocking a door, queuing a text notification, etc).
All the actual state-change orchestration -- forcing disabled objects
off, detecting requisites-met transitions, cascading consequents to a
fixed point -- lives in World._reevaluate_activations, called once per
tick after that tick's direct triggers (interact, shot, stood-on,
ingredient presence, ...) have run. That keeps every activation change
deterministic and replay-safe, exactly like everything else in this
engine.
"""
from __future__ import annotations
from enum import Enum

import constants as C


class ConsequentMode(Enum):
    ONE_SHOT = "one_shot"      # fires once; never auto-undone
    CONTINUOUS = "continuous"  # re-fires and un-fires as requisites toggle


class CorequisiteMode(Enum):
    CONTINUOUS = "continuous"      # must be active right now, no time limit
    SYNC_WINDOW = "sync_window"    # must each have activated within window_seconds of the other


class Consequent:
    __slots__ = ("target", "mode")

    def __init__(self, target: "Activatable", mode: ConsequentMode = ConsequentMode.ONE_SHOT):
        self.target = target
        self.mode = mode


class Corequisite:
    __slots__ = ("other", "mode", "window_seconds")

    def __init__(self, other: "Activatable", mode: CorequisiteMode = CorequisiteMode.CONTINUOUS,
                 window_seconds: float | None = None):
        self.other = other
        self.mode = mode
        self.window_seconds = window_seconds  # only meaningful for SYNC_WINDOW


class Activatable:
    """Mixin -- combine with LevelObject in a concrete class (see
    Door/Terminal/KillGate/MixingPad/Target/Platform/TextNotification
    in level_objects.py). Call Activatable.__init__(self) from the
    subclass's __init__."""

    def __init__(self):
        self.activated = False
        self.activated_at_tick: int | None = None  # world.tick of the most recent activation
        self.prerequisites: list["Activatable"] = []
        self.corequisites: list[Corequisite] = []
        self.consequents: list[Consequent] = []
        self._requisites_met = False  # last-evaluated edge-detection state

    def add_consequent(self, target: "Activatable", mode: ConsequentMode = ConsequentMode.ONE_SHOT):
        self.consequents.append(Consequent(target, mode))

    def add_corequisite(self, other: "Activatable", mode: CorequisiteMode = CorequisiteMode.CONTINUOUS,
                         window_seconds: float | None = None):
        if mode == CorequisiteMode.SYNC_WINDOW and window_seconds is None:
            raise ValueError("CorequisiteMode.SYNC_WINDOW requires window_seconds")
        self.corequisites.append(Corequisite(other, mode, window_seconds))

    def is_disabled(self) -> bool:
        return not all(p.activated for p in self.prerequisites)

    def requisites_currently_met(self) -> bool:
        if not self.activated:
            return False
        for coreq in self.corequisites:
            other = coreq.other
            if not other.activated:
                return False
            if coreq.mode == CorequisiteMode.SYNC_WINDOW:
                if self.activated_at_tick is None or other.activated_at_tick is None:
                    return False
                window_ticks = coreq.window_seconds * C.TICK_RATE
                if abs(self.activated_at_tick - other.activated_at_tick) > window_ticks:
                    return False
        return True

    def toggle(self, world):
        """Entry point for a direct trigger (player interact, shot,
        stood-on, ...). A disabled object silently ignores the attempt
        -- see is_disabled(). Consequent/prerequisite cascading from
        this change happens later the same tick, in
        World._reevaluate_activations, not here."""
        if self.is_disabled():
            return
        self._set_activated(not self.activated, world)

    def _set_activated(self, value: bool, world):
        if value == self.activated:
            return
        self.activated = value
        if value:
            self.activated_at_tick = world.tick
            self._on_activated(world)
        else:
            self._on_deactivated(world)

    def _on_activated(self, world):
        """Hook: fires whenever `activated` flips to True, whichever
        way it happened (direct toggle, prerequisite becoming met
        again, or a consequent link). Override for side effects."""
        pass

    def _on_deactivated(self, world):
        pass

    def reset_activation(self):
        """Restore level-authored state. Concrete reset() methods
        should call this (it does not clear prerequisites/corequisites/
        consequents -- those are level wiring, not runtime state)."""
        self.activated = False
        self.activated_at_tick = None
        self._requisites_met = False
