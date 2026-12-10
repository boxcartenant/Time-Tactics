"""Physical bodies and projectiles.

Pawn doesn't know or care who's driving it -- that's the Controller's
job (see actions.py). This separation is what lets a future ghost just
plug a ReplayController into the same Pawn class instead of needing a
parallel implementation.
"""
from __future__ import annotations
import itertools
import math

import math
from collections import Counter

import constants as C
from units import Faction
from weapons import WEAPONS, WEAPON_ORDER, Tuning, get_weapon

_object_ids = itertools.count(1)


class Pawn:
    def __init__(self, x, y, radius, max_hp, speed, color):
        self.object_id = next(_object_ids)
        self.x, self.y = x, y
        self.radius = radius
        self.max_hp = max_hp
        self.hp = max_hp
        self.speed = speed
        self.color = color
        self.alive = True
        self.aim_x, self.aim_y = 1.0, 0.0
        self._fire_cooldown_remaining = 0.0
        self._status_until = {}  # name -> tick at which the status expires
        self._last_logged_direction = None  # for movement-event logging
        self._interacting_with_ids = set()  # object ids touched+interacting last tick -- rising-edge detection
        self.shots_fired = {}               # weapon name -> trigger pulls so far; patterns key off this (deterministic)

    def set_status(self, name, until_tick):
        self._status_until[name] = until_tick

    def has_status(self, name, tick):
        return self._status_until.get(name, -1) > tick

    def status_remaining_ticks(self, name, tick):
        until = self._status_until.get(name)
        return max(0, until - tick) if until is not None else 0

    def apply_action(self, action, dt, world):
        if not self.alive:
            return

        mx, my = action.move_x, action.move_y
        mag = math.hypot(mx, my)
        moved_x = moved_y = 0
        if mag > 1e-4:
            nx, ny = mx / mag, my / mag
            new_x = world.resolve_wall_collision_x(self, self.x + nx * self.speed * dt)
            new_y = world.resolve_wall_collision_y(self, self.y + ny * self.speed * dt)
            # 8-way direction actually achieved this tick -- 0 on an axis
            # if a wall blocked it, even though the *intent* didn't change.
            # This is what makes "stopped against a wall" show up as a
            # direction-change event too, not just player/AI decisions.
            moved_x = 0 if new_x == self.x else (1 if nx > 0 else -1)
            moved_y = 0 if new_y == self.y else (1 if ny > 0 else -1)
            self.x, self.y = new_x, new_y

        direction = (moved_x, moved_y)
        if direction != self._last_logged_direction:
            world.ledger.log(world.tick, "movement", {
                "object_id": self.object_id, "x": self.x, "y": self.y,
                "dir_x": moved_x, "dir_y": moved_y, "speed": self.speed,
            })
            self._last_logged_direction = direction

        if action.aim_x or action.aim_y:
            self.aim_x, self.aim_y = action.aim_x, action.aim_y

        if action.switch_weapon:
            self.on_switch_weapon()
        if action.drop:
            self.on_drop_weapon(world)

        self._fire_cooldown_remaining = max(0.0, self._fire_cooldown_remaining - dt)
        if action.fire and self._fire_cooldown_remaining <= 0.0:
            self.fire(world)

    def on_switch_weapon(self):
        pass

    def on_drop_weapon(self, world):
        pass

    def fire(self, world):
        raise NotImplementedError

    def take_damage(self, amount, world):
        if not self.alive:
            return
        self.hp -= amount
        if self.hp <= 0:
            self.hp = 0
            self.alive = False
            world.on_death(self)


_ORDER_INDEX = {name: i for i, name in enumerate(WEAPON_ORDER)}


def _weapon_sort_key(name):
    return (_ORDER_INDEX.get(name, len(_ORDER_INDEX)), name)


class WeaponInventory:
    """The extra weapons a player carries (the pistol is always carried and
    isn't stored here), as a *multiset*: two rifles are two copies, which
    the timeline's inventory bookkeeping needs. Iteration is always in
    registry order, never set order, so anything that picks "the first
    weapon" behaves identically in a live run and in a ghost's replay."""

    def __init__(self, counts=None):
        self._counts = {}
        for kind, n in dict(counts or {}).items():
            if n > 0:
                self._counts[kind] = int(n)

    def add(self, kind, n=1):
        self._counts[kind] = self._counts.get(kind, 0) + n

    def discard(self, kind):
        n = self._counts.get(kind, 0)
        if n <= 1:
            self._counts.pop(kind, None)
        else:
            self._counts[kind] = n - 1

    def count(self, kind):
        return self._counts.get(kind, 0)

    def counts(self):
        return dict(self._counts)

    def clear(self):
        self._counts.clear()

    def __contains__(self, kind):
        return self._counts.get(kind, 0) > 0

    def __iter__(self):
        return iter(sorted(self._counts, key=_weapon_sort_key))

    def __len__(self):
        return len(self._counts)

    def __bool__(self):
        return bool(self._counts)

    def __repr__(self):
        return f"WeaponInventory({self._counts})"


