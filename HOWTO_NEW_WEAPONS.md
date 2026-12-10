# How to make a new gun

Everything about a gun lives in **one place: `weapons.py`**. A gun is a
`WeaponDef` entry in the `WEAPONS` table: some stats, plus a small function
(its **pattern**) that says what comes out of the barrel when the trigger is
pulled. Add an entry and the rest of the game picks it up on its own.

If you only want to *tune* an existing gun, change its numbers in `weapons.py`
and you're done. If you want a new gun, read on. If you want a new kind of
*bullet behaviour* (homing, piercing, explosions), see
[Going beyond patterns](#going-beyond-patterns).

---

## 1. Your first gun in five minutes

Open `weapons.py`, find the `WEAPONS = {...}` table near the bottom, and add an
entry. This one is a three-way fan gun:

```python
WeaponDef(
    name="trident", label="Trident", icon="TR", color=(255, 90, 160),
    player=Tuning(damage=14, cooldown=0.35, bullet_speed=700),
    unit=Tuning(damage=5, cooldown=1.4, bullet_speed=400),
    pattern=fan(3, arc_degrees=20),
    range=520, default_ammo=24,
    description="Three bullets in a fan.",
),
```

Save, restart the game. That's all. Automatically, with no other edits:

| Where | What you get |
|---|---|
| Level maker palette | A **Trident** entry under Items, in its own color |
| A placed pickup | Its **Item** dropdown lists Trident; **Ammo** field defaults to 24 |
| Ammo pickups | **Ammo for** can name Trident |
| Enemies / NPCs | Trident appears in their **Add weapon** dropdown |
| Player start | Trident appears in **Starting weapons** |
| In play | TAB cycles to it (registry order), HUD shows `Trident: 24`, the inventory panel lists it, Q drops it with its rounds |
| Legend | Its disc and ammo-crate appear on the legend screen |
| Saved levels | Stored by name (`"trident"`); a level that mentions a gun the game doesn't know falls back to the pistol rather than crashing |
| Ghosts / time travel | Ghosts replay your shots exactly (see [the one rule](#the-one-rule-be-deterministic)) |

Then run the tests (`python3 weapons_test.py`). Every registered gun is
checked automatically: its pattern must obey the rules, and it must fire
identically when a ghost replays it.

---

## 2. The pieces

### `WeaponDef`: the gun

| Field | Meaning |
|---|---|
| `name` | Registry key. This is what saved levels call the gun, so **don't rename it later**. |
| `label` | Name shown to the player |
| `icon` | 1-2 letters drawn on its floor pickup |
| `color` | Its bullets, floor disc, and ammo crate. Keep it distinct from the other guns |
| `player` | `Tuning` used when the player (or a ghost) fires it |
| `unit` | `Tuning` used when an enemy or NPC fires it. Make it weaker or slower so it's dodgeable |
| `pattern` | The firing pattern, see below |
| `range` | Pixels a bullet flies before fading. `None` = unlimited |
| `bullet_radius` | Hit radius in pixels (default 4) |
| `trail` | Seconds of tracer line drawn behind each bullet. Cosmetic only. Good for fast bullets |
| `default_ammo` | Rounds a pickup of it carries unless the level says otherwise |
| `pickup` | `False` hides it from the palette and pickups (the pistol is like this: always carried) |
| `description` | For your own notes |

`Tuning(damage, cooldown, bullet_speed)`: damage **per bullet**, seconds
between trigger pulls, and pixels per second.

### `Projectile`: one bullet a pattern asks for

A pattern returns a list of these. Every field is optional:

| Field | Default | Meaning |
|---|---|---|
| `angle` | `0` | Radians off the aim line. **Positive = clockwise on screen.** Use `math.radians(12)` for 12° |
| `speed` | `1.0` | Multiplier on the gun's bullet speed |
| `damage` | `1.0` | Multiplier on the gun's damage |
| `range` | `1.0` | Multiplier on the gun's range |
| `delay` | `0` | Seconds before it actually fires. It leaves from **where the shooter stood when the trigger was pulled**, even if they've moved on |
| `offset` | `0` | Pixels the muzzle is shifted sideways (perpendicular to aim). Positive = to the right of the aim |
| `bounces` | `0` | How many times it ricochets off walls before dying |
| `color` | gun's | Tint this one bullet |

### `ShotContext`: what the pattern is told

| Field | Meaning |
|---|---|
| `shot_index` | How many times *this shooter* has fired *this gun* before (0 for the first pull) |
| `tick` | The world tick of the pull (60 per second) |
| `aim_x`, `aim_y` | The aim direction (a unit vector). Most patterns never need it, because angles are relative to it |

### The pattern

A pattern is just a function: **`ShotContext` in, list of `Projectile` out.**

```python
def my_pattern(ctx):
    return [Projectile(angle=math.radians(-8)), Projectile(angle=math.radians(8))]
```

Often you don't write one at all, you use a ready-made builder:

| Builder | What it does |
|---|---|
| `single()` | One bullet straight ahead |
| `fan(count, arc_degrees)` | `count` bullets spread evenly across the arc, all at once |
| `cluster([(angle_deg, speed_mult), ...])` | A fixed cluster. Different angles *and* speeds make it grow wider and longer as it flies (the shotgun) |
| `sweep(amplitude_degrees, period_shots)` | One bullet per pull; the barrel swings in a sine wave over `period_shots` shots (the spray gun) |
| `burst(count, gap_seconds, inner=None)` | Repeat `inner` (default: single) `count` times, spaced by `gap_seconds` |
| `echo(delay, damage, bounces, color, inner=None)` | Fire `inner` now, then an identical copy `delay` seconds later from the old position (the echo gun) |

Builders nest: `burst(2, 0.1, inner=fan(2, 6))` is a two-round burst of twin bullets.

### The one rule: be deterministic

> **A pattern must give the same output for the same `ShotContext`, every time.**
> No `random`. No `time.time()`. No reading global state that changes.

Why: this game replays your past self as a ghost by running the world again
from the start. If a gun rolled dice, the ghost's bullets would land somewhere
different from the ones you actually fired, and the timeline would
contradict itself. If you want variety, **derive it from `shot_index` or
`tick`**. That's what `sweep` does: its wobble is a sine of the shot number,
which looks organic but is perfectly repeatable.

`check_pattern(weapon)` enforces this, and `weapons_test.py` runs it on every
gun. It also fires every gun, records the bullets, jumps back in time, and
checks the ghost's bullets land on exactly the same positions tick for tick.

---

## 3. Recipes

Each of these is a complete `pattern=` value (all are tested in
`weapons_test.py::test_the_how_to_recipes_work`).

**Three-way fan**
```python
pattern=fan(3, 20)
```

**Three-round burst** (one pull, three shots 0.08 s apart)
```python
pattern=burst(3, 0.08)
```

**Nova ring** (12 bullets in every direction. Pair with a long cooldown)
```python
pattern=lambda ctx: tuple(Projectile(angle=2 * math.pi * i / 12) for i in range(12))
```

**Zigzag** (each shot veers left then right)
```python
pattern=lambda ctx: (Projectile(angle=math.radians(12 if ctx.shot_index % 2 else -12)),)
```

**Akimbo** (alternating barrels, 8 px either side of centre)
```python
pattern=lambda ctx: (Projectile(offset=8 if ctx.shot_index % 2 else -8),)
```

**Ricochet** (bullets bounce off walls three times. Great for hitting targets round corners)
```python
pattern=lambda ctx: (Projectile(bounces=3),)
```

**Ramp-up** (bullets get faster the more you've fired, capping after 10)
```python
pattern=lambda ctx: (Projectile(speed=1.0 + min(ctx.shot_index, 10) * 0.08),)
```

**Pulse** (aim wobbles with *time* rather than shot count)
```python
pattern=lambda ctx: (Projectile(angle=math.radians(10) * math.sin(ctx.tick / 9.0)),)
```

**Double tap** (a burst of twin bullets)
```python
pattern=burst(2, 0.1, inner=fan(2, 6))
```

**Custom** (anything you can compute from `ctx`). A gun that fires a wider spread
the longer you hold the trigger, resetting every 20 shots:
```python
def widening(ctx):
    n = ctx.shot_index % 20
    spread = math.radians(2 + n)
    return (Projectile(angle=-spread), Projectile(angle=spread))
```
Define it above the `WEAPONS` table and use `pattern=widening`.

---

## 4. The four guns that ship

| Gun | Pull rate | Damage / bullet | Bullets | Notes |
|---|---|---|---|---|
| **Sniper** | 1.7 s | 100 | 1 | Bullet speed 1900 px/s (3x the pistol), thin tracer, unlimited range. One-shots a default enemy even on Hard. 6 rounds |
| **Shotgun** | 0.95 s | 11 | 7 pellets | Pellets leave at -12°...+12° with speeds 0.84x-1.12x, so the cluster fans out *and* stretches. Range 430 px. One pull = one round, however many pellets. 10 rounds |
| **Spray Gun** | 0.055 s | 5 | 1 | Aim swings ±15° over a 30-shot period (about 1.6 s of held trigger). Range 560 px. 90 rounds |
| **Echo Gun** *(my design)* | 0.55 s | 26 | 1 + echo | Every shot is repeated **0.9 s later from where you were standing**, at 70% damage, and the echo **ricochets twice**. Fire, walk away, and your old position keeps shooting. Echoes bounce round corners to hit targets you can't see. 14 rounds |

The Echo Gun is the time-travel gun: it makes you briefly a ghost of
yourself. In the table, `echo(delay=0.9, damage=0.7, bounces=2, ...)` is the
whole pattern.

Rough damage per second if every bullet lands (damage x bullets / cooldown):
pistol 189, rifle 244, sniper 59, shotgun 81, spray 91, echo 80. The slow guns
trade rate of fire for reach, spread, or cleverness.

---

## 5. Ammo, carrying and dropping

- Ammo is a **separate pool per gun**. A rifle's rounds don't feed the shotgun.
- A weapon **pickup** carries its own rounds (the **Ammo** field in the level
  maker). **Blank means unlimited** and must be asked for; new pickups are
  finite (`default_ammo`).
- An **ammo crate** pickup names the gun it feeds (**Ammo for**) and how many rounds.
- You can carry **two of the same gun** (the pool is shared). Dropping one takes
  an equal share of the rounds with it; dropping the last copy takes them all.
  Picking it up again gives the rounds back.
- A gun with no rounds can't fire; the trigger quietly falls back to the first
  carried gun that can (pistol first, then registry order).
- Ammo and carried items travel through time correctly: rounds propagate
  continuously like health, and gun copies and ingredients follow the
  commit-gating rules for inventory.
- Enemies and NPCs have per-gun ammo too (blank = unlimited, the default for them).

---

## 6. How a shot becomes bullets (for the curious)

1. The shooter's `fire()` (`entities.py`, `Player.fire` or `Combatant.fire`) picks
   the gun, spends a round, starts the cooldown, and calls
   `world.fire_weapon(...)`.
2. `World.fire_weapon` (`world.py`) builds a `ShotContext`, calls your pattern,
   and for each `Projectile`: rotates the aim by `angle`, applies the
   multipliers, and either spawns the bullet now or, if `delay > 0`, files it in
   `world.delayed_shots` to be released on its due tick.
3. Each tick, bullets move. A bullet that would travel more than
   `BULLET_MAX_STEP` (12 px) in one tick is advanced in smaller steps with hit
   checks between them, so even a very fast bullet cannot tunnel through a thin
   wall or skip over a pawn.
4. Hits are decided by `World.bullet_can_hurt` (factions, friendly fire,
   player<->NPC damage). A bullet never hits the pawn that fired it.

Enemies only open fire within `UNIT_DETECT_RANGE` (480 px, in `constants.py`),
so an enemy sniper will not snipe from across the map. Raise that constant (or
add a per-weapon range to `WeaponDef` and use it in
`UnitAIController._engageable`) if you want long-range enemies.

---

## 7. Going beyond patterns

Patterns can change *how many bullets, in what directions, at what speeds, and
when*. Anything that changes what a bullet *does in flight* needs a small
engine change. The recipe is always the same: add a field, carry it from the
pattern to the bullet, and use it.

**Worked example: piercing bullets that pass through N enemies.**

1. `weapons.py`: add `pierce: int = 0` to `Projectile`.
2. `world.py`, in `fire_weapon`: add `pierce=proj.pierce` to the `shot` dict;
   add `"pierce"` to `_DelayedShot.__slots__`; pass it in `_spawn_from_shot`.
3. `entities.py`: add `pierce=0` to `Bullet.__init__` and store `self.pierce`.
4. `world.py`, in `_bullet_hit_pawn`: instead of always `bullet.alive = False`
   after a hit, do
   ```python
   if bullet.pierce > 0:
       bullet.pierce -= 1          # keep flying
   else:
       bullet.alive = False
   ```
   (A pierced pawn would be hit again next tick; remember who it has hit,
   e.g. a `bullet.already_hit` set of `object_id`s, and skip them.)
5. Use it: `Projectile(pierce=2)` in a pattern. Add a line to
   `weapons_test.py` to check it.

The same shape works for **homing** (adjust `vx, vy` toward the nearest enemy
in `Bullet.update`, using only deterministic inputs), **acceleration** (change
speed each tick), and **area damage** (on hit, loop over pawns near the
bullet).

Whatever you add, keep it a **pure function of world state**. No randomness,
no real-time clocks, because ghosts will replay it.

---

## 8. Checklist for a new gun

- [ ] Entry added to `WEAPONS` in `weapons.py`, with a unique `name`, `icon` and `color`
- [ ] `player` tuning for you, a weaker/slower `unit` tuning for enemies
- [ ] Pattern uses no `random` or clocks (only `shot_index` / `tick`)
- [ ] `default_ammo` set (finite unless you really want it unlimited)
- [ ] `python3 weapons_test.py` passes (checks determinism, ghost replay, save/load)
- [ ] Placed one in the level maker and played it; check the feel
- [ ] Never rename `name` once levels use it

## 9. Troubleshooting

| Symptom | Likely cause |
|---|---|
| Gun missing from the level maker | The game wasn't restarted, or `pickup=False` |
| `check_pattern` says "isn't deterministic" | The pattern uses `random` or global state; derive variety from `shot_index`/`tick` |
| Ghost's shots differ from yours | Same cause. Or a pattern that reads something other than `ctx` |
| Enemies don't shoot the new gun | Out of `UNIT_DETECT_RANGE`, or `LINE_OF_SIGHT_ONLY` with something in the way |
| Bullets vanish quickly | `range` is set. Raise it, or use `None` |
| Bullets look too thin or thick | `bullet_radius` (this also changes the hit size) |
| A saved level shows the pistol where a gun used to be | The level names a gun that no longer exists in `WEAPONS` |
| Echo/delayed shots fire from the wrong place | By design: delayed bullets leave from the shooter's position *at the trigger pull* |
