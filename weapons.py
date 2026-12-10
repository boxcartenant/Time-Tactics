"""Weapon definitions and firing patterns.

A gun is *data*: a WeaponDef holding its stats plus a **pattern** -- a
pure function that says what comes out of the barrel when the trigger is
pulled. The engine (World.fire_weapon) turns that description into real
bullets, for the player and for enemies/NPCs alike, so adding a gun never
touches the firing code: add one entry to WEAPONS below.

Vocabulary
----------
Tuning      damage, cooldown and bullet speed for one kind of shooter. Every
            weapon has two: `player` and `unit` (enemies/NPCs are tuned
            weaker and slower so their fire is dodgeable).
Projectile  one bullet a pattern asks for: how far off the aim line it
            leaves (`angle`), and multipliers/offsets relative to the weapon's
            own stats (`speed`, `damage`, `range`), plus `delay` (seconds
            before it actually fires), `offset` (muzzle shifted sideways),
            `bounces` (wall ricochets) and an optional `color`.
ShotContext what the pattern is told about this trigger pull: how many times
            this shooter has fired this gun before (`shot_index`), the world
            `tick`, and the aim direction.
pattern     ShotContext -> sequence of Projectile.

THE ONE RULE: patterns must be deterministic. The same ShotContext must give
the same Projectiles, every time -- no `random`, no wall-clock time. Ghosts
and timeline reconstruction replay the world from the start, and a gun that
rolled dice would fire different bullets on every replay. A pattern that
wants variety derives it from `shot_index` or `tick` (see `sweep`, below).

Angles: positive = clockwise on screen (y points down). `angle=0` is
straight along the aim.
"""
from __future__ import annotations
import math
from dataclasses import dataclass, replace
from typing import Callable, Optional, Sequence, Tuple

import constants as C

RGB = Tuple[int, int, int]


@dataclass(frozen=True)
class Tuning:
    damage: float          # per bullet
    cooldown: float        # seconds between trigger pulls
    bullet_speed: float    # px / second


@dataclass(frozen=True)
class Projectile:
    angle: float = 0.0               # radians away from the aim direction
    speed: float = 1.0               # x the weapon's bullet speed
    damage: float = 1.0              # x the weapon's damage
    delay: float = 0.0               # seconds until it fires, from where the trigger was pulled
    offset: float = 0.0              # px the muzzle is shifted sideways (perpendicular to aim)
    range: float = 1.0               # x the weapon's range (if it has one)
    bounces: int = 0                 # how many times it ricochets off walls
    color: Optional[RGB] = None      # overrides the weapon's bullet color


@dataclass(frozen=True)
class ShotContext:
    shot_index: int                  # 0 for this shooter's first shot with this gun, 1 for the next, ...
    tick: int                        # world tick of the trigger pull
    aim_x: float
    aim_y: float


Pattern = Callable[[ShotContext], Sequence[Projectile]]


@dataclass(frozen=True)
class WeaponDef:
    name: str                        # registry key; also what saved levels call it
    label: str                       # shown to the player
    icon: str                        # 1-2 letters drawn on its floor pickup
    color: RGB                       # its bullets and its pickup
    player: Tuning
    unit: Tuning
    pattern: Pattern
    range: Optional[float] = None    # px a bullet flies before fading; None = unlimited
    bullet_radius: float = C.BULLET_RADIUS
    trail: float = 0.0               # seconds of tracer drawn behind each bullet (cosmetic only)
    default_ammo: Optional[int] = None   # ammo a pickup of it carries unless the level says otherwise
    pickup: bool = True              # may be placed on the floor / handed out
    description: str = ""


# ---------------------------------------------------------------- pattern builders
# Small, composable pieces. A new gun is usually one of these (or a couple
# of them nested), not a new function -- see HOWTO_NEW_WEAPONS.md.

def single() -> Pattern:
    """One bullet straight ahead."""
    shot = (Projectile(),)
    return lambda ctx: shot


def fan(count: int, arc_degrees: float) -> Pattern:
    """`count` bullets spread evenly across `arc_degrees`, all at once."""
    if count == 1:
        return single()
    step = arc_degrees / (count - 1)
    shots = tuple(Projectile(angle=math.radians(-arc_degrees / 2 + i * step)) for i in range(count))
    return lambda ctx: shots


def cluster(pellets: Sequence[Tuple[float, float]]) -> Pattern:
    """A fixed cluster: each entry is (angle_degrees, speed_multiplier).
    Pellets that leave at different angles AND speeds make a cluster that
    visibly grows -- wider and longer -- the farther it travels."""
    shots = tuple(Projectile(angle=math.radians(a), speed=s) for a, s in pellets)
    return lambda ctx: shots


def sweep(amplitude_degrees: float, period_shots: int) -> Pattern:
    """One bullet per pull, but the barrel swings back and forth: the aim
    offset follows a sine wave over `period_shots` consecutive shots. Held
    down, the stream fans out in a wavy arc. (Phase comes from shot_index,
    so it's deterministic -- no randomness.)"""
    amp = math.radians(amplitude_degrees)
    return lambda ctx: (Projectile(angle=amp * math.sin(2 * math.pi * ctx.shot_index / period_shots)),)


def burst(count: int, gap_seconds: float, inner: Optional[Pattern] = None) -> Pattern:
    """Repeat `inner` (default: a single bullet) `count` times, `gap_seconds`
    apart -- one trigger pull, several rounds."""
    inner = inner or single()
    return lambda ctx: tuple(replace(p, delay=p.delay + i * gap_seconds)
                             for i in range(count) for p in inner(ctx))