class Player(Pawn):
    def __init__(self, x, y):
        super().__init__(x, y, C.PLAYER_RADIUS, C.PLAYER_MAX_HP, C.PLAYER_SPEED, C.BLUE)
        self.faction = Faction.PLAYER
        self.weapons = WeaponInventory()  # extra weapons beyond the always-available pistol
        self.selected_weapon = "pistol"   # what actually fires -- see on_switch_weapon / fire
        # Rounds per weapon. A missing entry means none; None means unlimited.
        # Propagates per-version, see World._finalize_ammo.
        self.ammo_pools = {"pistol": C.PISTOL_START_AMMO}
        self.ingredients = {}             # color_index -> count held; see drop_ingredient / MixingPad
        self.version_label = ""           # which Version this body currently represents
        self.is_ghost = False             # True when driven by a ReplayController (rendering hint)

    # --- ammo -------------------------------------------------------------
    @property
    def ammo(self):
        """Pistol rounds (the original single-pool ammo)."""
        return self.ammo_pools.get("pistol", 0)

    @ammo.setter
    def ammo(self, value):
        self.ammo_pools["pistol"] = value

    def ammo_of(self, weapon):
        """Rounds left for a weapon: an int, or None for unlimited."""
        return self.ammo_pools.get(weapon, 0)

    def add_ammo(self, weapon, amount):
        pool = self.ammo_pools.get(weapon, 0)
        if pool is not None:                 # unlimited stays unlimited
            self.ammo_pools[weapon] = pool + amount

    def grant_weapon(self, kind, ammo):
        """Pick up a weapon: one more copy, plus its ammo (None = unlimited)."""
        self.weapons.add(kind)
        if ammo is None:
            self.ammo_pools[kind] = None
        else:
            self.add_ammo(kind, ammo)

    def can_use(self, weapon):
        if weapon != "pistol" and weapon not in self.weapons:
            return False
        pool = self.ammo_pools.get(weapon, 0)
        return pool is None or pool > 0

    # --- inventory snapshots (what the timeline carries through a jump) ------
    def inventory_snapshot(self):
        """Everything carried that travels with the player through time:
        weapon copies and ingredients, as one Counter."""
        items = Counter(self.weapons.counts())
        for color, n in self.ingredients.items():
            if n > 0:
                items[f"ingredient:{color}"] += n
        return items

    def load_inventory(self, items):
        self.weapons.clear()
        self.ingredients = {}
        for key, n in dict(items).items():
            if n <= 0:
                continue
            if key.startswith("ingredient:"):
                self.ingredients[int(key.split(":", 1)[1])] = n
            else:
                self.weapons.add(key, n)

    # --- switching / dropping ------------------------------------------------
    def on_switch_weapon(self):
        """Manual, at-will weapon cycling -- this is player agency. A
        ghost only ever calls this if switching was in its *original*
        recording; anything it does with a weapon it didn't originally
        have comes from the automatic fallback in fire() instead."""
        available = ["pistol"] + list(self.weapons)
        if len(available) <= 1:
            return
        idx = available.index(self.selected_weapon) if self.selected_weapon in available else 0
        self.selected_weapon = available[(idx + 1) % len(available)]

    def on_drop_weapon(self, world):
        if not self.weapons:
            return
        kind = self.selected_weapon if self.selected_weapon in self.weapons else next(iter(self.weapons))
        copies = self.weapons.count(kind)
        pool = self.ammo_pools.get(kind, 0)
        if copies == 1:
            share = pool                      # the last copy takes all its rounds with it
            self.ammo_pools.pop(kind, None)
        elif pool is None:
            share = None                      # unlimited stays unlimited on both sides
        else:
            share = pool // copies
            self.ammo_pools[kind] = pool - share
        self.weapons.discard(kind)
        if self.selected_weapon == kind and kind not in self.weapons:
            self.selected_weapon = "pistol"
        world.spawn_dropped_item(self.x, self.y, kind, dropped_by=self.object_id, ammo=share)

    def drop_ingredient(self, world, color_index):
        """Menu-driven (see main.py's inventory panel), not a real-time
        Action field like weapon drop -- ingredients have no 'selected'
        concept, so the menu names which color to drop. Drops at the
        pawn's current position."""
        held = self.ingredients.get(color_index, 0)
        if held <= 0:
            return False
        self.ingredients[color_index] = held - 1
        if self.ingredients[color_index] <= 0:
            del self.ingredients[color_index]
        world.spawn_dropped_item(self.x, self.y, "ingredient", dropped_by=self.object_id,
                                  color_index=color_index)
        return True

    # --- firing ----------------------------------------------------------------
    def _fallback_weapon(self):
        """First carried weapon (pistol, then registry order) that can fire."""
        for weapon in ["pistol"] + list(self.weapons):
            if self.can_use(weapon):
                return weapon
        return None

    def fire(self, world):
        weapon = self.selected_weapon
        if weapon != "pistol" and weapon not in self.weapons:
            weapon = "pistol"  # lost it (dropped, or never had it) -- fall back
        if not self.can_use(weapon):
            # Automatic fallback: the only mechanism available to a ghost
            # that ended up with a weapon its original recording never
            # knew about. Applies to the live player too, harmlessly --
            # you'd have pressed switch yourself if you wanted this.
            weapon = self._fallback_weapon()
            if weapon is None:
                return  # out of ammo, nothing else to switch to
        self.selected_weapon = weapon

        wdef = get_weapon(weapon)
        pool = self.ammo_pools.get(weapon, 0)
        if pool is not None:
            self.ammo_pools[weapon] = pool - 1
        if weapon == "pistol":
            world.ledger.log(world.tick, "pistol_shot", {"source": self.version_label})
        self._fire_cooldown_remaining = wdef.player.cooldown
        world.fire_weapon(self, wdef, wdef.player, Faction.PLAYER, wdef.color)

    def take_damage(self, amount, world):
        """Player-lineage HP propagates forward through the timeline on
        jump (see World._finalize_hp), not a live shared pool:
        wound a past self and the damage carries to whoever comes after
        it, not to everyone simultaneously. Local hp is what each body's
        own health bar shows; it never causes this pawn to stop existing."""
        self.hp = max(0, self.hp - amount)
        world.ledger.log_damage(world.tick, amount, target="player_lineage",
                                 source=self.version_label)


