"""Canonical vocabulary of reusable level components.

This is engine code, not level content: it's the fixed set of building
blocks any level file can compose. World drives every LevelObject through
this same interface and never needs to know which concrete type it's
talking to -- that's what keeps World level-agnostic, and what keeps
autonomous level generation to "compose known pieces with parameters"
instead of "write new engine code."

Every stateful object also supports reset() (back to its level-authored
initial state) since a timeline jump rebuilds the world from scratch and
replays history back up to the target tick -- and some objects log
ledger markers, since "was this door ever unlocked" is exactly the kind
of progress fact a retake's stability check needs to see.

Door, Terminal, KillGate, and MixingPad are all Activatable (see
activation.py for the prerequisite/corequisite/consequent wiring that
connects them to each other); reset() on each just calls
reset_activation(), since the wiring itself (prerequisites/corequisites/
consequents) is level authoring, not runtime state, and survives resets
untouched.
"""
from __future__ import annotations
from abc import ABC
import itertools
import pygame

import constants as C
from activation import Activatable
from schema import Prop
from weapons import WEAPONS, PICKUP_WEAPONS, get_weapon, weapon_names

_next_key_id = itertools.count(1)


class LevelObject(ABC):
    """Base for anything in a level with behavior beyond static geometry."""

    rect = None  # set to a pygame.Rect if this object occupies space

    # --- editor metadata (see schema.py / editor.py) -----------------
    # The level maker reads these; nothing in the simulation does.
    PROPERTIES = []                  # editable attributes, as schema.Prop entries
    SIZABLE = False                  # may be drag-resized on the map
    EDITOR_NAME = "Object"           # palette / panel name
    EDITOR_PLACEMENT = "point"       # "rect": click-drag to place; "point": single click
    EDITOR_DEFAULT_SIZE = (40, 40)   # rect used for point placement / tiny drags
    EDITOR_ICON = None               # marker for objects invisible in-game (rect drawn by editor)

    @classmethod
    def editor_create(cls, rect):
        """A new default instance occupying `rect`, as the editor places it."""
        raise NotImplementedError(f"{cls.__name__} is not placeable")

    def on_tick(self, world, tick):
        pass

    def on_interact(self, world, actor):
        """actor pressed the interact button while overlapping this object."""
        pass

    def on_overlap(self, world, actor):
        """actor is overlapping this object's rect this tick (no button needed)."""
        pass

    def on_unit_overlap(self, world, unit):
        """An enemy or NPC is standing in this object's rect this tick.
        Most objects ignore units (they're for the player's lineage); hazards
        like the kill-gate don't."""
        pass

    def interact_rect(self):
        """Where a player must stand to use this object with the interact
        button. Usually its own rect; an object the player can't stand
        inside (a closed door) offers a margin around it instead."""
        return self.rect

    def on_shot(self, world):
        """A bullet (any faction) hit this object's rect -- see
        World._resolve_bullet_hits, which also consumes the bullet
        whenever an object defines this."""
        pass

    def is_blocking(self) -> bool:
        """Whether this object currently acts as a solid wall."""
        return False

    def blocks_bullets(self) -> bool:
        """Whether bullets (and line of fire) stop at this object. Almost
        always the same as is_blocking(); an armed kill-gate is the
        exception -- it stops bullets but not feet."""
        return self.is_blocking()

    def render(self, screen, world):
        pass

    def reset(self):
        """Restore level-authored initial state. Called whenever a jump
        rebuilds the world from tick 0."""
        pass


INK = (18, 20, 28)    # the dark used for the marks drawn on top of an object's state color
_STATE_COLORS = {"disabled": C.ACTIVATION_DISABLED_COLOR, "enabled": C.ACTIVATION_ENABLED_COLOR,
                 "activated": C.ACTIVATION_ACTIVATED_COLOR}


def object_state(obj):
    """'disabled' (prerequisites unmet), 'activated', or plain 'enabled'."""
    if obj.is_disabled():
        return "disabled"
    return "activated" if obj.activated else "enabled"


