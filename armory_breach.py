"""Level: The Armory Breach.

All level-specific tuning (sync window, freeze duration, room layout,
enemy placement) lives here. Nothing about this level exists in engine
code or in constants.py -- adding a new level means adding one file like
this one, not touching World, main.py, or level_objects.py.
"""
import pygame

import constants as C
from level_spec import LevelSpec
from level_objects import Door, Terminal, FreezeTrigger, Pickup
from objectives import EliminateAllEnemies, KeepZoneClear
from units import UnitSpec, Faction
from activation import ConsequentMode, CorequisiteMode


def _wall_with_gap_vertical(x, y0, y1, gap, thickness=20):
    gap0, gap1 = gap
    segments = []
    if gap0 > y0:
        segments.append(pygame.Rect(x, y0, thickness, gap0 - y0))
    if y1 > gap1:
        segments.append(pygame.Rect(x, gap1, thickness, y1 - gap1))
    return segments


def _wall_with_gap_horizontal(y, x0, x1, gap, thickness=20):
    gap0, gap1 = gap
    segments = []
    if gap0 > x0:
        segments.append(pygame.Rect(x0, y, gap0 - x0, thickness))
    if x1 > gap1:
        segments.append(pygame.Rect(gap1, y, x1 - gap1, thickness))
    return segments


def build() -> LevelSpec:
    W, H = C.SCREEN_WIDTH, C.SCREEN_HEIGHT
    walls = []

    walls += [
        pygame.Rect(0, 0, W, 20),
        pygame.Rect(0, H - 20, W, 20),
        pygame.Rect(0, 0, 20, H),
        pygame.Rect(W - 20, 0, 20, H),
    ]

    entrance_room = pygame.Rect(20, 20, 300, 220)
    armory_room = pygame.Rect(880, 20, 300, 240)
    npc_room = pygame.Rect(320, 600, 440, 180)
    outside_room = pygame.Rect(20, 600, 300, 180)
    main_hall = pygame.Rect(20, 20, 1160, 760)

    rooms = [
        (main_hall, "Main Hall"),
        (entrance_room, "Main Entrance"),
        (armory_room, "Armory Vault"),
        (npc_room, "NPC Security Room"),
        (outside_room, "Outside"),
    ]

    walls.append(pygame.Rect(20, 240, 300, 20))
    walls += _wall_with_gap_vertical(x=320, y0=20, y1=240, gap=(100, 180))

    walls.append(pygame.Rect(880, 260, 300, 20))
    walls += _wall_with_gap_vertical(x=880, y0=20, y1=260, gap=(100, 180))
    vault_door = Door(pygame.Rect(880, 100, 20, 80))  # starts closed (not activated); not directly interactable

    walls.append(pygame.Rect(760, 600, 20, 180))
    walls += _wall_with_gap_horizontal(y=600, x0=320, x1=760, gap=(480, 560))
    walls += _wall_with_gap_vertical(x=320, y0=600, y1=780, gap=(660, 740))

    walls.append(pygame.Rect(20, 600, 300, 20))

    terminal_1 = Terminal(pygame.Rect(250, 100, 50, 50), label="Terminal 1")
    terminal_2 = Terminal(pygame.Rect(560, 660, 50, 50), label="Terminal 2")
    freeze_enemies = FreezeTrigger(freeze_seconds=15.0, freeze_targets="enemies")

    # Corequisite: each terminal's requisites only count as met once the
    # OTHER terminal was ALSO switched on within TERMINAL_SYNC_WINDOW
    # seconds -- the classic "hit both within N seconds" puzzle. Use
    # CorequisiteMode.CONTINUOUS instead for a version where the two just
    # need to be on at the same time, any time apart.
    terminal_1.add_corequisite(terminal_2, CorequisiteMode.SYNC_WINDOW,
                                window_seconds=C.TERMINAL_SYNC_WINDOW)
    terminal_2.add_corequisite(terminal_1, CorequisiteMode.SYNC_WINDOW,
                                window_seconds=C.TERMINAL_SYNC_WINDOW)

    # Both consequents are ONE_SHOT: once the pair has been on together
    # even once, the vault stays unlocked and the freeze already
    # happened -- switching a terminal back off afterward undoes
    # neither. Swap to CONTINUOUS on the door for a variant that
    # re-locks whenever the sync breaks.
    terminal_1.add_consequent(vault_door, ConsequentMode.ONE_SHOT)
    terminal_2.add_consequent(vault_door, ConsequentMode.ONE_SHOT)
    terminal_1.add_consequent(freeze_enemies, ConsequentMode.ONE_SHOT)
    terminal_2.add_consequent(freeze_enemies, ConsequentMode.ONE_SHOT)

    rifle = Pickup(pygame.Rect(1015, 125, 30, 30), kind="rifle")

    return LevelSpec(
        name="The Armory Breach",
        static_walls=walls,
        level_objects=[vault_door, terminal_1, terminal_2, freeze_enemies, rifle],
        units=[
            UnitSpec(x, y, faction=Faction.ENEMY)
            for x, y in [(500, 150), (650, 300), (750, 450),
                         (450, 500), (600, 100), (800, 200)]
        ],
        player_spawn=(160, 700),
        objectives=[EliminateAllEnemies(), KeepZoneClear(npc_room, label="NPC Room")],
        rooms=rooms,
    )