class _UnitWeapon:
    """Runtime weapon state for a Combatant (damage already difficulty-
    scaled; ammo mutates as it fires). None ammo == unlimited."""
    __slots__ = ("weapon_type", "damage", "fire_cooldown", "ammo")

    def __init__(self, weapon_type, damage, fire_cooldown, ammo):
        self.weapon_type = weapon_type
        self.damage = damage
        self.fire_cooldown = fire_cooldown
        self.ammo = ammo


class Combatant(Pawn):
    """A non-player unit -- either faction (ENEMY or NPC) uses this
    exact same class; every stat and every behavior comes from the
    UnitSpec that placed it (units.py). Anything the level maker left
    as None falls back to the DEFAULT_UNIT_* constants. Only ENEMY-
    faction units get the difficulty multiplier applied to hp/damage;
    NPCs are level-scripted and difficulty-independent.

    A Combatant carries an inventory of weapons and fires the first one
    that still has ammo -- so a limited-ammo rifle followed by an
    unlimited pistol falls back to the pistol on its own. The familiar
    damage / fire_cooldown / weapon_type / ammo attributes describe
    whichever weapon would fire right now.

    Movement/targeting/fire *decisions* live in UnitAIController
    (actions.py) -- this class only holds the resulting configuration
    and the raw stats/state (hp, ammo, waypoint progress) that make
    those decisions deterministic and replay-safe across
    reconstructions, exactly like the old Enemy class did."""

    def __init__(self, unit_spec):
        max_hp = unit_spec.max_hp if unit_spec.max_hp is not None else C.DEFAULT_UNIT_MAX_HP
        speed = unit_spec.speed if unit_spec.speed is not None else C.DEFAULT_UNIT_SPEED
        mult = C.difficulty_multiplier() if unit_spec.faction == Faction.ENEMY else 1.0
        max_hp *= mult

        color = C.RED if unit_spec.faction == Faction.ENEMY else C.TEAL
        super().__init__(unit_spec.x, unit_spec.y, C.UNIT_RADIUS, max_hp, speed, color)

        self.faction = unit_spec.faction
        self.friendly_fire = None         # effective rules, resolved by World (override, else the level's)
        self.npc_player_damage = None
        self.weapons = []
        for ws in unit_spec.weapons:
            defaults = get_weapon(ws.weapon_type).unit
            damage = (ws.damage if ws.damage is not None else defaults.damage) * mult
            cooldown = ws.fire_cooldown if ws.fire_cooldown is not None else defaults.cooldown
            self.weapons.append(_UnitWeapon(ws.weapon_type, damage, cooldown, ws.ammo))

        self.movement_mode = unit_spec.movement_mode
        self.waypoints = list(unit_spec.waypoints)
        self.fixed_distance = (unit_spec.fixed_distance if unit_spec.fixed_distance is not None
                                else C.DEFAULT_UNIT_FIXED_DISTANCE)

        self.target_mode = unit_spec.target_mode
        self.specific_target_id = unit_spec.specific_target_id
        self.fire_mode = unit_spec.fire_mode

        self._waypoint_index = 0    # AI-owned scratch state; see UnitAIController._follow_path
        self._path_finished = False

    # --- weapon inventory ------------------------------------------------
    def active_weapon(self):
        """The weapon that would fire right now: first with ammo left."""
        for weapon in self.weapons:
            if weapon.ammo is None or weapon.ammo > 0:
                return weapon
        return None

    def can_fire(self):
        return self.active_weapon() is not None

    def _display_weapon(self):
        return self.active_weapon() or (self.weapons[0] if self.weapons else None)

    @property
    def damage(self):
        weapon = self._display_weapon()
        return weapon.damage if weapon else 0

    @property
    def fire_cooldown(self):
        weapon = self._display_weapon()
        return weapon.fire_cooldown if weapon else C.DEFAULT_UNIT_FIRE_COOLDOWN

    @property
    def weapon_type(self):
        weapon = self._display_weapon()
        return weapon.weapon_type if weapon else None

    @property
    def ammo(self):
        """Rounds left in the active weapon (None = unlimited); 0 once
        everything it carries is dry, or if it carries nothing."""
        weapon = self.active_weapon()
        return weapon.ammo if weapon else 0

    def fire(self, world):
        weapon = self.active_weapon()
        if weapon is None:
            return
        if weapon.ammo is not None:
            weapon.ammo -= 1
        self._fire_cooldown_remaining = weapon.fire_cooldown
        wdef = get_weapon(weapon.weapon_type)
        bullet_color = C.ORANGE if self.faction == Faction.ENEMY else C.LAVENDER
        tuning = Tuning(weapon.damage, weapon.fire_cooldown, wdef.unit.bullet_speed)
        world.fire_weapon(self, wdef, tuning, self.faction, bullet_color)


