"""EditorDocument: the editable form of a level, plus its save format.

The level maker edits an EditorDocument; the game plays a LevelSpec. The
two convert freely (to_spec / from_spec), and a document round-trips
through plain JSON (to_dict / from_dict, save / load). Because every
editable object declares its own PROPERTIES schema (schema.py), neither
the save format nor the editor contains a per-type list of attributes:
serialization is a generic walk over each object's declared properties,
plus its rect and (for logic objects) its prerequisite / corequisite /
consequent links, stored as indices into the document's object list.

Entity categories, in the order the editor stacks them (bottom -> top):
  rooms     floor areas (Room)
  walls     solid geometry (Wall)
  regions   win/loss regions drawn on the map (RegionObjective)
  objects   every LevelObject: logic objects, pickups, level text
  units     enemies and NPCs (UnitSpec)
  extra_spawns  placeholder starts for additional players (not used in play yet)
  spawn     the single player start (PlayerSpawn)

Loading a built-in, code-defined level into the editor (from_spec) wraps
that LevelSpec's own objects, so they should be freshly built ones.
"""
from __future__ import annotations
import json
import os
import re

import pygame

import constants as C
from schema import Prop, properties_of, notify_changed
from units import UnitSpec, WeaponSpec, PlayerWeaponSpec, Faction, TargetMode
from weapons import get_weapon
from activation import Activatable, ConsequentMode, CorequisiteMode
from level_objects import (Door, Terminal, FreezeTrigger, KillGate, MixingPad, Target,
                           Platform, TextNotification, Pickup, LevelText)
from objectives import (REGION_TYPES, TOGGLE_TYPES, RegionObjective, PlayerEntersRegion)
from level_spec import LevelSpec
from entities import WEAPON_ORDER

FORMAT_VERSION = 1

OBJECT_TYPES = {cls.__name__: cls for cls in (
    Door, Terminal, FreezeTrigger, KillGate, MixingPad, Target, Platform,
    TextNotification, Pickup, LevelText)}
REGION_BY_NAME = {cls.__name__: cls for cls in REGION_TYPES}


# --------------------------------------------------------------- editor-only entities

class Wall:
    """Solid geometry. (LevelSpec stores plain Rects; this wrapper just
    gives the editor something with the same shape as everything else.)"""
    PROPERTIES = []
    SIZABLE = True
    EDITOR_NAME = "Wall"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (20, 100)

    def __init__(self, rect):
        self.rect = rect

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)


class Room:
    """A floor area; purely visual (and a label for the author)."""
    PROPERTIES = [Prop("label", "Label", "str")]
    SIZABLE = True
    EDITOR_NAME = "Room"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (200, 160)

    def __init__(self, rect, label=""):
        self.rect = rect
        self.label = label

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)


class PlayerSpawn:
    """Where (and with what) the player begins. There is exactly one."""
    PROPERTIES = [
        Prop("hp", "Starting health", "int", min=1, max=int(C.PLAYER_MAX_HP)),
        Prop("pistol_ammo", "Pistol rounds", "int", min=0, max=99),
        Prop("weapons", "Starting weapons", "weapons", item=PlayerWeaponSpec,
             help="Weapons carried from the start, each with its own rounds. The pistol is always carried; "
                  "list a weapon twice to carry two."),
    ]
    SIZABLE = False
    EDITOR_NAME = "Player Start"
    EDITOR_PLACEMENT = "point"

    def __init__(self, x, y):
        self.x, self.y = x, y
        self.hp = int(C.PLAYER_MAX_HP)
        self.pistol_ammo = C.PISTOL_START_AMMO
        self.weapons = []                 # PlayerWeaponSpec entries


class ExtraPlayerSpawn:
    """Placeholder start for an additional player. It is saved with the
    level and editable here, but World doesn't use it yet."""
    PROPERTIES = [Prop("label", "Label", "str",
                       help="Placeholder for a future additional player; not used in play yet.")]
    SIZABLE = False
    EDITOR_NAME = "Extra Player Start"
    EDITOR_PLACEMENT = "point"

    def __init__(self, x, y, label="Player 2"):
        self.x, self.y = x, y
        self.label = label