def echo(delay: float, damage: float = 1.0, bounces: int = 0, color: Optional[RGB] = None,
         inner: Optional[Pattern] = None) -> Pattern:
    """Fire `inner` now, then fire an identical copy `delay` seconds later
    from the spot where the trigger was pulled -- even if the shooter has
    moved on. The copy can hit harder/softer (`damage`), ricochet
    (`bounces`), and be tinted (`color`)."""
    inner = inner or single()

    def pattern(ctx):
        now = tuple(inner(ctx))
        later = tuple(replace(p, delay=p.delay + delay, damage=p.damage * damage,
                              bounces=p.bounces + bounces, color=color or p.color) for p in now)
        return now + later
    return pattern


# ---------------------------------------------------------------- the weapons

WEAPONS = {w.name: w for w in (
    WeaponDef(
        name="pistol", label="Pistol", icon="P", color=C.YELLOW,
        player=Tuning(C.PLAYER_BULLET_DAMAGE, C.PLAYER_FIRE_COOLDOWN, C.BULLET_SPEED),
        unit=Tuning(C.DEFAULT_UNIT_DAMAGE, C.DEFAULT_UNIT_FIRE_COOLDOWN, C.UNIT_BULLET_SPEED),
        pattern=single(), pickup=False, default_ammo=C.PISTOL_START_AMMO,
        description="Always carried. Hard-hitting but short on rounds.",
    ),
    WeaponDef(
        name="rifle", label="Rifle", icon="R", color=(140, 220, 90),
        player=Tuning(C.RIFLE_BULLET_DAMAGE, C.RIFLE_FIRE_COOLDOWN, C.BULLET_SPEED),
        unit=Tuning(6, 0.4, C.UNIT_BULLET_SPEED),
        pattern=single(), default_ammo=30,
        description="Rapid single shots.",
    ),
    WeaponDef(
        name="sniper", label="Sniper", icon="SN", color=(150, 230, 255),
        player=Tuning(100, 1.7, 1900),
        unit=Tuning(45, 2.6, 950),
        pattern=single(), bullet_radius=3, trail=0.045, default_ammo=6,
        description="Very slow, very fast bullet, very high damage. One shot drops most enemies.",
    ),
    WeaponDef(
        name="shotgun", label="Shotgun", icon="SG", color=(255, 150, 70),
        player=Tuning(11, 0.95, 700),
        unit=Tuning(5, 1.8, 400),
        # Seven pellets across ~24 degrees; the middle ones fly faster, so the
        # cluster fans out sideways AND stretches lengthways as it travels.
        pattern=cluster([(-12, 0.84), (-8, 0.95), (-4, 1.05), (0, 1.12), (4, 1.05), (8, 0.95), (12, 0.84)]),
        range=430, bullet_radius=3, default_ammo=10,
        description="Slow to fire. A cluster of pellets that spreads wider the farther it flies.",
    ),
    WeaponDef(
        name="spray", label="Spray Gun", icon="SP", color=(200, 130, 255),
        player=Tuning(5, 0.055, 760),
        unit=Tuning(3, 0.12, 430),
        pattern=sweep(amplitude_degrees=15, period_shots=30),
        range=560, bullet_radius=3, default_ammo=90,
        description="Very fast fire; the barrel sweeps side to side, painting a wavy arc.",
    ),
    WeaponDef(
        name="echo", label="Echo Gun", icon="EC", color=(110, 255, 200),
        player=Tuning(26, 0.55, 780),
        unit=Tuning(7, 1.2, 420),
        # Every shot is answered 0.9s later by an echo, fired from where you were
        # standing when you pulled the trigger -- and the echo bounces twice.
        pattern=echo(delay=0.9, damage=0.7, bounces=2, color=(215, 255, 240)),
        range=700, bullet_radius=4, default_ammo=14,
        description="Each shot is repeated 0.9s later from your old position, and the echo ricochets.",
    ),
)}

WEAPON_ORDER = list(WEAPONS)                                   # also the TAB-cycling order
PICKUP_WEAPONS = [name for name, w in WEAPONS.items() if w.pickup]


def weapon_names():
    return list(WEAPONS)


def get_weapon(name: str) -> WeaponDef:
    """The definition for `name`; anything unknown (say, a weapon from a
    level saved by a newer build) falls back to the pistol instead of crashing."""
    return WEAPONS.get(name) or WEAPONS["pistol"]


def check_pattern(wdef: WeaponDef, samples: int = 40) -> None:
    """Raise AssertionError if a weapon's pattern breaks the rules: it must
    return at least one finite Projectile, identically for identical input.
    The weapons test runs this over every registered weapon."""
    for index in range(samples):
        ctx = ShotContext(shot_index=index, tick=index * 7, aim_x=1.0, aim_y=0.0)
        first, second = tuple(wdef.pattern(ctx)), tuple(wdef.pattern(ctx))
        assert first, f"{wdef.name}: pattern returned no projectiles"
        assert first == second, f"{wdef.name}: pattern isn't deterministic (same input, different output)"
        for p in first:
            assert all(math.isfinite(v) for v in (p.angle, p.speed, p.damage, p.delay, p.offset, p.range)), \
                f"{wdef.name}: non-finite projectile value"
            assert p.delay >= 0 and p.bounces >= 0, f"{wdef.name}: negative delay/bounces"
