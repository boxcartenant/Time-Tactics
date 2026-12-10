"""Action objects and the Controller interface.

Kept deliberately separate from entity/physics code so that swapping how
an action gets produced (live input today, a recorded replay later) never
touches Pawn or combat logic. Only LiveController is allowed to read real
input or wall-clock time -- everything else must be a pure function of
(tick, world state) so it stays replay-safe once the timeline system
lands on top of this.
"""
from __future__ import annotations
from dataclasses import dataclass
from abc import ABC, abstractmethod
import math
import pygame

import constants as C
from units import Faction, MovementMode, TargetMode, FireMode


@dataclass
class Action:
    move_x: float = 0.0     # -1..1
    move_y: float = 0.0     # -1..1
    aim_x: float = 0.0      # normalized aim direction
    aim_y: float = 0.0
    fire: bool = False
    interact: bool = False
    drop: bool = False           # edge-triggered: drop the current non-pistol weapon
    switch_weapon: bool = False  # edge-triggered: cycle to the next possessed weapon


class Controller(ABC):
    """Anything that can decide what a Pawn does on a given tick."""

    @abstractmethod
    def get_action(self, tick: int, world, pawn) -> Action:
        ...


class LiveController(Controller):
    """Reads real keyboard/mouse state. The only non-deterministic
    controller in the game.

    suppress_fire_until_release exists for one specific reason: closing
    a pause-menu panel with a mouse click leaves the mouse button
    physically down for at least one more frame after gameplay resumes,
    which would otherwise read as "fire" the instant the menu closes.
    Whoever closes a menu via click should set this True; it clears
    itself the moment the button is actually released.
    """

    def __init__(self):
        self.suppress_fire_until_release = False
        self._prev_switch_key = False
        self._prev_drop_key = False

    def get_action(self, tick: int, world, pawn) -> Action:
        keys = pygame.key.get_pressed()
        mx = float(keys[pygame.K_d] or keys[pygame.K_RIGHT]) - float(keys[pygame.K_a] or keys[pygame.K_LEFT])
        my = float(keys[pygame.K_s] or keys[pygame.K_DOWN]) - float(keys[pygame.K_w] or keys[pygame.K_UP])

        mouse_x, mouse_y = pygame.mouse.get_pos()
        dx, dy = mouse_x - pawn.x, mouse_y - pawn.y
        dist = math.hypot(dx, dy) or 1.0
        aim_x, aim_y = dx / dist, dy / dist

        mouse_down = bool(pygame.mouse.get_pressed()[0])
        if self.suppress_fire_until_release:
            if not mouse_down:
                self.suppress_fire_until_release = False
            fire = False
        else:
            fire = mouse_down

        interact = bool(keys[pygame.K_e])

        switch_key = bool(keys[pygame.K_TAB])
        switch_weapon = switch_key and not self._prev_switch_key
        self._prev_switch_key = switch_key

        drop_key = bool(keys[pygame.K_q])
        drop = drop_key and not self._prev_drop_key
        self._prev_drop_key = drop_key

        return Action(move_x=mx, move_y=my, aim_x=aim_x, aim_y=aim_y,
                      fire=fire, interact=interact, drop=drop, switch_weapon=switch_weapon)


def _snap8(value, epsilon=1e-6):
    if abs(value) < epsilon:
        return 0.0
    return 1.0 if value > 0 else -1.0


