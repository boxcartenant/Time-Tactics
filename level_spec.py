"""LevelSpec: the data contract between a level file and World.

A level file's only job is to build one of these. Everything in it is
either raw geometry (walls, room rects for rendering) or an instance of
a canonical LevelObject/Objective type -- never custom logic.

Levels can come from Python (levels/armory_breach.py builds one in code)
or from a saved JSON file written by the level maker (see level_doc.py);
World can't tell the difference.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
import pygame

import constants as C
from level_objects import LevelObject
from objectives import Objective
from units import UnitSpec


@dataclass
class LevelSpec:
    static_walls: List[pygame.Rect]
    level_objects: List[LevelObject]
    units: List[UnitSpec]
    player_spawn: Tuple[float, float]
    objectives: List[Objective]
    rooms: List[Tuple[pygame.Rect, str]] = field(default_factory=list)
    name: str = "Untitled Level"

    description: str = ""          # shown on the level-select card
    start_message: str = ""        # popup shown (pausing the game) as the level begins
    win_mode: str = "any"          # "any": one satisfied win objective wins; "all": every one must hold
    # Damage rules (a unit may override either; see UnitSpec).
    friendly_fire: bool = False        # shots may hurt the shooter's own faction
    player_npc_damage: bool = False    # the player and NPCs can hurt each other

    # How the player begins: health, pistol rounds, and any extra weapons
    # (the pistol is always carried).
    player_hp: float = C.PLAYER_MAX_HP
    player_pistol_ammo: int = C.PISTOL_START_AMMO
    player_extra_weapons: List[str] = field(default_factory=list)
    # Weapons handed out at the start with an explicit round count each
    # (None = unlimited): [("rifle", 40), ("sniper", None)]. Listing a name twice
    # means carrying two. player_extra_weapons above is the older shorthand: names
    # only, each coming with that weapon's usual ammo.
    player_weapons: List[Tuple[str, Optional[int]]] = field(default_factory=list)

    # Placeholder starting points for additional players. Stored (and
    # editable in the level maker) but not used by World yet.
    extra_player_spawns: List[Tuple[float, float]] = field(default_factory=list)