# --------------------------------------------------------------- document

def _rect_list(rect):
    return [int(rect.x), int(rect.y), int(rect.w), int(rect.h)]


def _rect(values):
    return pygame.Rect(*[int(v) for v in values])


class EditorDocument:
    META_PROPERTIES = [
        Prop("name", "Level name", "str"),
        Prop("description", "Description", "str", help="Shown on the level-select card."),
        Prop("start_message", "Message at start", "str",
             help="Pops up (pausing the game) when the level begins. Blank = none."),
        Prop("win_mode", "Win when", "choice", choices=["any", "all"],
             help="Any: one satisfied win condition is enough. All: every win condition at once."),
        Prop("friendly_fire", "Friendly fire", "bool",
             help="Shots can hurt the shooter's own faction (NPCs hurting NPCs, enemies hurting enemies). "
                  "A unit can override this."),
        Prop("player_npc_damage", "Player <-> NPC damage", "bool",
             help="The player and NPCs can hurt each other. An NPC can override this."),
        Prop("cond_all_enemies_die", "Win: all enemies die", "bool"),
        Prop("cond_any_npc_dies", "Loss: any NPC dies", "bool"),
        Prop("cond_all_npcs_die", "Loss: all NPCs die", "bool"),
    ]

    CATEGORIES = ("rooms", "walls", "regions", "objects", "units", "extra_spawns")

    def __init__(self):
        self.name = "Untitled Level"
        self.description = ""
        self.start_message = ""
        self.win_mode = "any"
        self.friendly_fire = False
        self.player_npc_damage = False
        self.cond_all_enemies_die = False
        self.cond_any_npc_dies = False
        self.cond_all_npcs_die = False
        self.spawn = PlayerSpawn(160, 400)
        self.rooms: list = []
        self.walls: list = []
        self.regions: list = []
        self.objects: list = []
        self.units: list = []
        self.extra_spawns: list = []

    @classmethod
    def new_default(cls):
        """A fresh level that's playable as-is: one walled room, a start
        point on the left, and an exit region on the right to walk into."""
        doc = cls()
        w, h, t = C.SCREEN_WIDTH, C.SCREEN_HEIGHT, 20
        doc.rooms.append(Room(pygame.Rect(t, t, w - 2 * t, h - 2 * t), "Main room"))
        for rect in (pygame.Rect(0, 0, w, t), pygame.Rect(0, h - t, w, t),
                     pygame.Rect(0, 0, t, h), pygame.Rect(w - t, 0, t, h)):
            doc.walls.append(Wall(rect))
        doc.spawn = PlayerSpawn(120, h // 2)
        doc.regions.append(PlayerEntersRegion(pygame.Rect(w - 180, h // 2 - 100, 120, 200), "Exit"))
        return doc

    # --- entity access ---------------------------------------------------
    def all_entities(self):
        """Every placed entity, bottom-of-stack first."""
        out = []
        for cat in self.CATEGORIES:
            out.extend(getattr(self, cat))
        out.append(self.spawn)
        return out

    def list_for(self, entity):
        if isinstance(entity, Room):
            return self.rooms
        if isinstance(entity, Wall):
            return self.walls
        if isinstance(entity, RegionObjective):
            return self.regions
        if isinstance(entity, UnitSpec):
            return self.units
        if isinstance(entity, ExtraPlayerSpawn):
            return self.extra_spawns
        if isinstance(entity, PlayerSpawn):
            return None
        return self.objects

    def describe(self, entity) -> str:
        """'Door 2' -- the type's name plus its 1-based position among
        entities of the same type."""
        name = getattr(type(entity), "EDITOR_NAME", type(entity).__name__)
        if isinstance(entity, UnitSpec):
            name = "NPC" if entity.faction == Faction.NPC else "Enemy"
            same = [u for u in self.units if u.faction == entity.faction]
        elif isinstance(entity, PlayerSpawn):
            return name
        else:
            same = [e for e in (self.list_for(entity) or []) if type(e) is type(entity)]
        try:
            return f"{name} {same.index(entity) + 1}"
        except ValueError:
            return name

    def add(self, entity):
        if isinstance(entity, PlayerSpawn):
            self.spawn = entity
        else:
            self.list_for(entity).append(entity)
        return entity

    def delete(self, entity):
        """Remove an entity and every reference other entities hold to it."""
        if isinstance(entity, PlayerSpawn):
            return False
        lst = self.list_for(entity)
        if entity not in lst:
            return False
        lst.remove(entity)
        if isinstance(entity, Activatable):
            for other in self.objects:
                if not isinstance(other, Activatable):
                    continue
                other.prerequisites = [p for p in other.prerequisites if p is not entity]
                other.corequisites = [c for c in other.corequisites if c.other is not entity]
                other.consequents = [c for c in other.consequents if c.target is not entity]
        if isinstance(entity, UnitSpec):
            for unit in self.units:
                if unit.target_spec is entity:
                    unit.target_spec = None
        return True

    # --- links -----------------------------------------------------------
    def _linkable(self, a, b):
        return (a is not b and isinstance(a, Activatable) and isinstance(b, Activatable)
                and a in self.objects and b in self.objects)

    def add_prerequisite(self, obj, other):
        if not self._linkable(obj, other) or other in obj.prerequisites:
            return False
        obj.prerequisites.append(other)
        return True

    def remove_prerequisite(self, obj, other):
        obj.prerequisites = [p for p in obj.prerequisites if p is not other]

    def add_consequent(self, obj, other, mode=ConsequentMode.ONE_SHOT):
        if not self._linkable(obj, other) or any(c.target is other for c in obj.consequents):
            return False
        obj.add_consequent(other, mode)
        return True

    def remove_consequent(self, obj, other):
        obj.consequents = [c for c in obj.consequents if c.target is not other]

    def add_corequisite(self, obj, other, window_seconds=0.0):
        """Corequisites are edited as symmetric pairs: linking A to B also
        links B to A, with the same window (0 = just both active at once)."""
        if not self._linkable(obj, other) or any(c.other is other for c in obj.corequisites):
            return False
        for a, b in ((obj, other), (other, obj)):
            if not any(c.other is a for c in b.corequisites):
                self._append_coreq(b, a, window_seconds)
        return True

    @staticmethod
    def _append_coreq(owner, partner, window_seconds):
        if window_seconds and window_seconds > 0:
            owner.add_corequisite(partner, CorequisiteMode.SYNC_WINDOW, window_seconds)
        else:
            owner.add_corequisite(partner, CorequisiteMode.CONTINUOUS)

    def remove_corequisite(self, obj, other):
        obj.corequisites = [c for c in obj.corequisites if c.other is not other]
        other.corequisites = [c for c in other.corequisites if c.other is not obj]

    @staticmethod
    def corequisite_window(coreq) -> float:
        return coreq.window_seconds if coreq.mode == CorequisiteMode.SYNC_WINDOW else 0.0

    def set_corequisite_window(self, obj, other, window_seconds):
        for owner, partner in ((obj, other), (other, obj)):
            owner.corequisites = [c for c in owner.corequisites if c.other is not partner]
            self._append_coreq(owner, partner, window_seconds)

    def set_consequent_mode(self, obj, other, mode):
        for cons in obj.consequents:
            if cons.target is other:
                cons.mode = mode

    # --- validation ------------------------------------------------------
    def validate(self):
        """Human-readable problems and warnings; empty means ready to play."""
        found = []
        wins = [r for r in self.regions if r.kind == "win"]
        if not (self.cond_all_enemies_die or wins):
            found.append("No win condition: the level can never be won.")
        if self.cond_all_enemies_die and not any(u.faction == Faction.ENEMY for u in self.units):
            found.append("'All enemies die' is a win condition but there are no enemies "
                         "(the level is won instantly).")
        npcs = [u for u in self.units if u.faction == Faction.NPC]
        if (self.cond_any_npc_dies or self.cond_all_npcs_die) and not npcs:
            found.append("An NPC-death loss condition is set but there are no NPCs.")
        if any(r.kind == "win" and type(r).__name__ == "NPCEntersRegion" for r in self.regions) and not npcs:
            found.append("'NPC reaches region' is a win condition but there are no NPCs.")
        for unit in self.units:
            for problem in unit.problems():
                found.append(f"{self.describe(unit)}: {problem}")
            found.extend(self._damage_rule_warnings(unit))
        for obj in self.objects:
            if isinstance(obj, MixingPad) and not obj.recipe:
                found.append(f"{self.describe(obj)}: empty recipe -- it would always be active.")
        spawn_rect = pygame.Rect(self.spawn.x - 14, self.spawn.y - 14, 28, 28)
        if any(spawn_rect.colliderect(w.rect) for w in self.walls):
            found.append("Player Start overlaps a wall.")
        return found

    def _damage_rule_warnings(self, unit):
        """A unit can be set to shoot at something its shots can't hurt
        under the current rules. That's legal (it still draws fire and
        aims) but is probably not what the level maker meant."""
        friendly = unit.friendly_fire if unit.friendly_fire is not None else self.friendly_fire
        player_npc = (unit.player_damage if unit.player_damage is not None else self.player_npc_damage)
        name, mode = self.describe(unit), unit.target_mode
        out = []
        if unit.faction == Faction.NPC and mode == TargetMode.NEAREST_PLAYER and not player_npc:
            out.append(f"{name} attacks the player, but Player <-> NPC damage is off for it, "
                       "so its shots won't hurt (turn it on in Level Info or on the unit).")
        if unit.faction == Faction.NPC and mode in (TargetMode.NEAREST_NPC, TargetMode.SPECIFIC_NPC) \
                and not friendly:
            out.append(f"{name} attacks NPCs, but friendly fire is off for it, so its shots won't hurt.")
        if unit.faction == Faction.ENEMY and mode == TargetMode.NEAREST_ENEMY and not friendly:
            out.append(f"{name} attacks enemies, but friendly fire is off for it, so its shots won't hurt.")
        return out

    # --- serialization ---------------------------------------------------
    def to_dict(self):
        index_of = {id(o): i for i, o in enumerate(self.objects)}
        unit_index = {id(u): i for i, u in enumerate(self.units)}
        return {
            "format_version": FORMAT_VERSION,
            "name": self.name,
            "description": self.description,
            "start_message": self.start_message,
            "win_mode": self.win_mode,
            "rules": {"friendly_fire": bool(self.friendly_fire),
                      "player_npc_damage": bool(self.player_npc_damage)},
            "conditions": {key: bool(getattr(self, key)) for key in TOGGLE_TYPES},
            "player": {"x": self.spawn.x, "y": self.spawn.y, "hp": self.spawn.hp,
                       "pistol_ammo": self.spawn.pistol_ammo,
                       "weapons": [{"weapon_type": w.weapon_type, "ammo": w.ammo} for w in self.spawn.weapons]},
            "rooms": [{"rect": _rect_list(r.rect), "label": r.label} for r in self.rooms],
            "walls": [_rect_list(w.rect) for w in self.walls],
            "regions": [self._entity_to_dict(r, index_of, unit_index) for r in self.regions],
            "objects": [self._entity_to_dict(o, index_of, unit_index) for o in self.objects],
            "units": [self._entity_to_dict(u, index_of, unit_index) for u in self.units],
            "extra_players": [{"x": s.x, "y": s.y, "label": s.label} for s in self.extra_spawns],
        }

    def _entity_to_dict(self, entity, index_of, unit_index):
        d = {"type": type(entity).__name__}
        rect = getattr(entity, "rect", None)
        if rect is not None:
            d["rect"] = _rect_list(rect)
        if isinstance(entity, UnitSpec):
            d["x"], d["y"] = entity.x, entity.y
        d["props"] = {p.name: _encode(p, getattr(entity, p.name), unit_index)
                      for p in properties_of(entity)}
        if isinstance(entity, Activatable):
            d["links"] = {
                "prerequisites": [index_of[id(p)] for p in entity.prerequisites],
                "corequisites": [{"to": index_of[id(c.other)],
                                  "window": self.corequisite_window(c)}
                                 for c in entity.corequisites],
                "consequents": [{"to": index_of[id(c.target)], "mode": c.mode.value}
                                for c in entity.consequents],
            }
        return d

    @classmethod
    def from_dict(cls, data):
        doc = cls()
        doc.name = data.get("name", doc.name)
        doc.description = data.get("description", "")
        doc.start_message = data.get("start_message", "")
        doc.win_mode = data.get("win_mode", "any")
        rules = data.get("rules", {})
        doc.friendly_fire = bool(rules.get("friendly_fire", False))
        doc.player_npc_damage = bool(rules.get("player_npc_damage", False))
        for key in TOGGLE_TYPES:
            setattr(doc, key, bool(data.get("conditions", {}).get(key, False)))
        player = data.get("player", {})
        doc.spawn = PlayerSpawn(player.get("x", 160), player.get("y", 400))
        doc.spawn.hp = player.get("hp", doc.spawn.hp)
        doc.spawn.pistol_ammo = player.get("pistol_ammo", doc.spawn.pistol_ammo)
        doc.spawn.weapons = [PlayerWeaponSpec(w["weapon_type"], w.get("ammo")) for w in player.get("weapons", [])]
        for name in player.get("extra_weapons", []):      # older files: just names, each with its usual ammo
            doc.spawn.weapons.append(PlayerWeaponSpec(name, get_weapon(name).default_ammo))
        doc.extra_spawns = [ExtraPlayerSpawn(s["x"], s["y"], s.get("label", "Player 2"))
                            for s in data.get("extra_players", [])]
        doc.rooms = [Room(_rect(r["rect"]), r.get("label", "")) for r in data.get("rooms", [])]
        doc.walls = [Wall(_rect(r)) for r in data.get("walls", [])]

        # Units first (objects/regions don't reference them, but unit refs do).
        unit_dicts = data.get("units", [])
        for ud in unit_dicts:
            unit = UnitSpec(ud.get("x", 0), ud.get("y", 0))
            doc.units.append(unit)
        for unit, ud in zip(doc.units, unit_dicts):
            _apply_props(unit, ud.get("props", {}), doc.units)
            notify_changed(unit)

        object_dicts = data.get("objects", [])
        for od in object_dicts:
            doc.objects.append(_build_entity(OBJECT_TYPES, od, doc.units))
        for obj, od in zip(doc.objects, object_dicts):
            links = od.get("links")
            if not links or not isinstance(obj, Activatable):
                continue
            obj.prerequisites = [doc.objects[i] for i in links.get("prerequisites", [])]
            for entry in links.get("corequisites", []):
                window = entry.get("window", 0)
                doc._append_coreq(obj, doc.objects[entry["to"]], window)
            for entry in links.get("consequents", []):
                obj.add_consequent(doc.objects[entry["to"]], ConsequentMode(entry.get("mode", "one_shot")))

        for rd in data.get("regions", []):
            doc.regions.append(_build_entity(REGION_BY_NAME, rd, doc.units))
        return doc

    def save(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=1)

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as fh:
            return cls.from_dict(json.load(fh))

    # --- conversion to/from the engine's LevelSpec -------------------------
    def to_spec(self) -> LevelSpec:
        """A LevelSpec built from an independent copy, so playing it
        never disturbs what's being edited."""
        return EditorDocument.from_dict(self.to_dict())._build_spec()

    def _build_spec(self) -> LevelSpec:
        objectives = [cls() for key, cls in TOGGLE_TYPES.items() if getattr(self, key)]
        objectives.extend(self.regions)
        return LevelSpec(
            static_walls=[w.rect for w in self.walls],
            level_objects=list(self.objects),
            units=list(self.units),
            player_spawn=(self.spawn.x, self.spawn.y),
            objectives=objectives,
            rooms=[(r.rect, r.label) for r in self.rooms],
            name=self.name,
            description=self.description,
            start_message=self.start_message,
            win_mode=self.win_mode,
            friendly_fire=bool(self.friendly_fire),
            player_npc_damage=bool(self.player_npc_damage),
            player_hp=self.spawn.hp,
            player_pistol_ammo=self.spawn.pistol_ammo,
            player_weapons=[(w.weapon_type, w.ammo) for w in self.spawn.weapons],
            extra_player_spawns=[(s.x, s.y) for s in self.extra_spawns],
        )

    @classmethod
    def from_spec(cls, spec: LevelSpec):
        """Open a LevelSpec (e.g. a code-built level) for editing. Wraps
        the spec's own objects -- pass a freshly built spec."""
        doc = cls()
        doc.name = spec.name
        doc.description = spec.description
        doc.start_message = spec.start_message
        doc.win_mode = spec.win_mode
        doc.friendly_fire = spec.friendly_fire
        doc.player_npc_damage = spec.player_npc_damage
        doc.spawn = PlayerSpawn(spec.player_spawn[0], spec.player_spawn[1])
        doc.spawn.hp = int(spec.player_hp)
        doc.spawn.pistol_ammo = spec.player_pistol_ammo
        doc.spawn.weapons = [PlayerWeaponSpec(name, get_weapon(name).default_ammo)
                             for name in spec.player_extra_weapons]
        doc.spawn.weapons += [PlayerWeaponSpec(name, rounds) for name, rounds in spec.player_weapons]
        doc.extra_spawns = [ExtraPlayerSpawn(x, y, f"Player {i + 2}")
                            for i, (x, y) in enumerate(spec.extra_player_spawns)]
        doc.rooms = [Room(rect, label) for rect, label in spec.rooms]
        doc.walls = [Wall(rect) for rect in spec.static_walls]
        doc.units = list(spec.units)
        doc.objects = list(spec.level_objects)
        for objective in spec.objectives:
            if isinstance(objective, RegionObjective):
                doc.regions.append(objective)
            else:
                for key, toggle_cls in TOGGLE_TYPES.items():
                    if type(objective) is toggle_cls:
                        setattr(doc, key, True)
        for obj in doc.objects:
            unknown = type(obj).__name__ not in OBJECT_TYPES
            if unknown:
                raise TypeError(f"{type(obj).__name__} can't be edited or saved by the level maker")
        doc._give_unplaced_objects_a_position()
        return doc

    def _give_unplaced_objects_a_position(self):
        """Code-built levels may leave invisible logic objects (a freeze
        trigger, a message) without a map position; park them along the
        top edge so the author can see and move them."""
        x = 40
        for obj in self.objects:
            if getattr(obj, "rect", None) is None:
                size = type(obj).EDITOR_DEFAULT_SIZE
                obj.rect = pygame.Rect(x, 24, *size)
                x += size[0] + 10


# --------------------------------------------------------------- property encoding

def _encode(prop: Prop, value, unit_index):
    kind = prop.kind
    if value is None:
        return None
    if kind == "enum":
        return value.name
    if kind == "recipe":
        return {str(k): int(v) for k, v in sorted(value.items())}
    if kind == "points":
        return [[p[0], p[1]] for p in value]
    if kind == "weapons":
        return [{p.name: getattr(w, p.name) for p in (prop.item or WeaponSpec).PROPERTIES} for w in value]
    if kind == "unit_ref":
        return unit_index.get(id(value))
    if kind == "flags":
        return sorted(value)
    return value


def _decode(prop: Prop, raw, units):
    kind = prop.kind
    if raw is None:
        return None
    if kind == "enum":
        return prop.enum[raw]
    if kind == "recipe":
        return {int(k): int(v) for k, v in raw.items()}
    if kind == "points":
        return [(p[0], p[1]) for p in raw]
    if kind == "weapons":
        return [(prop.item or WeaponSpec)(**{k: v for k, v in w.items()}) for w in raw]
    if kind == "unit_ref":
        return units[raw] if 0 <= raw < len(units) else None
    if kind == "flags":
        return list(raw)
    return raw


def _apply_props(entity, props, units):
    for prop in properties_of(entity):
        if prop.name in props:
            setattr(entity, prop.name, _decode(prop, props[prop.name], units))


def _build_entity(registry, data, units):
    cls = registry.get(data["type"])
    if cls is None:
        raise ValueError(f"Unknown object type in level file: {data['type']!r}")
    rect = _rect(data["rect"]) if "rect" in data else pygame.Rect(0, 0, *cls.EDITOR_DEFAULT_SIZE)
    entity = cls.editor_create(rect)
    if "rect" in data:
        entity.rect = rect
    _apply_props(entity, data.get("props", {}), units)
    notify_changed(entity)
    return entity


# --------------------------------------------------------------- user level files

USER_LEVEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "user_levels")


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "level"


def user_level_path(stem: str, directory: str | None = None) -> str:
    return os.path.join(directory or USER_LEVEL_DIR, f"{slugify(stem)}.json")


def list_user_levels(directory: str | None = None):
    """[(stem, path, display_name)] for every saved level, by name."""
    directory = directory or USER_LEVEL_DIR
    found = []
    if os.path.isdir(directory):
        for filename in sorted(os.listdir(directory)):
            if filename.endswith(".json"):
                path = os.path.join(directory, filename)
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        name = json.load(fh).get("name", filename[:-5])
                except (OSError, ValueError):
                    continue
                found.append((filename[:-5], path, name))
    return found


def load_level_spec(path) -> LevelSpec:
    return EditorDocument.load(path)._build_spec()


# --------------------------------------------------------------- import / export

EXPORT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "exports")


class LevelFileError(Exception):
    """A level file couldn't be read; the message is fit to show the user."""


def read_level_file(path) -> EditorDocument:
    """Load any level JSON from anywhere on disk, with friendly errors."""
    path = os.path.expanduser(str(path).strip().strip('"'))
    if not path:
        raise LevelFileError("Enter the path of a level file.")
    if os.path.isdir(path):
        raise LevelFileError(f"That's a folder, not a level file: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        raise LevelFileError(f"File not found: {path}")
    except OSError as exc:
        raise LevelFileError(f"Couldn't read {path}: {exc.strerror or exc}")
    except ValueError:
        raise LevelFileError("That file isn't valid JSON, so it can't be a level.")
    if not isinstance(data, dict) or "format_version" not in data:
        raise LevelFileError("That file doesn't look like a level made by this level maker.")
    if data["format_version"] > FORMAT_VERSION:
        raise LevelFileError("That level was made by a newer version of the level maker.")
    try:
        return EditorDocument.from_dict(data)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        raise LevelFileError(f"The level file is damaged or incomplete ({type(exc).__name__}: {exc}).")


def default_export_path(doc: EditorDocument, directory: str | None = None) -> str:
    return os.path.join(directory or EXPORT_DIR, f"{slugify(doc.name)}.json")


def export_level(doc: EditorDocument, path) -> str:
    """Write the level to any path (a folder gets <level name>.json
    inside it; a missing .json extension is added). Returns the full path."""
    path = os.path.expanduser(str(path).strip().strip('"'))
    if not path:
        raise LevelFileError("Enter where to save the exported level.")
    if os.path.isdir(path) or path.endswith(("/", os.sep)):
        path = os.path.join(path, f"{slugify(doc.name)}.json")
    elif not path.lower().endswith(".json"):
        path += ".json"
    try:
        doc.save(path)
    except OSError as exc:
        raise LevelFileError(f"Couldn't write {path}: {exc.strerror or exc}")
    return os.path.abspath(path)


def list_export_files(directory: str | None = None):
    """[(filename, path)] for .json files in the exports folder."""
    directory = directory or EXPORT_DIR
    if not os.path.isdir(directory):
        return []
    return [(f, os.path.join(directory, f)) for f in sorted(os.listdir(directory)) if f.endswith(".json")]