class UnitAIController(Controller):
    """Deterministic function of tick + world state -- same guarantee
    the old EnemyAIController had, now generalized to drive both
    factions (enemy and NPC) through every combination of movement
    mode, target mode, and fire mode a UnitSpec (units.py) can
    describe. No recording needed: same world history in => same
    behavior out, every time, which is also what makes an already-dead
    unit simply never re-fire its scripted shot during reconstruction.

    All the actual configuration (movement_mode, waypoints,
    fixed_distance, target_mode, fire_mode, ammo, ...) lives on the
    Combatant pawn itself (entities.py), set from its UnitSpec; this
    controller is stateless and just reads it fresh every tick. The
    one piece of state this *does* mutate is the pawn's own waypoint
    progress (_waypoint_index/_path_finished) -- that's pawn-owned
    scratch state, not controller state, so a fresh reconstruction
    (which always builds fresh Combatant instances) still replays it
    identically every time."""

    def get_action(self, tick: int, world, pawn) -> Action:
        if pawn.has_status("frozen", tick):
            return Action()  # frozen: no-op, same shape as a paused replay

        target = self._pick_target(world, pawn)
        aim_x, aim_y = pawn.aim_x, pawn.aim_y
        dist = None
        if target is not None:
            dx, dy = target.x - pawn.x, target.y - pawn.y
            dist = math.hypot(dx, dy)
            if dist > 1e-6:
                aim_x, aim_y = dx / dist, dy / dist

        engageable = target is not None and self._engageable(world, pawn, target, dist)
        move_x, move_y = self._movement(pawn, target, dist, engageable)
        fire = engageable and pawn.target_mode != TargetMode.NONE

        return Action(move_x=move_x, move_y=move_y, aim_x=aim_x, aim_y=aim_y, fire=fire)

    # --- targeting -------------------------------------------------------
    def _pick_target(self, world, pawn):
        mode = pawn.target_mode
        if mode == TargetMode.NEAREST_PLAYER:
            return world.nearest_player_pawn(pawn.x, pawn.y)
        if mode == TargetMode.NEAREST_ENEMY:
            return world.nearest_pawn_matching(pawn.x, pawn.y,
                                                lambda p: p.faction == Faction.ENEMY, exclude=pawn)
        if mode == TargetMode.NEAREST_NPC:
            return world.nearest_pawn_matching(pawn.x, pawn.y,
                                                lambda p: p.faction == Faction.NPC, exclude=pawn)
        if mode == TargetMode.SPECIFIC_NPC:
            return world.unit_by_id(pawn.specific_target_id)
        if mode == TargetMode.ANY_OTHER_FACTION:
            return world.nearest_pawn_matching(pawn.x, pawn.y,
                                                lambda p: p.faction != pawn.faction, exclude=pawn)
        return None  # TargetMode.NONE

    def _engageable(self, world, pawn, target, dist):
        if dist > C.UNIT_DETECT_RANGE:
            return False
        if not pawn.can_fire():
            return False
        if pawn.fire_mode == FireMode.LINE_OF_SIGHT_ONLY:
            return world.has_line_of_sight(pawn.x, pawn.y, target.x, target.y)
        return True

    # --- movement ----------------------------------------------------------
    def _movement(self, pawn, target, dist, engageable):
        mode = pawn.movement_mode
        if mode == MovementMode.STATIONARY:
            return 0.0, 0.0
        if mode == MovementMode.SEEK_HOLD_DISTANCE:
            return self._seek_hold_distance(pawn, target, dist)
        if mode == MovementMode.PATH_STOP_ON_PROXIMITY:
            if target is not None and dist <= pawn.fixed_distance:
                return 0.0, 0.0
            return self._follow_path(pawn)
        if mode == MovementMode.PATH_STOP_TO_SHOOT:
            if engageable:
                return 0.0, 0.0
            return self._follow_path(pawn)
        if mode in (MovementMode.PATH_ONE_WAY, MovementMode.PATH_LOOP):
            return self._follow_path(pawn)
        return 0.0, 0.0

    @staticmethod
    def _seek_hold_distance(pawn, target, dist):
        """Reproduces the original default enemy behavior exactly:
        8-way snapped approach/retreat around a hold-distance band."""
        if target is None:
            return 0.0, 0.0
        dx, dy = target.x - pawn.x, target.y - pawn.y
        if dist > pawn.fixed_distance:
            return _snap8(dx), _snap8(dy)
        elif dist < pawn.fixed_distance * 0.7:
            return _snap8(-dx), _snap8(-dy)
        return 0.0, 0.0

    @staticmethod
    def _follow_path(pawn):
        """Straight-line travel toward the current waypoint (true
        continuous angle -- waypoints are placed at arbitrary points,
        not snapped to 8-way like SEEK_HOLD_DISTANCE). Advances to the
        next waypoint on arrival; loops or stops for good at the end
        depending on movement_mode. If a wall or locked door blocks the
        straight line, resolve_wall_collision_x/y simply refuses the
        move each tick -- this unit just keeps bumping against it,
        exactly like a player would, until it's no longer in the way."""
        if pawn._path_finished or not pawn.waypoints:
            return 0.0, 0.0

        wx, wy = pawn.waypoints[pawn._waypoint_index]
        dx, dy = wx - pawn.x, wy - pawn.y
        dist = math.hypot(dx, dy)
        arrival_threshold = pawn.speed * C.DT

        if dist <= arrival_threshold:
            at_last_waypoint = pawn._waypoint_index >= len(pawn.waypoints) - 1
            if at_last_waypoint:
                if pawn.movement_mode == MovementMode.PATH_LOOP:
                    pawn._waypoint_index = 0
                else:
                    pawn._path_finished = True
                    return 0.0, 0.0
            else:
                pawn._waypoint_index += 1
            wx, wy = pawn.waypoints[pawn._waypoint_index]
            dx, dy = wx - pawn.x, wy - pawn.y
            dist = math.hypot(dx, dy)

        if dist < 1e-6:
            return 0.0, 0.0
        return dx / dist, dy / dist


class ReplayController(Controller):
    """Feeds back a sealed Recording tick-by-tick. No target-validity
    checking needed here -- physics-based combat already gives ghosts
    correct 'target already gone' behavior (a replayed shot just misses
    if what it used to hit isn't there anymore), so this can be a pure
    lookup."""

    def __init__(self, recording):
        self.recording = recording

    def get_action(self, tick: int, world, pawn) -> Action:
        return self.recording.action_at(tick)