class Bullet:
    """One projectile. Beyond position/velocity/damage it can carry a hit
    radius, a maximum range, a number of wall ricochets, and a cosmetic
    tracer length -- all set by whatever weapon fired it (see weapons.py)."""

    def __init__(self, x, y, vx, vy, damage, owner_faction, color, radius=C.BULLET_RADIUS,
                 range_px=None, bounces=0, trail=0.0, friendly_fire=False, npc_player_damage=False, owner_id=None):
        self.x, self.y = x, y
        self.vx, self.vy = vx, vy
        self.damage = damage
        self.owner_faction = owner_faction  # a Faction value -- see world.bullet_can_hurt
        self.owner_id = owner_id            # who fired it; a bullet never hits its own shooter
        self.color = color
        self.radius = radius
        self.range_left = range_px          # None = unlimited
        self.bounces_left = bounces
        self.trail = trail                  # seconds of tracer behind it (drawing only)
        self.friendly_fire = friendly_fire              # shooter may hurt its own faction
        self.npc_player_damage = npc_player_damage      # shooter (an NPC) may hurt the player
        self.alive = True

    def substeps(self, dt):
        """A bullet that would travel more than BULLET_MAX_STEP pixels in
        one tick is advanced in smaller steps (with hit checks between),
        so a very fast one can't skip over a thin wall or a pawn."""
        travel = math.hypot(self.vx, self.vy) * dt
        return max(1, math.ceil(travel / C.BULLET_MAX_STEP))

    def update(self, dt, world):
        nx, ny = self.x + self.vx * dt, self.y + self.vy * dt
        if world.is_out_of_bounds(nx, ny):
            self.alive = False
            return
        if world.bullet_hits_wall(nx, ny):
            if self.bounces_left <= 0:
                self.x, self.y = nx, ny
                self.alive = False
                return
            # Ricochet: find which face was struck by testing each axis alone.
            blocked_x = world.bullet_hits_wall(nx, self.y)
            blocked_y = world.bullet_hits_wall(self.x, ny)
            if blocked_x and not blocked_y:
                self.vx = -self.vx
            elif blocked_y and not blocked_x:
                self.vy = -self.vy
            else:                      # a corner (or both faces): straight back
                self.vx, self.vy = -self.vx, -self.vy
            self.bounces_left -= 1
            return                     # stay put this step; move off the wall next
        moved = math.hypot(nx - self.x, ny - self.y)
        self.x, self.y = nx, ny
        if self.range_left is not None:
            self.range_left -= moved
            if self.range_left <= 0:
                self.alive = False
