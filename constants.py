"""Shared constants and tunables for the Armory Breach prototype."""

GAME_TITLE = "Time Tactics"

SCREEN_WIDTH = 1200
SCREEN_HEIGHT = 800

FPS = 60
TICK_RATE = 60
DT = 1.0 / TICK_RATE

# Colors
BLACK = (10, 10, 12)
WHITE = (235, 235, 235)
GREY = (90, 92, 100)
DARK_GREY = (40, 42, 48)
RED = (210, 60, 60)
GREEN = (70, 200, 110)
BLUE = (90, 140, 230)
YELLOW = (230, 200, 70)
ORANGE = (230, 140, 60)
TEAL = (70, 190, 180)      # NPC faction color
LAVENDER = (170, 140, 220)  # NPC bullet color

# Player
PLAYER_RADIUS = 14
PLAYER_SPEED = 220.0  # px/sec
PLAYER_MAX_HP = 100
PLAYER_FIRE_COOLDOWN = 0.18  # seconds between pistol shots

# Bullets
BULLET_RADIUS = 4
DOOR_INTERACT_REACH = 24       # px outside a door within which the player can use it
BULLET_MAX_STEP = 12.0       # px; faster bullets are advanced in several steps per tick
BULLET_SPEED = 620.0
PLAYER_BULLET_DAMAGE = 34    # pistol
RIFLE_BULLET_DAMAGE = 22
RIFLE_FIRE_COOLDOWN = 0.09

# Units (enemies + NPCs) -- DEFAULT_UNIT_* are the fallback stats used
# whenever a UnitSpec (units.py) leaves a field as None, i.e. the level
# maker didn't override it. Shared by both factions equally; only
# ENEMY-faction units additionally get the difficulty multiplier below
# applied to hp/damage at construction time (Combatant.__init__ in
# entities.py) -- NPCs are level-scripted and difficulty-independent.
UNIT_RADIUS = 16
DEFAULT_UNIT_MAX_HP = 60
DEFAULT_UNIT_SPEED = 110.0
DEFAULT_UNIT_FIRE_COOLDOWN = 1.1
DEFAULT_UNIT_DAMAGE = 8
DEFAULT_UNIT_WEAPON = "pistol"
DEFAULT_UNIT_FIXED_DISTANCE = 320.0  # "hold distance" for SEEK_HOLD_DISTANCE / PATH_STOP_ON_PROXIMITY
UNIT_DETECT_RANGE = 480.0            # max range at which any unit will consider firing at all
UNIT_BULLET_SPEED = 420.0

# Weapon stats (player and enemy/NPC tuning, firing patterns, defaults) live in weapons.py.
AMMO_PICKUP_DEFAULT = 5      # pistol rounds granted by an ammo pickup

DIFFICULTY_ORDER = ["Easy", "Normal", "Hard"]
DIFFICULTY_MULTIPLIERS = {"Easy": 0.5, "Normal": 1.0, "Hard": 1.5}  # applied to ENEMY hp & damage only
DEFAULT_DIFFICULTY = "Normal"
CURRENT_DIFFICULTY = DEFAULT_DIFFICULTY


def difficulty_multiplier():
    return DIFFICULTY_MULTIPLIERS[CURRENT_DIFFICULTY]


def set_difficulty(name):
    global CURRENT_DIFFICULTY
    CURRENT_DIFFICULTY = name


# Terminals / vault
TERMINAL_SYNC_WINDOW = 2.5   # seconds; how close together two SYNC_WINDOW corequisites must fire
FREEZE_DURATION = 15.0       # seconds all enemies freeze once the vault unlocks

PISTOL_START_AMMO = 3

# Uniform 3-state activation color scheme, shared by every Activatable
# object type (Door, Terminal, KillGate, MixingPad) so a player learns
# the palette once: grey=disabled (prerequisites unmet), yellow=enabled
# but not yet activated, green=activated. Shape tells the object types
# apart, not color -- see the in-game legend (main.py) for the key.
ACTIVATION_DISABLED_COLOR = (65, 65, 72)
ACTIVATION_ENABLED_COLOR = YELLOW
ACTIVATION_ACTIVATED_COLOR = GREEN

# 8-color, colorblind-safe ingredient palette (Okabe-Ito, with its
# black swapped for a light neutral since our background is near-
# black). Every ingredient also renders its index (0-7) as a number,
# per the design note about colorblind accessibility.
INGREDIENT_COLORS = [
    (230, 159, 0),    # 0 orange
    (86, 180, 233),   # 1 sky blue
    (0, 158, 115),    # 2 bluish green
    (240, 228, 66),   # 3 yellow
    (0, 114, 178),    # 4 blue
    (213, 94, 0),     # 5 vermillion
    (204, 121, 167),  # 6 reddish purple
    (225, 225, 225),  # 7 light grey (stands in for Okabe-Ito's black)
]

# Options screen -- visual/debug settings, independent of difficulty.
GHOST_OPACITY_ORDER = ["Low", "Medium", "Full"]
GHOST_ALPHA_PRESETS = {"Low": 110, "Medium": 185, "Full": 255}
DEFAULT_GHOST_OPACITY = "Full"
CURRENT_GHOST_OPACITY = DEFAULT_GHOST_OPACITY
GHOST_ALPHA = GHOST_ALPHA_PRESETS[DEFAULT_GHOST_OPACITY]  # 0=invisible, 255=solid


def set_ghost_opacity(name):
    global CURRENT_GHOST_OPACITY, GHOST_ALPHA
    CURRENT_GHOST_OPACITY = name
    GHOST_ALPHA = GHOST_ALPHA_PRESETS[name]


SHOW_DEBUG_OVERLAY = False  # FPS/tick counter, toggled from Options


# Editor
EDITOR_GRID_SIZE = 10        # default snap-to-grid spacing, in level pixels
LEVEL_TEXT_COLORS = {        # selectable colors for persistent level text
    "white": WHITE, "grey": GREY, "yellow": YELLOW, "green": GREEN,
    "red": RED, "blue": BLUE, "orange": ORANGE, "teal": TEAL,
}