def _ghost_outline(screen, rect, color):
    """A dotted outline: how the legend shows an object that draws nothing when activated."""
    for x in range(rect.left, rect.right, 8):
        end = min(x + 4, rect.right)
        pygame.draw.line(screen, color, (x, rect.top), (end, rect.top), 2)
        pygame.draw.line(screen, color, (x, rect.bottom - 1), (end, rect.bottom - 1), 2)
    for y in range(rect.top, rect.bottom, 8):
        end = min(y + 4, rect.bottom)
        pygame.draw.line(screen, color, (rect.left, y), (rect.left, end), 2)
        pygame.draw.line(screen, color, (rect.right - 1, y), (rect.right - 1, end), 2)


def _glyph_terminal(screen, rect, color, state):
    """A little monitor: a dark screen with a cursor, and a row of keys."""
    pygame.draw.rect(screen, color, rect, border_radius=4)
    if rect.w < 22 or rect.h < 22:
        return
    pad = max(4, min(rect.w, rect.h) // 6)
    display = pygame.Rect(rect.x + pad, rect.y + pad, rect.w - 2 * pad, max(6, (rect.h - 2 * pad) * 6 // 10))
    pygame.draw.rect(screen, INK, display, border_radius=2)
    pygame.draw.line(screen, color, (display.x + 3, display.centery), (display.x + display.w // 2, display.centery), 2)
    key_y = min(display.bottom + max(4, pad // 2) + 1, rect.bottom - 3)
    for i in range(1, 4):
        pygame.draw.circle(screen, INK, (int(rect.x + pad + i * (rect.w - 2 * pad) / 4), key_y), max(1, pad // 4) + 1)


def _glyph_door(screen, rect, color, state):
    """Closed: a plank-hatched barrier. (Open doors draw nothing in play.)"""
    if state == "activated":
        _ghost_outline(screen, rect, color)
        return
    pygame.draw.rect(screen, color, rect)
    previous = screen.get_clip()
    screen.set_clip(rect.clip(previous))
    for offset in range(-rect.h, rect.w, 12):
        pygame.draw.line(screen, INK, (rect.x + offset, rect.bottom), (rect.x + offset + rect.h, rect.y), 2)
    screen.set_clip(previous)
    pygame.draw.rect(screen, INK, rect, width=2)


def _glyph_killgate(screen, rect, color, state):
    """Hazard stripes. An ENABLED gate also shows a barrier line, because it
    stops bullets; a disabled one is stripes only and bullets pass."""
    if state == "activated":
        _ghost_outline(screen, rect, color)
        return
    pygame.draw.rect(screen, color, rect)
    stripe_w = 8
    for sx in range(rect.x, rect.x + rect.w, stripe_w * 2):
        pygame.draw.rect(screen, INK, pygame.Rect(sx, rect.y, min(stripe_w, rect.right - sx), rect.h))
    if state == "enabled":
        if rect.h >= rect.w:
            pygame.draw.line(screen, C.WHITE, (rect.centerx, rect.y), (rect.centerx, rect.bottom), 3)
        else:
            pygame.draw.line(screen, C.WHITE, (rect.x, rect.centery), (rect.right, rect.centery), 3)


def _glyph_mixing_pad(screen, rect, color, state):
    """A pad with a ring in the middle, like a cauldron seen from above."""
    pygame.draw.rect(screen, color, rect, border_radius=8)
    radius = min(rect.w, rect.h) // 2 - max(4, min(rect.w, rect.h) // 8)
    if radius > 5:
        pygame.draw.circle(screen, INK, rect.center, radius, width=2)
        pygame.draw.circle(screen, INK, rect.center, max(2, radius // 4))


def _glyph_target(screen, rect, color, state):
    radius = min(rect.w, rect.h) // 2
    pygame.draw.circle(screen, color, rect.center, radius)
    pygame.draw.circle(screen, C.BLACK, rect.center, radius, width=2)
    pygame.draw.circle(screen, C.BLACK, rect.center, max(2, radius // 3))


def _glyph_platform(screen, rect, color, state):
    """A pressure plate: an inset frame and an up-chevron ("stand here")."""
    pygame.draw.rect(screen, color, rect, border_radius=6)
    if rect.w < 20 or rect.h < 20:
        return
    inset = 8 if min(rect.w, rect.h) < 30 else 10
    pygame.draw.rect(screen, INK, rect.inflate(-inset, -inset), width=2, border_radius=4)
    s = max(3, min(rect.w, rect.h) // 6)
    cx, cy = rect.center
    pygame.draw.lines(screen, INK, False, [(cx - s, cy + s // 2), (cx, cy - s // 2), (cx + s, cy + s // 2)], 3)


GLYPHS = {"terminal": _glyph_terminal, "door": _glyph_door, "killgate": _glyph_killgate,
          "mixing_pad": _glyph_mixing_pad, "target": _glyph_target, "platform": _glyph_platform}


def draw_glyph(kind, screen, rect, state):
    """Draw one kind of activatable object in one state. The game, the level
    maker and the legend all draw through this, so they always agree."""
    GLYPHS[kind](screen, rect, _STATE_COLORS[state], state)


def _activation_color(obj):
    """The shared 3-state palette every Activatable renders with --
    see constants.py's ACTIVATION_* colors and the in-game legend."""
    if obj.is_disabled():
        return C.ACTIVATION_DISABLED_COLOR
    return C.ACTIVATION_ACTIVATED_COLOR if obj.activated else C.ACTIVATION_ENABLED_COLOR


def _draw_ingredient(screen, center, radius, color_index):
    color = C.INGREDIENT_COLORS[color_index]
    pygame.draw.circle(screen, color, center, radius)
    pygame.draw.circle(screen, C.BLACK, center, radius, width=2)
    font = pygame.font.SysFont(None, max(14, radius + 2))
    label = font.render(str(color_index), True, C.BLACK)
    screen.blit(label, (center[0] - label.get_width() // 2, center[1] - label.get_height() // 2))


def _draw_recipe_icons(screen, rect, recipe):
    font = pygame.font.SysFont(None, 16)
    x, y = rect.x + 2, rect.y - 18
    for color_index, count in sorted(recipe.items()):
        pygame.draw.rect(screen, C.INGREDIENT_COLORS[color_index], (x, y, 12, 12))
        label = font.render(f"{color_index}x{count}", True, C.WHITE)
        screen.blit(label, (x + 15, y - 2))
        x += 15 + label.get_width() + 8


class Door(LevelObject, Activatable):
    """A gated passage. activated == open (passable, renders as
    nothing); not activated == closed (blocks movement AND bullets/
    line-of-sight -- see World._active_obstacles). Prerequisites gate
    whether it can open at all, including via a consequent link, not
    just direct interaction.

    interactable defaults to False: most doors in practice are opened
    by something else (a terminal pair's consequent, etc), not by the
    player walking up and pressing the button. Set interactable=True
    for a level that wants a manually-operable door."""

    PROPERTIES = [Prop("interactable", "Player can open directly", "bool",
                       help="Off: only linked logic can open it.")]
    SIZABLE = True
    EDITOR_NAME = "Door"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (20, 80)

    def __init__(self, rect, interactable=False):
        Activatable.__init__(self)
        self.rect = rect
        self.interactable = interactable

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)

    def is_blocking(self):
        return not self.activated

    def interact_rect(self):
        """A closed door is solid -- nobody can stand in it -- so the player
        presses interact from just outside, within a short reach."""
        if not self.interactable:
            return self.rect
        return self.rect.inflate(2 * C.DOOR_INTERACT_REACH, 2 * C.DOOR_INTERACT_REACH)

    def _occupied(self, world):
        pawns = [world.live_pawn] if world.live_pawn else []
        pawns += list(world.active_ghosts.values())
        pawns += [u for u in world.enemies + world.npcs if u.alive]
        # A pawn pressed against the door's face isn't "in" it; its body has to overlap the doorway.
        return any(self.rect.inflate(2 * (p.radius - 2), 2 * (p.radius - 2)).collidepoint(p.x, p.y)
                   for p in pawns)

    def on_interact(self, world, actor):
        if not self.interactable:
            return
        if self.activated and self._occupied(world):
            return            # don't swing a door shut on someone standing in the doorway
        self.toggle(world)

    def reset(self):
        self.reset_activation()

    def render(self, screen, world):
        if not self.activated:
            draw_glyph("door", screen, self.rect, object_state(self))


class Terminal(LevelObject, Activatable):
    """A zone the player can switch on/off with the interact button --
    interacting again deactivates it (unlike a one-shot trigger). Its
    own activated state doesn't depend on any corequisite partner; see
    activation.py's module docstring for how corequisites/consequents
    build a "both terminals together open the door" effect on top of
    this without Terminal needing to know anything about Door."""

    PROPERTIES = [Prop("label", "Label", "str"),
                  Prop("interactable", "Player can toggle", "bool")]
    SIZABLE = True
    EDITOR_NAME = "Terminal"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (50, 50)

    def __init__(self, rect, label="", interactable=True):
        Activatable.__init__(self)
        self.rect = rect
        self.label = label
        self.interactable = interactable

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)

    def on_interact(self, world, actor):
        if self.interactable:
            self.toggle(world)

    def reset(self):
        self.reset_activation()

    def render(self, screen, world):
        draw_glyph("terminal", screen, self.rect, object_state(self))


class FreezeTrigger(LevelObject, Activatable):
    """No physical presence (rect stays None) -- exists purely as a
    consequent target: when activated, freezes a group of pawns for a
    fixed duration. Wire it as ConsequentMode.ONE_SHOT from whatever
    should cause the freeze; freezing is instantaneous, so there's
    nothing meaningful for a CONTINUOUS mode to undo later."""

    PROPERTIES = [Prop("freeze_seconds", "Freeze for (seconds)", "float", min=0.5, max=300),
                  Prop("freeze_targets", "Freezes", "choice",
                       choices=["enemies", "npcs", "player"])]
    EDITOR_NAME = "Freeze Trigger"
    EDITOR_PLACEMENT = "point"
    EDITOR_DEFAULT_SIZE = (34, 34)
    EDITOR_ICON = "freeze"

    def __init__(self, freeze_seconds, freeze_targets="enemies", rect=None):
        """`rect` is where the level maker draws its marker; in play this
        object has no presence at all, so code-built levels may omit it."""
        Activatable.__init__(self)
        self.freeze_seconds = freeze_seconds
        self.freeze_targets = freeze_targets  # "enemies", "npcs", or "player"
        self.rect = rect

    @classmethod
    def editor_create(cls, rect):
        return cls(5.0, "enemies", rect=rect)

    def _targets(self, world):
        if self.freeze_targets == "enemies":
            return world.enemies
        if self.freeze_targets == "npcs":
            return world.npcs
        if self.freeze_targets == "player":
            return [world.live_pawn] if world.live_pawn else []
        return []

    def _on_activated(self, world):
        until = world.tick + int(self.freeze_seconds * C.TICK_RATE)
        for pawn in self._targets(world):
            pawn.set_status("frozen", until)

    def reset(self):
        self.reset_activation()


class KillGate(LevelObject, Activatable):
    """Same geometry and activation wiring as a Door, but it never blocks
    movement: you can walk straight into it, and that's the point. While
    NOT activated, standing in its rect is lethal -- to the player's
    lineage, to enemies, to NPCs, to anyone. Once activated it's exactly
    as safe to cross as an open door.

    Its three states differ in what bullets do:
      disabled  (prerequisites unmet)  deadly to touch, bullets pass through
      enabled   (armed)                deadly to touch, and STOPS bullets
      activated (switched off)         safe, nothing there"""

    PROPERTIES = [Prop("interactable", "Player can toggle directly", "bool")]
    SIZABLE = True
    EDITOR_NAME = "Kill-Gate"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (20, 100)

    def __init__(self, rect, interactable=False, lethal_damage=999999):
        Activatable.__init__(self)
        self.rect = rect
        self.interactable = interactable
        self.lethal_damage = lethal_damage

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)

    def is_blocking(self):
        return False          # feet go straight in; see blocks_bullets for shots

    def blocks_bullets(self):
        return not self.activated and not self.is_disabled()

    def on_interact(self, world, actor):
        if self.interactable:
            self.toggle(world)

    def on_overlap(self, world, actor):
        if not self.activated:
            actor.take_damage(self.lethal_damage, world)

    def on_unit_overlap(self, world, unit):
        if not self.activated:
            unit.take_damage(self.lethal_damage, world)

    def reset(self):
        self.reset_activation()

    def render(self, screen, world):
        if self.activated:
            return  # safe to cross -- renders as nothing, like an open door
        draw_glyph("killgate", screen, self.rect, object_state(self))


class MixingPad(LevelObject, Activatable):
    """Like a Terminal, but its direct "trigger" isn't player interact
    -- it's continuous ingredient presence, checked every tick.
    `recipe` maps color_index -> the exact count of that color that
    must currently be resting on this pad's rect; the match must be
    exact (right colors, right counts, nothing extra) for the pad to
    activate. Removing an ingredient (or adding a wrong one) breaks
    the match and deactivates it immediately.

    Multiple MixingPads can share or overlap the same rect with
    different recipes -- each evaluates independently against
    whatever's on the shared area right now, which is what lets a
    level maker stack several combinations to try on one spot."""

    PROPERTIES = [Prop("recipe", "Recipe", "recipe"),
                  Prop("show_recipe", "Show recipe to player", "bool")]
    SIZABLE = True
    EDITOR_NAME = "Mixing Pad"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (60, 60)

    def __init__(self, rect, recipe, show_recipe=False):
        Activatable.__init__(self)
        self.rect = rect
        self.recipe = dict(recipe)  # color_index -> required count
        self.show_recipe = show_recipe

    @classmethod
    def editor_create(cls, rect):
        return cls(rect, {0: 1})

    def _ingredients_present(self, world):
        counts = {}
        for obj in world.dynamic_objects:
            if (getattr(obj, "kind", None) == "ingredient" and not obj.consumed
                    and obj.rect is not None and self.rect.colliderect(obj.rect)):
                counts[obj.color_index] = counts.get(obj.color_index, 0) + 1
        return counts

    def on_tick(self, world, tick):
        if self.is_disabled():
            self._set_activated(False, world)
            return
        self._set_activated(self._ingredients_present(world) == self.recipe, world)

    def reset(self):
        self.reset_activation()

    def render(self, screen, world):
        draw_glyph("mixing_pad", screen, self.rect, object_state(self))
        if self.show_recipe:
            _draw_recipe_icons(screen, self.rect, self.recipe)


class Target(LevelObject, Activatable):
    """A shootable switch: toggles activated when hit by a bullet (any
    faction -- this is a level mechanic, not a combat target), inert
    otherwise. Regular gating rules apply -- a disabled target ignores
    being shot, same as a disabled Terminal ignores interaction.
    Doesn't block movement or bullets passing nearby (it's a switch,
    not a wall), but does consume any bullet that actually hits it --
    see World._resolve_bullet_hits."""

    EDITOR_NAME = "Target"
    EDITOR_PLACEMENT = "point"
    EDITOR_DEFAULT_SIZE = (36, 36)

    def __init__(self, rect):
        Activatable.__init__(self)
        self.rect = rect

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)

    def on_shot(self, world):
        self.toggle(world)

    def reset(self):
        self.reset_activation()

    def render(self, screen, world):
        draw_glyph("target", screen, self.rect, object_state(self))


class Platform(LevelObject, Activatable):
    """Activates while a player-lineage pawn (live or ghost) is
    standing on it; deactivates the instant nothing is. Regular gating
    rules apply -- a disabled platform can't activate even while stood
    on. Like DroppedItem's dropper-exclusion, there's a one-tick lag
    (on_tick checks "was I stood on as of last tick", then resets for
    this tick's overlap checks) -- imperceptible at 60 ticks/second."""

    SIZABLE = True
    EDITOR_NAME = "Platform"
    EDITOR_PLACEMENT = "rect"
    EDITOR_DEFAULT_SIZE = (70, 70)

    def __init__(self, rect):
        Activatable.__init__(self)
        self.rect = rect
        self._occupied_this_tick = False

    @classmethod
    def editor_create(cls, rect):
        return cls(rect)

    def on_overlap(self, world, actor):
        self._occupied_this_tick = True

    def on_tick(self, world, tick):
        if self.is_disabled():
            self._set_activated(False, world)
        else:
            self._set_activated(self._occupied_this_tick, world)
        self._occupied_this_tick = False

    def reset(self):
        self.reset_activation()
        self._occupied_this_tick = False

    def render(self, screen, world):
        draw_glyph("platform", screen, self.rect, object_state(self))


class TextNotification(LevelObject, Activatable):
    """No physical presence (rect stays None) -- a consequent target
    that, when activated, queues a message for the player: it pauses
    the game (see World.step / main.py) until they dismiss it with a
    click. Only queues while there's an actual live player to show it
    to -- during a reconstruction's ghosts-only fast-forward
    (world.live_pawn is None), activating one just updates its own
    state silently, like any other consequent target, without
    re-showing history to the player every time it gets replayed.
    Deactivating has no visible effect (a shown message isn't
    retroactively un-shown); wire it ONE_SHOT unless you have a
    specific reason not to."""

    PROPERTIES = [Prop("text", "Message", "str")]
    EDITOR_NAME = "Text Notification"
    EDITOR_PLACEMENT = "point"
    EDITOR_DEFAULT_SIZE = (34, 34)
    EDITOR_ICON = "message"

    def __init__(self, text, rect=None):
        """`rect` is where the level maker draws its marker; in play this
        object has no presence, so code-built levels may omit it."""
        Activatable.__init__(self)
        self.text = text
        self.rect = rect

    @classmethod
    def editor_create(cls, rect):
        return cls("Your message here", rect=rect)

    def _on_activated(self, world):
        if world.live_pawn is not None:
            world.queue_notification(self.text)

    def reset(self):
        self.reset_activation()


def _draw_icon_text(screen, center, text, size, color=C.BLACK):
    font = pygame.font.SysFont(None, size)
    surf = font.render(text, True, color)
    screen.blit(surf, (center[0] - surf.get_width() // 2, center[1] - surf.get_height() // 2))


def draw_weapon_item(screen, center, radius, weapon):
    """A weapon on the floor: a disc in the weapon's color, marked with its
    icon letters. Shared by pickups, dropped items and the legend so they
    always match."""
    wdef = get_weapon(weapon)
    pygame.draw.circle(screen, wdef.color, center, radius)
    pygame.draw.circle(screen, C.BLACK, center, radius, width=2)
    _draw_icon_text(screen, center, wdef.icon, max(13, int(radius * 1.25)))


def draw_ammo_item(screen, center, radius, weapon):
    """An ammo crate: the same color as its weapon, but a box instead of a disc."""
    wdef = get_weapon(weapon)
    crate = pygame.Rect(0, 0, radius * 2, int(radius * 1.5))
    crate.center = center
    pygame.draw.rect(screen, wdef.color, crate, border_radius=3)
    pygame.draw.rect(screen, C.BLACK, crate, width=2, border_radius=3)
    pygame.draw.line(screen, C.BLACK, (crate.x + 3, crate.y + 5), (crate.right - 4, crate.y + 5), 1)
    _draw_icon_text(screen, (center[0], center[1] + 2), wdef.icon, max(12, int(radius * 1.05)))


class Pickup(LevelObject):
    """Grants something to a player-lineage pawn on overlap, once. `kind`
    is a plain string so this stays data-safe (no callables in level data):

      a weapon name (rifle, sniper, ...)  one more copy of that weapon, with
                    `ammo` rounds (blank/None = unlimited -- opt in, it isn't
                    the default) -- a weapon with no rounds can't fire
      "ammo"        `amount` rounds for the weapon named by `ammo_for`
      "ingredient"  one ingredient of `color_index`

    Logs a marker on collection. Items are colored by weapon (ingredients by
    palette color) so what's lying on the floor is readable at a glance."""

    PROPERTIES = [
        Prop("kind", "Item", "choice", choices=lambda _p: PICKUP_WEAPONS + ["ammo", "ingredient"]),
        Prop("ammo", "Ammo", "int", min=0, max=999, optional=True,
             visible_if=lambda p: p.kind in WEAPONS,
             help="Rounds this weapon comes with. Blank = unlimited."),
        Prop("ammo_for", "Ammo for", "choice", choices=lambda _p: weapon_names(),
             visible_if=lambda p: p.kind == "ammo"),
        Prop("amount", "Rounds", "int", min=1, max=999, visible_if=lambda p: p.kind == "ammo"),
        Prop("color_index", "Ingredient color", "color_index",
             visible_if=lambda p: p.kind == "ingredient"),
    ]
    EDITOR_NAME = "Pickup"
    EDITOR_PLACEMENT = "point"
    EDITOR_DEFAULT_SIZE = (30, 30)

    def __init__(self, rect, kind, color_index=None, draw_radius=12, key=None,
                 amount=C.AMMO_PICKUP_DEFAULT, ammo="default", ammo_for="pistol"):
        self._ready = False             # until construction finishes, setting kind doesn't touch ammo
        self.rect = rect
        self.kind = kind
        self.color_index = color_index
        self.amount = amount
        self.ammo_for = ammo_for
        self.draw_radius = draw_radius
        self.key = key or f"pickup:{next(_next_key_id)}"
        self.collected = False
        self.ammo = get_weapon(kind).default_ammo if ammo == "default" and kind in WEAPONS else (
            None if ammo == "default" else ammo)
        self._ready = True
        self.on_properties_changed()

    @property
    def kind(self):
        return self._kind

    @kind.setter
    def kind(self, value):
        """Switching an existing pickup to a different weapon brings that
        weapon's usual ammo (an editing convenience). Loading a saved level
        sets kind first and ammo after, so the saved ammo wins."""
        changed = self._ready and value != getattr(self, "_kind", value)
        self._kind = value
        if changed and value in WEAPONS:
            self.ammo = get_weapon(value).default_ammo

    @classmethod
    def editor_create(cls, rect):
        return cls(rect, "rifle")

    def on_properties_changed(self):
        if self.kind == "ingredient" and self.color_index is None:
            self.color_index = 0

    def on_overlap(self, world, actor):
        if self.collected:
            return
        if self.kind == "ingredient":
            actor.ingredients[self.color_index] = actor.ingredients.get(self.color_index, 0) + 1
        elif self.kind == "ammo":
            actor.add_ammo(self.ammo_for, self.amount)
        elif self.kind in WEAPONS:
            actor.grant_weapon(self.kind, self.ammo)
        self.collected = True
        world.ledger.log_marker(world.tick, self.key)

    def reset(self):
        self.collected = False

    def render(self, screen, world):
        if self.collected:
            return
        if self.kind == "ingredient":
            _draw_ingredient(screen, self.rect.center, self.draw_radius, self.color_index)
        elif self.kind == "ammo":
            draw_ammo_item(screen, self.rect.center, self.draw_radius, self.ammo_for)
        else:
            draw_weapon_item(screen, self.rect.center, self.draw_radius, self.kind)


class DroppedItem(LevelObject):
    """Something dropped into the world at runtime -- a weapon (with the
    rounds it was carrying) or an ingredient -- not part of the static
    level, so it lives in World.dynamic_objects rather than level_objects.
    It needs no special pruning-awareness: it only ever exists because a
    specific pawn's recorded action created it, so if that version is ever
    pruned, its ghost never replays the drop and this item simply never
    comes into being in that timeline.

    The dropper is excluded from picking it back up until a falling
    edge -- they have to actually leave the overlap zone and return.
    Otherwise standing still after dropping something would just
    instantly re-collect it. `_excluded_present_this_tick` is checked
    and reset in on_tick, which always runs before on_overlap each tick,
    so it reflects "were they still here as of last tick" with a
    one-tick lag -- negligible in practice.
    """

    def __init__(self, rect, kind, dropped_by=None, draw_radius=10, color_index=None, ammo=None):
        self.rect = rect
        self.kind = kind
        self.color_index = color_index  # only meaningful when kind == "ingredient"
        self.ammo = ammo                # rounds a dropped weapon carries (None = unlimited)
        self.draw_radius = draw_radius
        self.consumed = False
        self._excluded_id = dropped_by
        self._excluded_present_this_tick = True  # assume present at creation; on_tick will confirm/clear

    def on_tick(self, world, tick):
        if self._excluded_id is not None and not self._excluded_present_this_tick:
            self._excluded_id = None  # they left at some point -- welcome back
        self._excluded_present_this_tick = False

    def on_overlap(self, world, actor):
        if self.consumed:
            return
        if self._excluded_id is not None and getattr(actor, "object_id", None) == self._excluded_id:
            self._excluded_present_this_tick = True
            return
        if self.kind == "ingredient":
            actor.ingredients[self.color_index] = actor.ingredients.get(self.color_index, 0) + 1
        else:
            actor.grant_weapon(self.kind, self.ammo)
        self.consumed = True

    def render(self, screen, world):
        if self.consumed:
            return
        if self.kind == "ingredient":
            _draw_ingredient(screen, self.rect.center, self.draw_radius, self.color_index)
        else:
            draw_weapon_item(screen, self.rect.center, self.draw_radius, self.kind)


_font_cache = {}


def _font(size):
    font = _font_cache.get(size)
    if font is None:
        font = _font_cache[size] = pygame.font.SysFont(None, size)
    return font


class LevelText(LevelObject):
    """Persistent text drawn in the world itself -- signs, hints, labels.
    Purely decorative: no collision, no activation. Its rect is just the
    area the text occupies (kept in sync with the text and size) so the
    level maker can select and move it. Write \\n for a line break."""

    PROPERTIES = [
        Prop("text", "Text", "str", help="Write \\n for a new line."),
        Prop("size", "Size", "int", min=10, max=96),
        Prop("color", "Color", "choice", choices=lambda _o: list(C.LEVEL_TEXT_COLORS)),
    ]
    EDITOR_NAME = "Text"
    EDITOR_PLACEMENT = "point"
    EDITOR_DEFAULT_SIZE = (80, 28)

    def __init__(self, topleft, text="Text", size=28, color="white"):
        self.text = text
        self.size = size
        self.color = color
        self.rect = pygame.Rect(topleft[0], topleft[1], 10, 10)
        self.on_properties_changed()

    @classmethod
    def editor_create(cls, rect):
        return cls(rect.topleft)

    def _lines(self):
        return str(self.text).split("\\n")

    def on_properties_changed(self):
        self.size = max(10, int(self.size))
        font = _font(self.size)
        lines = self._lines()
        self.rect.size = (max(font.size(line)[0] for line in lines),
                          font.get_linesize() * len(lines))

    def render(self, screen, world):
        font = _font(self.size)
        color = C.LEVEL_TEXT_COLORS.get(self.color, C.WHITE)
        for i, line in enumerate(self._lines()):
            screen.blit(font.render(line, True, color),
                        (self.rect.x, self.rect.y + i * font.get_linesize()))
