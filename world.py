"""World: owns the timeline (live player + ghosts), all enemies/bullets/
level objects, and drives the fixed-tick simulation.

A jump seals the current version, resets every mutable thing in the
world, and fast-forwards tick-by-tick from 0 using only ghosts (no live
pawn) until it reaches the target tick -- at which point live control is
handed to whichever version owns that slot. This is deliberately just
"rewind and replay history," not incremental state-patching: it's much
easier to get right, and for a level this short the replay is fast
enough to be instant.

Three kinds of per-version resource state, two propagation mechanisms:

HP and ammo propagate CONTINUOUSLY -- any time a version's window ends
(live player jumps, or a ghost's window runs out), World compares the
final value against what was recorded last time and immediately applies
the difference to the child's persistent starting value AND to the
child's currently-active pawn if it has one right now. See
_finalize_hp / _finalize_ammo.

Inventory (weapons) propagates only as a SWEEP triggered specifically by
the live player's own jump -- picking something up as a ghost doesn't
retroactively equip any other active ghost mid-pass, only the next time
an actual jump happens does the change cascade forward. See
_sweep_inventory. Dropped weapons are dynamic world objects
(DroppedItem, in dynamic_objects, not the static level_objects) that
only ever come into being because some version's recorded 'drop' action
re-creates them on replay -- so a pruned version's dropped items vanish
automatically, with no special-casing needed.

v1 scope note: a jump can target the current version's own start tick
(iterate), any other still-banked version's start tick (retake a past
self via the sidebar), or -- via the scrubber -- an arbitrary tick,
always keeping the player's current physical position regardless of
which. See request_jump and preview_at.
"""
import math
import copy
import pygame

import constants as C
from entities import Player, Combatant, Bullet
from actions import LiveController, ReplayController, UnitAIController
from objectives import ObjectiveStatus
from ledger import WorldLedger
from recording import Recording
from timeline import Timeline
from level_objects import DroppedItem, Target
from units import Faction
from activation import Activatable, ConsequentMode
from weapons import ShotContext, get_weapon
from collections import Counter


def _can_damage(shooter_faction, target_faction, friendly_fire=False, player_npc_damage=False):
    """Bullet damage-pair rules. Out of the box: no hurting your own
    faction, and player<->NPC is off even though they're different
    factions; every other pairing (player<->enemy, enemy<->NPC) is live.
    A level can switch on friendly fire and/or player<->NPC damage -- the
    caller resolves map defaults and per-unit overrides (see
    World.bullet_can_hurt) and passes the result in."""
    if shooter_faction == target_faction:
        return friendly_fire
    if {shooter_faction, target_faction} == {Faction.PLAYER, Faction.NPC}:
        return player_npc_damage
    return True


def _ammo_delta(before, after):
    """Per-weapon change in rounds between two pools. Unlimited (None)
    pools can't change, so they never contribute."""
    delta = {}
    for weapon in set(before) | set(after):
        a, b = before.get(weapon, 0), after.get(weapon, 0)
        if a is None or b is None:
            continue
        if b != a:
            delta[weapon] = b - a
    return delta


def _apply_ammo_delta(pools, delta):
    for weapon, change in delta.items():
        current = pools.get(weapon, 0)
        if current is not None:
            pools[weapon] = max(0, current + change)


class _DelayedShot:
    """A bullet that has been fired but hasn't left the barrel yet (a
    pattern asked for a delay). Kept as plain data so it snapshots cleanly."""
    __slots__ = ("due_tick", "x", "y", "vx", "vy", "damage", "faction", "color", "radius",
                 "range_px", "bounces", "trail", "friendly_fire", "npc_player_damage", "owner_id")

    def __init__(self, **kw):
        for key in self.__slots__:
            setattr(self, key, kw[key])


def _clamp_hp(hp):
    return max(0.0, min(C.PLAYER_MAX_HP, hp))


