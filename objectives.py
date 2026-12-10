"""Canonical win/lose objective types. World asks each declared objective
'what's your status' every tick and never needs to know the specifics of
what it's checking (which room, which enemies, etc.).

Each objective declares `kind`: "win" (can only report WON/ONGOING) or
"loss" (can only report LOST/ONGOING). Player death is always a loss and
lives in World, not here. A level's win_mode ("any" / "all", see
LevelSpec) decides whether one satisfied win objective is enough or every
declared one must be satisfied at once.

Region objectives (the three below that take a rect) are drawn and
edited on the map; the rest are plain toggles in the level metadata.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from enum import Enum

from schema import Prop


class ObjectiveStatus(Enum):
    ONGOING = "ongoing"
    WON = "won"
    LOST = "lost"


class Objective(ABC):
    kind = "win"   # "win" | "loss"

    @abstractmethod
    def check(self, world) -> ObjectiveStatus:
        ...


# --------------------------------------------------------------- toggles

class EliminateAllEnemies(Objective):
    """Win: every enemy is dead."""
    kind = "win"

    def check(self, world) -> ObjectiveStatus:
        if all(not e.alive for e in world.enemies):
            return ObjectiveStatus.WON
        return ObjectiveStatus.ONGOING


class AnyNPCDies(Objective):
    """Loss: any NPC dies."""
    kind = "loss"

    def check(self, world) -> ObjectiveStatus:
        if any(not n.alive for n in world.npcs):
            return ObjectiveStatus.LOST
        return ObjectiveStatus.ONGOING


class AllNPCsDie(Objective):
    """Loss: every NPC is dead (needs at least one NPC to exist)."""
    kind = "loss"

    def check(self, world) -> ObjectiveStatus:
        if world.npcs and all(not n.alive for n in world.npcs):
            return ObjectiveStatus.LOST
        return ObjectiveStatus.ONGOING


# --------------------------------------------------------------- regions

class RegionObjective(Objective):
    """An objective keyed to a rectangle on the map."""
    PROPERTIES = [Prop("label", "Label", "str")]
    SIZABLE = True
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (120, 120)

    def __init__(self, rect, label=""):
        self.rect = rect
        self.label = label

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)


class PlayerEntersRegion(RegionObjective):
    """Win: the live player steps into the region."""
    kind = "win"
    EDITOR_NAME = "Win: player reaches region"

    def check(self, world) -> ObjectiveStatus:
        pawn = world.live_pawn
        if pawn is not None and self.rect.collidepoint(pawn.x, pawn.y):
            return ObjectiveStatus.WON
        return ObjectiveStatus.ONGOING


class NPCEntersRegion(RegionObjective):
    """Win: any living NPC steps into the region."""
    kind = "win"
    EDITOR_NAME = "Win: NPC reaches region"

    def check(self, world) -> ObjectiveStatus:
        for npc in world.npcs:
            if npc.alive and self.rect.collidepoint(npc.x, npc.y):
                return ObjectiveStatus.WON
        return ObjectiveStatus.ONGOING


class EnemyEntersRegion(RegionObjective):
    """Loss: the moment any living enemy steps into the region."""
    kind = "loss"
    EDITOR_NAME = "Loss: enemy reaches region"

    def check(self, world) -> ObjectiveStatus:
        for enemy in world.enemies:
            if enemy.alive and self.rect.collidepoint(enemy.x, enemy.y):
                return ObjectiveStatus.LOST
        return ObjectiveStatus.ONGOING


KeepZoneClear = EnemyEntersRegion  # the name existing level files use

REGION_TYPES = [PlayerEntersRegion, NPCEntersRegion, EnemyEntersRegion]
TOGGLE_TYPES = {
    "cond_all_enemies_die": EliminateAllEnemies,
    "cond_any_npc_dies": AnyNPCDies,
    "cond_all_npcs_die": AllNPCsDie,
}
