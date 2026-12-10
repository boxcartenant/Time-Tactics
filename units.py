"""UnitSpec: the data contract for placing enemies and NPCs.

Mirrors level_objects.py/objectives.py -- a level file's only job is to
build instances of these and hand them to LevelSpec.units; World turns
each one into a live Combatant pawn (entities.py) driven by a
UnitAIController (actions.py). Nothing here does any simulation.

Enemies and NPCs are the exact same underlying thing (a Combatant with
every stat/behavior configurable) that differ only in `faction`:
- ENEMY: hostile to the player, difficulty-scaled (see
  constants.difficulty_multiplier -- applied to hp/damage only, and
  only for this faction; NPCs are level-scripted and difficulty-
  independent).
- NPC: an independent faction. Can fight enemies, other NPCs, the
  player, everyone, or no one. Whether its shots can actually HURT a
  given target is a separate, level-controlled matter: same-faction
  damage ("friendly fire") and player<->NPC damage are both off by
  default and switched on per level (LevelSpec), with an optional
  per-unit override (friendly_fire / player_damage below).

Every stat field left as None falls back to the DEFAULT_UNIT_* engine
default in constants.py, so a level maker only has to set what it
wants to override.

A unit carries an inventory of weapons (WeaponSpec). It fires the first
one that still has ammo, so a unit with a limited-ammo rifle and an
unlimited pistol naturally falls back to the pistol when the rifle runs
dry. The older single-weapon fields (weapon_type / ammo / damage /
fire_cooldown) are still accepted as a shorthand for "one weapon" --
they're only read when `weapons` isn't given.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import ClassVar, List, Optional, Tuple

import constants as C
from schema import Prop
from weapons import weapon_names


class Faction(Enum):
    PLAYER = "player"
    ENEMY = "enemy"
    NPC = "npc"


class MovementMode(Enum):
    STATIONARY = "stationary"                    # stay still
    SEEK_HOLD_DISTANCE = "seek_hold_distance"     # default: approach/retreat to hold fixed_distance from its target
    PATH_ONE_WAY = "path_one_way"                 # walk waypoints in order, stop for good at the last one
    PATH_LOOP = "path_loop"                       # walk waypoints in order, loop from last back to first forever
    PATH_STOP_ON_PROXIMITY = "path_stop_on_proximity"  # walk the path, but hold still while target is within fixed_distance
    PATH_STOP_TO_SHOOT = "path_stop_to_shoot"     # walk the path, but hold still whenever it would actually fire


class TargetMode(Enum):
    NEAREST_PLAYER = "nearest_player"     # default. Any faction may pick it; whether the shots can
                                          # actually hurt depends on the damage rules (see World)
    NEAREST_ENEMY = "nearest_enemy"
    NEAREST_NPC = "nearest_npc"
    SPECIFIC_NPC = "specific_npc"         # needs specific_target_id or target_spec
    ANY_OTHER_FACTION = "any_other_faction"   # shown as "All": nearest of any faction but its own
    NONE = "none"                          # don't shoot -- may still move


class FireMode(Enum):
    CONSTANT = "constant"                  # default: fire whenever a target is in range
    LINE_OF_SIGHT_ONLY = "line_of_sight_only"  # also requires a clear line of sight (walls/doors block it)


_PATH_MODES = (MovementMode.PATH_ONE_WAY, MovementMode.PATH_LOOP,
               MovementMode.PATH_STOP_ON_PROXIMITY, MovementMode.PATH_STOP_TO_SHOOT)


@dataclass
class WeaponSpec:
    """One weapon in a unit's inventory. Blank (None) damage/cooldown
    fall back to the weapon type's defaults (weapons.py);
    blank ammo means unlimited."""
    weapon_type: str = "pistol"
    ammo: Optional[int] = None
    damage: Optional[float] = None
    fire_cooldown: Optional[float] = None

    PROPERTIES: ClassVar[list] = [
        Prop("weapon_type", "Type", "choice", choices=lambda _w: weapon_names()),
        Prop("ammo", "Ammo", "int", min=0, max=999, optional=True,
             help="Blank = unlimited."),
        Prop("damage", "Damage", "float", min=0, max=1000, optional=True,
             help="Blank = this weapon type's default."),
        Prop("fire_cooldown", "Fire delay (s)", "float", min=0.02, max=30, optional=True,
             help="Blank = this weapon type's default."),
    ]


@dataclass
class PlayerWeaponSpec(WeaponSpec):
    """A weapon the player starts the level carrying: just its type and how
    many rounds it has (blank = unlimited)."""
    PROPERTIES: ClassVar[list] = [
        Prop("weapon_type", "Type", "choice",
             choices=lambda _w: [n for n in weapon_names() if n != "pistol"]),
        Prop("ammo", "Ammo", "int", min=0, max=999, optional=True, help="Blank = unlimited."),
    ]


_TARGET_LABELS = {TargetMode.NEAREST_PLAYER: "Player", TargetMode.NEAREST_ENEMY: "Enemy",
                  TargetMode.NEAREST_NPC: "NPC", TargetMode.SPECIFIC_NPC: "Specific NPC",
                  TargetMode.ANY_OTHER_FACTION: "All (anyone else)", TargetMode.NONE: "Nobody"}
_RULE_LABELS = {None: "Map default", True: "On", False: "Off"}


@dataclass
class UnitSpec:
    x: float
    y: float
    faction: Faction = Faction.ENEMY

    # Combat stats -- None means "use the difficulty-scaled default".
    max_hp: Optional[float] = None
    speed: Optional[float] = None
    # Single-weapon shorthand; only read when `weapons` is None.
    fire_cooldown: Optional[float] = None
    damage: Optional[float] = None
    weapon_type: str = "pistol"
    ammo: Optional[int] = None             # None == infinite
    weapons: Optional[List[WeaponSpec]] = None

    # Movement / intelligence.
    movement_mode: MovementMode = MovementMode.SEEK_HOLD_DISTANCE
    waypoints: List[Tuple[float, float]] = field(default_factory=list)
    fixed_distance: Optional[float] = None  # None -> DEFAULT_UNIT_FIXED_DISTANCE

    # Attack / intelligence.
    target_mode: TargetMode = TargetMode.NEAREST_PLAYER
    specific_target_id: Optional[int] = None  # runtime Combatant id (code-built levels / tests)
    target_spec: Optional["UnitSpec"] = None  # which placed NPC SPECIFIC_NPC means (editor levels)
    fire_mode: FireMode = FireMode.CONSTANT

    # Damage-rule overrides. None = follow the level's setting (Level Info).
    friendly_fire: Optional[bool] = None    # this unit's shots may hurt its own faction
    player_damage: Optional[bool] = None    # an NPC's shots may hurt the player, and the player's may hurt it

    PROPERTIES: ClassVar[list] = [
        Prop("faction", "Faction", "enum", enum=Faction,
             choices=[Faction.ENEMY, Faction.NPC]),
        Prop("max_hp", "Health", "float", min=1, max=9999, optional=True,
             help="Blank = default. Enemy health is scaled by difficulty."),
        Prop("speed", "Move speed", "float", min=0, max=600, optional=True),
        Prop("weapons", "Weapons", "weapons"),
        Prop("movement_mode", "Movement", "enum", enum=MovementMode),
        Prop("waypoints", "Waypoints", "points",
             visible_if=lambda u: u.movement_mode in _PATH_MODES),
        Prop("fixed_distance", "Hold distance", "float", min=0, max=2000, optional=True,
             visible_if=lambda u: u.movement_mode in (MovementMode.SEEK_HOLD_DISTANCE,
                                                       MovementMode.PATH_STOP_ON_PROXIMITY)),
        Prop("target_mode", "Attacks", "enum", enum=TargetMode, labels=_TARGET_LABELS),
        Prop("target_spec", "Specific NPC", "unit_ref",
             visible_if=lambda u: u.target_mode == TargetMode.SPECIFIC_NPC),
        Prop("fire_mode", "Shoots", "enum", enum=FireMode,
             visible_if=lambda u: u.target_mode != TargetMode.NONE),
        Prop("friendly_fire", "Friendly fire", "tristate", labels=_RULE_LABELS,
             help="Whether this unit's shots can hurt its own faction. Map default = the Level Info setting."),
        Prop("player_damage", "Player <-> NPC damage", "tristate", labels=_RULE_LABELS,
             visible_if=lambda u: u.faction == Faction.NPC,
             help="Whether this NPC and the player can hurt each other. Map default = the Level Info setting."),
    ]

    def __post_init__(self):
        if self.weapons is None:
            self.weapons = [WeaponSpec(self.weapon_type, self.ammo, self.damage, self.fire_cooldown)]
        found = self.problems()
        if found:
            raise ValueError(found[0])

    def problems(self) -> List[str]:
        """Every way this spec is currently invalid. __post_init__ raises
        on the first; the editor shows them all as warnings instead, since
        a half-configured unit is a normal state while someone's editing."""
        found = []
        if self.movement_mode in _PATH_MODES and not self.waypoints:
            found.append(f"{self.movement_mode} requires at least one waypoint")
        if (self.target_mode == TargetMode.SPECIFIC_NPC
                and self.specific_target_id is None and self.target_spec is None):
            found.append("TargetMode.SPECIFIC_NPC requires specific_target_id (or a picked NPC)")
        if (self.target_spec is not None and self.target_mode == TargetMode.SPECIFIC_NPC
                and self.target_spec.faction != Faction.NPC):
            found.append("Specific-NPC target must be an NPC")
        return found

    def on_properties_changed(self):
        """Editor hook: quietly repair combinations that just became
        impossible rather than leaving a hard error behind."""
        if self.faction != Faction.NPC:
            self.player_damage = None       # only meaningful for NPCs