class World:
    def __init__(self, level_spec):
        self.level_spec = level_spec
        self.level_name = level_spec.name
        self.static_walls = level_spec.static_walls
        self.level_objects = level_spec.level_objects
        self.objectives = level_spec.objectives
        self.rooms = level_spec.rooms

        self.ledger = WorldLedger()
        start_ammo, start_inventory = self._starting_kit(level_spec)
        self.timeline = Timeline(root_spawn_position=level_spec.player_spawn,
                                  root_starting_hp=level_spec.player_hp,
                                  root_starting_ammo=start_ammo)
        self.timeline.root.starting_inventory = start_inventory
        self.timeline.root.inventory_propagated = Counter(start_inventory)
        self._focus_ids = set()   # versions allowed to appear as ghosts even if orphaned; see _sync_active_ghosts

        self.tick = 0
        self.live_pawn = None
        self.player = None  # alias for live_pawn, kept for HUD convenience
        self.active_ghosts = {}  # version_id -> Player pawn

        self.enemies = []
        self.npcs = []
        self.unit_controllers = {}
        self.bullets = []
        self.dynamic_objects = []
        self._pending_dynamic_objects = []

        self.game_over = False
        self.victory = False
        self.notification_queue = []  # pending TextNotification text; see queue_notification
        self.delayed_shots = []       # bullets a weapon pattern has scheduled for later

        self._reset_mutable_state()
        self._spawn_live(self.timeline.root)
        if level_spec.start_message:
            # Only a freshly built World shows it: later jumps and restarts
            # clear the queue in _reset_mutable_state and never re-add it.
            self.queue_notification(level_spec.start_message)

    # --- setup / reset -----------------------------------------------------
    def _make_unit(self, spec):
        """Build a Combatant and resolve its damage rules: its own override
        if it has one, otherwise the level's setting."""
        unit = Combatant(spec)
        unit.friendly_fire = bool(spec.friendly_fire if spec.friendly_fire is not None
                                  else self.level_spec.friendly_fire)
        unit.npc_player_damage = bool(spec.player_damage if spec.player_damage is not None
                                      else self.level_spec.player_npc_damage)
        return unit

    @staticmethod
    def _starting_kit(level_spec):
        """(ammo pools, inventory counts) the player begins with: the
        pistol and its rounds, plus any extra weapons the level hands out
        (each with its own ammo; None = unlimited)."""
        ammo = {"pistol": level_spec.player_pistol_ammo}
        inventory = Counter()
        entries = [(name, get_weapon(name).default_ammo) for name in level_spec.player_extra_weapons]
        entries += list(getattr(level_spec, "player_weapons", []))
        for name, rounds in entries:
            inventory[name] += 1
            if rounds is None:
                ammo[name] = None
            elif ammo.get(name, 0) is not None:
                ammo[name] = ammo.get(name, 0) + rounds
        return ammo, inventory

    def _reset_mutable_state(self):
        for obj in self.level_objects:
            obj.reset()
        self.dynamic_objects = []
        self._pending_dynamic_objects = []
        built = [(spec, self._make_unit(spec)) for spec in self.level_spec.units]
        self.enemies = [unit for spec, unit in built if spec.faction == Faction.ENEMY]
        self.npcs = [unit for spec, unit in built if spec.faction == Faction.NPC]
        # An editor-placed "specific NPC" target is a reference to another
        # UnitSpec; Combatant ids only exist once built, so resolve it now.
        by_spec = {id(spec): unit for spec, unit in built}
        for spec, unit in built:
            if spec.target_spec is not None and id(spec.target_spec) in by_spec:
                unit.specific_target_id = by_spec[id(spec.target_spec)].object_id
        self.unit_controllers = {u.object_id: UnitAIController() for u in self.enemies + self.npcs}
        self.bullets = []
        self.delayed_shots = []
        self.game_over = False
        self.victory = False
        self.notification_queue = []

    def _spawn_live(self, version):
        pawn = self.active_ghosts.pop(version.version_id, None)
        if pawn is None:
            pawn = Player(*version.spawn_position)
            pawn.hp = _clamp_hp(version.starting_hp)
            pawn.ammo_pools = dict(version.starting_ammo)
            pawn.load_inventory(version.starting_inventory)
        pawn.is_ghost = False
        pawn.version_label = version.label
        pawn.controller = LiveController()
        self.live_pawn = pawn
        self.player = pawn
        version.recording = Recording(start_tick=version.start_tick)
        version.jump_tick = None
        version.target_tick = None
        self.timeline.current_version = version
        self._focus_ids = self.timeline.lineage_ids(version)

    def _pawn_for_version(self, version):
        """Whichever pawn currently represents this version, live or
        ghost -- None if it isn't actively manifested right now."""
        if version is self.timeline.current_version:
            return self.live_pawn
        return self.active_ghosts.get(version.version_id)

    def _finalize_hp(self, version, final_hp):
        """Called exactly once each time a version's window ends. See
        module docstring -- HP propagates continuously, cascading
        through already-closed generations if needed (see _cascade_hp)."""
        final_hp = _clamp_hp(final_hp)
        if version.hp_at_jump is not None:
            delta = final_hp - version.hp_at_jump
            if delta != 0 and version.child is not None:
                self._cascade_hp(version.child, delta)
        version.hp_at_jump = final_hp

    def _cascade_hp(self, version, delta):
        """A delta doesn't necessarily land on someone still active: if
        version's child already closed EARLIER this same pass (e.g. V2
        finishes at tick 10 while V1, its parent, doesn't finish until
        tick 20), there's no active pawn left to receive V1's delta, and
        just updating the child's persistent starting_hp arrives too
        late to matter this pass -- nobody downstream would ever see it.
        So: walk the delta forward through as many already-closed
        generations as needed until it reaches someone still active
        (live or ghost) or the chain runs out."""
        while version is not None:
            version.starting_hp = _clamp_hp(version.starting_hp + delta)
            pawn = self._pawn_for_version(version)
            if pawn is not None:
                pawn.hp = _clamp_hp(pawn.hp + delta)
            already_closed_this_pass = (version.jump_tick is not None and self.tick >= version.jump_tick)
            if already_closed_this_pass:
                version.hp_at_jump = _clamp_hp(version.hp_at_jump + delta)
                version = version.child
            else:
                break

    def _finalize_ammo(self, version, final_ammo):
        """Same mechanism as _finalize_hp, per weapon (pools map weapon ->
        rounds, None = unlimited)."""
        final_ammo = dict(final_ammo)
        if version.ammo_at_jump is not None:
            delta = _ammo_delta(version.ammo_at_jump, final_ammo)
            if delta and version.child is not None:
                self._cascade_ammo(version.child, delta)
        version.ammo_at_jump = final_ammo

    def _cascade_ammo(self, version, delta):
        while version is not None:
            _apply_ammo_delta(version.starting_ammo, delta)
            pawn = self._pawn_for_version(version)
            if pawn is not None:
                _apply_ammo_delta(pawn.ammo_pools, delta)
            already_closed_this_pass = (version.jump_tick is not None and self.tick >= version.jump_tick)
            if already_closed_this_pass:
                if version.ammo_at_jump is not None:
                    _apply_ammo_delta(version.ammo_at_jump, delta)
                version = version.child
            else:
                break

    def _sweep_inventory(self, current):
        """Called once, inside request_jump, right after current's own
        inventory_at_jump has just been recorded. Walks the chain from
        root to current (plus current's existing child, if any),
        propagating any item gains/losses an ancestor has accrued --
        compared to what was last swept forward from it -- onto the next
        version's PENDING starting_inventory (not the live one yet; see
        _commit_pending_inventory and the module docstring). Inventories
        are counts (two rifles are two), so this is plain multiset
        arithmetic. Deliberately not continuous like HP/ammo: this only
        runs as part of a jump."""
        path = self.timeline.path_from_root(current)
        if current.child is not None:
            path.append(current.child)

        for parent, child in zip(path, path[1:]):
            current_inv = Counter(parent.inventory_at_jump or {})
            previous = Counter(parent.inventory_propagated)
            gained = current_inv - previous
            lost = previous - current_inv
            if gained or lost:
                base = Counter(child.pending_starting_inventory
                               if child.pending_starting_inventory is not None
                               else child.starting_inventory)
                child.pending_starting_inventory = (base + gained) - lost
                child.inventory_at_jump = (Counter(child.inventory_at_jump or {}) + gained) - lost
            parent.inventory_propagated = current_inv

    def _commit_pending_inventory(self, target_tick):
        """A swept inventory change only becomes gameplay-visible once
        the player jumps to a tick strictly before the affected
        version's own start -- otherwise a version whose run has
        already been observed at-or-after this point keeps showing
        whatever inventory was already established for it. This is what
        keeps the scrubber consistent: previewing or landing at a tick
        >= some version's start never rewrites what that version's run
        looked like; only rewinding past its start gives it a genuine
        chance to begin differently.

        Retaking a version by identity (becoming v4 again from the
        sidebar) is deliberately NOT an exception: it begins from its
        committed inventory, which may still hold a stale count that the
        pending correction would change. Keeping one uniform rule means
        there is no special case to maintain; the correction lands the
        next time a jump goes strictly before that version's start."""
        for version in self.timeline.all_versions:
            if version.pending_starting_inventory is not None and version.start_tick > target_tick:
                version.starting_inventory = Counter(version.pending_starting_inventory)
                version.pending_starting_inventory = None

    # --- jumping -------------------------------------------------------
    def available_jump_targets(self):
        """Sidebar contents: only ancestors of the current version --
        you can retake a past self, but not a version that, from this
        attempt's perspective, hasn't happened yet (a stale descendant
        from a previous pass isn't a valid retake target)."""
        return self.timeline.ancestors_of(self.timeline.current_version)

    def restart_current(self):
        """'Redo [self]': a pure try-again for the CURRENT version.
        Discards whatever happened in this attempt entirely -- no
        sealing, no new ghost, current keeps its identity unchanged --
        and restarts it fresh at its own original spawn point with its
        own original starting resources. Structurally this is "become
        Vx" targeting yourself: unlike request_jump(None) (which seals
        this run into a ghost and creates/resumes a child), this run
        simply never happened."""
        current = self.timeline.current_version
        target_tick = current.start_tick
        self._commit_pending_inventory(target_tick)

        self._reset_mutable_state()
        self.ledger.clear()
        self.tick = 0
        self.live_pawn = None
        self.player = None
        self.active_ghosts = {}
        while self.tick < target_tick:
            self._step_internal(C.DT)

        self._spawn_live(current)

    def request_jump(self, target_version_id=None, target_tick=None):
        """Seal the current version and hand live control to another.

        target_version_id=None with target_tick=None means "redo my own
        current segment" (self-redo, uses this version's own child
        slot). target_version_id set means retake a specific already-
        banked version by identity (see available_jump_targets()) --
        looked up by id, not by tick, because multiple versions can
        legitimately share a start_tick. target_tick set (with
        target_version_id left None) is the scrubber: jump to an
        arbitrary, possibly never-before-visited tick, with the same
        "time rewinds, position doesn't" semantics as self-redo.

        The stability check is always about the version being sealed
        (`current`) and *its own* pre-existing child, evaluated against
        the markers current just freshly achieved -- not about whatever
        version we're about to become. Preservation/pruning for that
        target version's own child happens later, the next time it in
        turn gets sealed (the same logic, recursively). HP/ammo
        propagation follow the identical pattern; inventory sweeps
        separately and is commit-gated -- see the module docstring.
        """
        current = self.timeline.current_version
        current_position = (self.live_pawn.x, self.live_pawn.y)  # captured before anything resets

        current.jump_tick = self.tick
        current.markers_at_jump = self.ledger.markers_as_of(self.tick)
        current.recording.seal(self.tick)
        self._finalize_hp(current, self.live_pawn.hp)
        self._finalize_ammo(current, dict(self.live_pawn.ammo_pools))
        current.inventory_at_jump = self.live_pawn.inventory_snapshot()
        self._sweep_inventory(current)

        if target_version_id is not None:
            target_tick = self.timeline.version_with_id(target_version_id).start_tick
        elif target_tick is None:
            target_tick = current.start_tick  # plain self-redo/iterate
        current.target_tick = target_tick

        self._commit_pending_inventory(target_tick)

        if current.child is not None:
            stable = (target_tick == current.child.start_tick and
                      current.child.required_markers <= current.markers_at_jump)
            if not stable:
                self.timeline.prune_subtree(current.child)
                current.child = None

        # Reset everything and fast-forward with ghosts only (no live pawn).
        # current must be detached from current_version here, exactly as
        # preview_at does -- otherwise _sync_active_ghosts's skip-self
        # check excludes the version being sealed for its own entire
        # window, and it only starts existing (at its original spawn,
        # applying whatever was recorded at that same absolute tick) once
        # _spawn_live below hands current_version to someone else. That
        # leaves it stranded at its spawn point, replaying actions from
        # partway through its recording instead of from the start -- a
        # different position than the scrubber preview actually showed.
        if target_version_id is not None:
            self._focus_ids = self.timeline.lineage_ids(self.timeline.version_with_id(target_version_id))
        else:
            self._focus_ids = self.timeline.lineage_ids(current)
            if current.child is not None:
                self._focus_ids = self._focus_ids | {current.child.version_id}
        self.timeline.current_version = None
        self._reset_mutable_state()
        self.ledger.clear()
        self.tick = 0
        self.live_pawn = None
        self.player = None
        self.active_ghosts = {}
        while self.tick < target_tick:
            self._step_internal(C.DT)

        if target_version_id is not None:
            version_x = self.timeline.version_with_id(target_version_id)
        else:
            version_x = current.child  # None if just pruned, or never existed
            # Self-redo/scrubber always means "time rewinds, I stay where
            # I am" -- even handing off to a preserved existing child,
            # since its old recording is about to be replaced with a
            # fresh one the moment it goes live regardless.
            if version_x is None:
                version_x = self.timeline.create_child(
                    current, target_tick, current_position,
                    starting_hp=current.hp_at_jump,
                    starting_ammo=current.ammo_at_jump,
                    starting_inventory=current.inventory_at_jump)
                current.child = version_x
            else:
                version_x.spawn_position = current_position

        self._spawn_live(version_x)

    # --- scrubber preview ------------------------------------------------
    def _snapshot_mutable_state(self):
        return {
            "tick": self.tick,
            "live_pawn": self.live_pawn,
            "player": self.player,
            "active_ghosts": self.active_ghosts,
            "enemies": self.enemies,
            "npcs": self.npcs,
            "unit_controllers": self.unit_controllers,
            "bullets": self.bullets,
            "delayed_shots": self.delayed_shots,
            "dynamic_objects": self.dynamic_objects,
            "pending_dynamic_objects": self._pending_dynamic_objects,
            "level_objects": self.level_objects,
            "ledger_events": self.ledger.events,
            "game_over": self.game_over,
            "victory": self.victory,
            "notification_queue": self.notification_queue,
        }

    def _restore_mutable_state(self, saved):
        self.tick = saved["tick"]
        self.live_pawn = saved["live_pawn"]
        self.player = saved["player"]
        self.active_ghosts = saved["active_ghosts"]
        self.enemies = saved["enemies"]
        self.npcs = saved["npcs"]
        self.unit_controllers = saved["unit_controllers"]
        self.bullets = saved["bullets"]
        self.delayed_shots = saved["delayed_shots"]
        self.dynamic_objects = saved["dynamic_objects"]
        self._pending_dynamic_objects = saved["pending_dynamic_objects"]
        self.level_objects = saved["level_objects"]
        self.ledger.events = saved["ledger_events"]
        self.game_over = saved["game_over"]
        self.victory = saved["victory"]
        self.notification_queue = saved["notification_queue"]

    def preview_at(self, target_tick):
        """Non-destructively reconstructs the world up to target_tick
        for the scrubber's live preview, then restores everything
        exactly as it was -- the real game state is completely
        untouched by previewing.

        level_objects gets swapped for a deep copy first, since (unlike
        enemies/bullets/ghosts, which the reconstruction simply
        replaces wholesale) it's mutated in place via reset()/on_overlap
        -- so the preview's Door/Pickup/etc. state changes need to land
        on a throwaway copy, not the real objects.

        current_version is temporarily "sealed" (as if this jump were
        actually committed) and detached from current_version so
        _sync_active_ghosts doesn't skip it -- otherwise the version
        you're currently playing would never show up as a ghost in its
        own preview, even though committing really would turn it into
        one."""
        saved = self._snapshot_mutable_state()
        self.level_objects = copy.deepcopy(self.level_objects)

        current = self.timeline.current_version
        saved_jump_tick = current.jump_tick
        current.jump_tick = self.tick
        self.timeline.current_version = None

        self._reset_mutable_state()
        self.ledger.clear()
        self.tick = 0
        self.live_pawn = None
        self.player = None
        self.active_ghosts = {}
        while self.tick < target_tick:
            self._step_internal(C.DT)

        preview = {
            "ghosts": [(p.version_label, p.x, p.y) for p in self.active_ghosts.values()],
            "enemies": [(e.x, e.y, e.alive) for e in self.enemies],
            "npcs": [(n.x, n.y, n.alive) for n in self.npcs],
            # the reconstructed copy, reflecting target_tick -- not the
            # live objects, which get restored to "now" right below
            "level_objects": self.level_objects,
            "dynamic_objects": self.dynamic_objects,
        }

        current.jump_tick = saved_jump_tick
        self.timeline.current_version = current
        self._restore_mutable_state(saved)
        return preview

    # --- collision helpers ---------------------------------------------
    def _active_obstacles(self):
        obstacles = list(self.static_walls)
        obstacles += [obj.rect for obj in self.level_objects if obj.is_blocking()]
        return obstacles

    @staticmethod
    def _circle_rect_collide(cx, cy, r, rect):
        closest_x = max(rect.left, min(cx, rect.right))
        closest_y = max(rect.top, min(cy, rect.bottom))
        return math.hypot(cx - closest_x, cy - closest_y) < r

    def resolve_wall_collision_x(self, pawn, new_x):
        for obstacle in self._active_obstacles():
            if self._circle_rect_collide(new_x, pawn.y, pawn.radius, obstacle):
                return pawn.x
        return new_x

    def resolve_wall_collision_y(self, pawn, new_y):
        for obstacle in self._active_obstacles():
            if self._circle_rect_collide(pawn.x, new_y, pawn.radius, obstacle):
                return pawn.y
        return new_y

    def is_out_of_bounds(self, x, y):
        return x < 0 or y < 0 or x > C.SCREEN_WIDTH or y > C.SCREEN_HEIGHT

    def hits_wall(self, x, y):
        return any(o.collidepoint(x, y) for o in self._active_obstacles())

    def _bullet_obstacles(self):
        """What stops a bullet (and breaks line of fire). Usually the same
        as what stops a walker, but not always: an armed kill-gate stops
        bullets yet lets you walk into it."""
        obstacles = list(self.static_walls)
        obstacles += [obj.rect for obj in self.level_objects if obj.blocks_bullets()]
        return obstacles

    def bullet_hits_wall(self, x, y):
        return any(o.collidepoint(x, y) for o in self._bullet_obstacles())

    def has_line_of_sight(self, x0, y0, x1, y1):
        """True if a straight segment between the two points crosses no
        obstacle -- same obstacle set as wall collision, so a locked
        door blocks sight exactly as it blocks movement, and stops
        blocking the instant it unlocks. (Line of fire: uses the same
        obstacles that stop bullets.)"""
        for obstacle in self._bullet_obstacles():
            if obstacle.clipline((x0, y0), (x1, y1)):
                return False
        return True

    # --- player-lineage pawn helpers ---------------------------------------
    def player_lineage_pawns(self):
        pawns = list(self.active_ghosts.values())
        if self.live_pawn is not None:
            pawns.append(self.live_pawn)
        return pawns

    def nearest_player_pawn(self, x, y):
        pawns = self.player_lineage_pawns()
        if not pawns:
            return None
        return min(pawns, key=lambda p: math.hypot(p.x - x, p.y - y))

    def all_combat_pawns(self):
        """Every pawn eligible to be a target or a shooter: the whole
        player lineage (live + ghosts) plus every living enemy and
        NPC. Used by the faction-based targeting modes (units.py
        TargetMode) that aren't just "nearest player"."""
        return (self.player_lineage_pawns()
                + [e for e in self.enemies if e.alive]
                + [n for n in self.npcs if n.alive])

    def nearest_pawn_matching(self, x, y, predicate, exclude=None):
        candidates = [p for p in self.all_combat_pawns() if p is not exclude and predicate(p)]
        if not candidates:
            return None
        return min(candidates, key=lambda p: math.hypot(p.x - x, p.y - y))

    def unit_by_id(self, object_id):
        """Look up a specific NPC by object_id -- backs
        TargetMode.SPECIFIC_NPC. Only searches NPCs: this mode is
        explicitly about targeting one named NPC, not any combatant."""
        if object_id is None:
            return None
        for npc in self.npcs:
            if npc.object_id == object_id and npc.alive:
                return npc
        return None

    def player_lineage_hp(self):
        """The live player's own current HP -- already reflects any
        propagation from ancestors finishing with a different result
        this pass. Despite the name, this is no longer a single number
        shared identically by every ghost; see the module docstring."""
        return self.live_pawn.hp if self.live_pawn is not None else 0

    def pistol_ammo_remaining(self):
        """Ammo propagates per-version exactly like HP -- see
        _finalize_ammo -- not a single pool everyone draws from at
        once."""
        return self.live_pawn.ammo if self.live_pawn is not None else 0

    # --- spawning / combat callbacks ---------------------------------------
    def spawn_bullet(self, x, y, aim_x, aim_y, speed, damage, owner_faction, color,
                     radius=C.BULLET_RADIUS, range_px=None, bounces=0, trail=0.0,
                     friendly_fire=False, npc_player_damage=False):
        self.bullets.append(Bullet(x, y, aim_x * speed, aim_y * speed, damage, owner_faction, color,
                                   radius=radius, range_px=range_px, bounces=bounces, trail=trail,
                                   friendly_fire=friendly_fire, npc_player_damage=npc_player_damage))

    def _damage_flags(self, shooter):
        """(friendly_fire, npc_player_damage) for a shooter: a unit's own
        setting if it has one, else the level's."""
        spec = self.level_spec
        friendly = getattr(shooter, "friendly_fire", None)
        if friendly is None:
            friendly = getattr(spec, "friendly_fire", False)
        npc_player = getattr(shooter, "npc_player_damage", None)
        if npc_player is None:
            npc_player = getattr(spec, "player_npc_damage", False)
        return bool(friendly), bool(npc_player)

    def fire_weapon(self, shooter, wdef, tuning, faction, color):
        """The one place a trigger pull becomes bullets, for every weapon
        and every shooter. Asks the weapon's pattern what to fire, then
        spawns each Projectile now or schedules it for later. Everything
        here is a deterministic function of (shooter state, tick), which
        is what lets ghosts replay the same shots."""
        shooter.shots_fired = getattr(shooter, "shots_fired", {})
        index = shooter.shots_fired.get(wdef.name, 0)
        shooter.shots_fired[wdef.name] = index + 1

        ax, ay = shooter.aim_x, shooter.aim_y
        length = math.hypot(ax, ay)
        ax, ay = (ax / length, ay / length) if length > 1e-9 else (1.0, 0.0)
        ctx = ShotContext(shot_index=index, tick=self.tick, aim_x=ax, aim_y=ay)
        friendly, npc_player = self._damage_flags(shooter)

        for proj in wdef.pattern(ctx):
            cos_a, sin_a = math.cos(proj.angle), math.sin(proj.angle)
            dx, dy = ax * cos_a - ay * sin_a, ax * sin_a + ay * cos_a
            speed = tuning.bullet_speed * proj.speed
            shot = dict(
                x=shooter.x - ay * proj.offset, y=shooter.y + ax * proj.offset,
                vx=dx * speed, vy=dy * speed,
                damage=tuning.damage * proj.damage,
                faction=faction, color=proj.color or color,
                radius=wdef.bullet_radius,
                range_px=None if wdef.range is None else wdef.range * proj.range,
                bounces=proj.bounces, trail=wdef.trail,
                friendly_fire=friendly, npc_player_damage=npc_player,
                owner_id=getattr(shooter, "object_id", None),
            )
            if proj.delay > 0:
                shot["due_tick"] = self.tick + max(1, round(proj.delay * C.TICK_RATE))
                self.delayed_shots.append(_DelayedShot(**shot))
            else:
                self._spawn_from_shot(shot)

    def _spawn_from_shot(self, shot):
        self.bullets.append(Bullet(
            shot["x"], shot["y"], shot["vx"], shot["vy"], shot["damage"], shot["faction"], shot["color"],
            radius=shot["radius"], range_px=shot["range_px"], bounces=shot["bounces"], trail=shot["trail"],
            friendly_fire=shot["friendly_fire"], npc_player_damage=shot["npc_player_damage"],
            owner_id=shot["owner_id"]))

    def _release_delayed_shots(self):
        if not self.delayed_shots:
            return
        due = [d for d in self.delayed_shots if d.due_tick <= self.tick]
        if not due:
            return
        self.delayed_shots = [d for d in self.delayed_shots if d.due_tick > self.tick]
        for d in due:
            self._spawn_from_shot({key: getattr(d, key) for key in d.__slots__})

    def bullet_can_hurt(self, bullet, target):
        sf, tf = bullet.owner_faction, target.faction
        player_npc = False
        if {sf, tf} == {Faction.PLAYER, Faction.NPC}:
            # the NPC's own setting decides, whichever way the bullet's going
            player_npc = bullet.npc_player_damage if sf == Faction.NPC \
                else bool(getattr(target, "npc_player_damage", False))
        return _can_damage(sf, tf, bullet.friendly_fire, player_npc)

    def spawn_dropped_item(self, x, y, kind, dropped_by=None, color_index=None, ammo=None):
        rect = pygame.Rect(int(x) - 12, int(y) - 12, 24, 24)
        self._pending_dynamic_objects.append(
            DroppedItem(rect, kind, dropped_by=dropped_by, color_index=color_index, ammo=ammo))

    def on_death(self, pawn):
        if isinstance(pawn, Combatant):
            self.ledger.log_marker(self.tick, f"{pawn.faction.value}_dead:{pawn.object_id}")

    def _reevaluate_activations(self):
        """Runs once per tick, after this tick's direct triggers
        (interact, ingredient presence via on_tick, ...) have already
        updated whichever objects they directly drive. From there:
        1. Anything activated but now disabled (a prerequisite dropped)
           is forced back off.
        2. Anything whose requisites-met state (self.activated AND all
           corequisites activated) just changed fires its consequents:
           newly met -> activate each consequent target (if that
           target isn't itself disabled); newly unmet -> deactivate
           CONTINUOUS consequent targets only (ONE_SHOT ones are never
           auto-undone).
        Iterates to a fixed point so arbitrarily chained links (A's
        consequent is B, B's is C, ...) resolve within one tick, same
        as everything else in this deterministic simulation."""
        activatables = [o for o in self.level_objects if isinstance(o, Activatable)]
        for _ in range(len(activatables) + 1):
            changed = False
            for obj in activatables:
                if obj.activated and obj.is_disabled():
                    obj._set_activated(False, self)
                    changed = True
            for obj in activatables:
                met = obj.requisites_currently_met()
                if met == obj._requisites_met:
                    continue
                obj._requisites_met = met
                for cons in obj.consequents:
                    target = cons.target
                    if met:
                        if not target.activated and not target.is_disabled():
                            target._set_activated(True, self)
                            changed = True
                    elif cons.mode == ConsequentMode.CONTINUOUS and target.activated:
                        target._set_activated(False, self)
                        changed = True
            if not changed:
                break

    def queue_notification(self, text):
        self.notification_queue.append(text)

    def dismiss_notification(self):
        if self.notification_queue:
            self.notification_queue.pop(0)

    # --- main tick -----------------------------------------------------
    def step(self, dt):
        """Normal, real-time play. Reconstruction (inside request_jump)
        calls _step_internal directly instead, so a mid-reconstruction
        world state never triggers a premature win/loss check. Also
        refuses to advance while a TextNotification is pending -- the
        same defense-in-depth as the game_over guard, so a caller that
        forgets to check notification_queue still can't sneak ticks
        past an unread message."""
        if self.game_over or self.notification_queue:
            return
        self._step_internal(dt)
        self._check_win_loss()

    def _sync_active_ghosts(self):
        for version in self.timeline.all_versions:
            if version is self.timeline.current_version:
                continue
            window_open = (version.jump_tick is not None and
                           version.start_tick <= self.tick < version.jump_tick)
            has_pawn = version.version_id in self.active_ghosts
            # An orphaned version -- its premise was contradicted by events --
            # isn't called up as a ghost except inside its own lineage (the
            # history that led to whoever is live). One that is already on
            # stage finishes its window rather than vanishing mid-scene.
            hidden = (self.timeline.is_orphaned(version) and version.version_id not in self._focus_ids)
            if window_open and not has_pawn and not hidden:
                pawn = Player(*version.spawn_position)
                pawn.hp = _clamp_hp(version.starting_hp)
                pawn.ammo_pools = dict(version.starting_ammo)
                pawn.load_inventory(version.starting_inventory)
                pawn.is_ghost = True
                pawn.version_label = version.label
                pawn.controller = ReplayController(version.recording)
                self.active_ghosts[version.version_id] = pawn
            elif not window_open and has_pawn:
                pawn = self.active_ghosts[version.version_id]
                self._finalize_hp(version, pawn.hp)
                self._finalize_ammo(version, dict(pawn.ammo_pools))
                outcome = pawn.inventory_snapshot()
                self._check_child_premise(version, outcome)
                version.inventory_at_jump = outcome  # raw snapshot only; sweep is separate
                del self.active_ghosts[version.version_id]

    def _check_child_premise(self, version, outcome):
        """A ghost has just finished its run. Its child was born holding
        some items; that is the child's premise. The rule is the same
        "more is fine, less breaks the chain" as for required markers:
        if the ghost ended up holding AT LEAST everything the child was
        born with (counting copies), the premise held. If anything is
        missing -- fewer copies, or a different item altogether (say, a
        later self grabbed it first, so the earlier self never got it) --
        the premise didn't happen in this timeline and the child is
        orphaned. Extra items are harmless.

        The correction itself still flows through the usual deferred
        sweep; this only records that the child no longer belongs to any
        timeline but its own lineage."""
        child = version.child
        if child is None:
            return
        missing = Counter(child.starting_inventory) - Counter(outcome)   # per-item shortfall, positives only
        if missing:
            child.orphaned = True

    def _step_internal(self, dt):
        self.dynamic_objects.extend(self._pending_dynamic_objects)
        self._pending_dynamic_objects = []

        self._sync_active_ghosts()

        player_pawns = self.player_lineage_pawns()
        actions_this_tick = {}
        for pawn in player_pawns:
            action = pawn.controller.get_action(self.tick, self, pawn)
            actions_this_tick[id(pawn)] = action
            pawn.apply_action(action, dt, self)
            if pawn is self.live_pawn:
                self.timeline.current_version.recording.append(self.tick, action)

        all_objects = self.level_objects + self.dynamic_objects
        for obj in all_objects:
            obj.on_tick(self, self.tick)

        for pawn in player_pawns:
            action = actions_this_tick[id(pawn)]
            touching_ids_this_tick = set()
            for obj in all_objects:
                if not obj.rect:
                    continue
                inside = obj.rect.collidepoint(pawn.x, pawn.y)
                if not (inside or obj.interact_rect().collidepoint(pawn.x, pawn.y)):
                    continue
                if action.interact:
                    touching_ids_this_tick.add(id(obj))
                    # Rising edge only: holding interact toggles once per
                    # approach, not once per tick. Walking away and back
                    # (or releasing and pressing again) resets the edge.
                    if id(obj) not in pawn._interacting_with_ids:
                        obj.on_interact(self, pawn)
                if inside:
                    obj.on_overlap(self, pawn)
            pawn._interacting_with_ids = touching_ids_this_tick

        self.dynamic_objects = [o for o in self.dynamic_objects if not getattr(o, "consumed", False)]

        for unit in self.enemies + self.npcs:
            if not unit.alive:
                continue
            controller = self.unit_controllers[unit.object_id]
            u_action = controller.get_action(self.tick, self, unit)
            unit.apply_action(u_action, dt, self)
            if unit.alive:
                for obj in self.level_objects:
                    if obj.rect and obj.rect.collidepoint(unit.x, unit.y):
                        obj.on_unit_overlap(self, unit)

        self._release_delayed_shots()
        for bullet in self.bullets:
            steps = bullet.substeps(dt)
            if steps == 1:
                bullet.update(dt, self)
                continue
            # A fast bullet moves in several small steps, checking for hits
            # after each, so it can't tunnel through a thin wall or a pawn.
            sub_dt = dt / steps
            targets = self._bullet_targets(player_pawns)
            for _ in range(steps):
                bullet.update(sub_dt, self)
                if not bullet.alive:
                    break
                if self._bullet_hit_pawn(bullet, targets) or self._bullet_hit_object(bullet):
                    break
        self._resolve_bullet_hits(player_pawns)
        self._resolve_bullet_object_hits()
        self.bullets = [b for b in self.bullets if b.alive]

        # Runs last so it picks up every direct trigger from this same
        # tick -- interact, overlap/on_tick (MixingPad, Platform), AND
        # the bullet-driven Target toggle just above -- not just
        # whichever ran before it used to.
        self._reevaluate_activations()

        self.tick += 1

    def _bullet_targets(self, player_pawns):
        return player_pawns + [e for e in self.enemies if e.alive] + [n for n in self.npcs if n.alive]

    def _bullet_hit_pawn(self, bullet, targets):
        """Apply this bullet to the first pawn it's touching, if any."""
        if not bullet.alive:
            return False
        for target in targets:
            if not getattr(target, "alive", True):
                continue
            if bullet.owner_id is not None and getattr(target, "object_id", None) == bullet.owner_id:
                continue                      # never hits the pawn that fired it
            if not self.bullet_can_hurt(bullet, target):
                continue
            if math.hypot(bullet.x - target.x, bullet.y - target.y) < (target.radius + bullet.radius):
                target.take_damage(bullet.damage, self)
                bullet.alive = False
                return True
        return False

    def _bullet_hit_object(self, bullet):
        """Target is the only level object that currently cares about
        being shot (any faction's bullet) -- it isn't a blocking
        obstacle, so Bullet.update's wall check never stops it on its
        own the way a closed Door would."""
        if not bullet.alive:
            return False
        for obj in self.level_objects:
            if isinstance(obj, Target) and obj.rect and obj.rect.collidepoint(bullet.x, bullet.y):
                obj.on_shot(self)
                bullet.alive = False
                return True
        return False

    def _resolve_bullet_hits(self, player_pawns):
        targets = self._bullet_targets(player_pawns)
        for bullet in self.bullets:
            self._bullet_hit_pawn(bullet, targets)

    def _resolve_bullet_object_hits(self):
        for bullet in self.bullets:
            self._bullet_hit_object(bullet)

    def _check_win_loss(self):
        """Player death is always a loss; so is any loss objective. A win
        needs one satisfied win objective ("any" mode, the default) or
        every declared win objective satisfied together ("all" mode)."""
        if self.player_lineage_hp() <= 0:
            self.game_over, self.victory = True, False
            return
        win_results = []
        for objective in self.objectives:
            status = objective.check(self)
            if status == ObjectiveStatus.LOST:
                self.game_over, self.victory = True, False
                return
            if getattr(objective, "kind", "win") == "win":
                win_results.append(status == ObjectiveStatus.WON)
        if win_results:
            won = all(win_results) if self.level_spec.win_mode == "all" else any(win_results)
            if won:
                self.game_over, self.victory = True, True
                return
