"""Entry point: title screen, level select, a level-maker stub, an
options panel, and the fixed-timestep gameplay loop for Time Tactics.

Gameplay controls: WASD/arrows to move, mouse to aim and left-click to
fire, E to interact, TAB to cycle weapons, Q to drop your current
weapon, SPACE to pause and open the timeline/inventory/scrubber panel
(hold M while paused to peek at the map; drag the scrubber slider at
the bottom of the panel to preview any past moment, click CONFIRM to
travel there), Esc to close the panel, or to leave the level for the
title screen when it's already closed.

Usage: python main.py [level_name]   (skips the title screen and goes
straight into that level; with no argument, starts at the title screen)
"""
import sys
import pygame

import constants as C
from world import World
from weapons import get_weapon, PICKUP_WEAPONS
from level_objects import draw_glyph, draw_weapon_item, draw_ammo_item
from levels import LEVELS, all_levels, USER_PREFIX
from editor import LevelEditor

GHOST_COLOR = (110, 140, 190)
PANEL_BG = (18, 18, 24)
CARD_BG = (26, 27, 34)
CARD_BG_HOVER = (38, 40, 50)
ACCENT = C.BLUE
SLIDER_Y = 50  # from the bottom of the screen

SCREEN_TITLE = "title"
SCREEN_LEVEL_SELECT = "level_select"
SCREEN_LEVEL_EDITOR = "level_editor"
SCREEN_OPTIONS = "options"
SCREEN_LEGEND = "legend"
SCREEN_PLAYING = "playing"


# ---------------------------------------------------------------- gameplay
# (rooms/walls/objects, HUD, timeline/inventory/scrubber panel -- all
# unchanged from the standalone prototype, just relocated under the
# "playing" screen state below.)

def draw_static_world(screen, world, level_objects=None, dynamic_objects=None):
    """Rooms, walls, and level objects -- identical whether we're
    rendering the live game or a scrubber preview, except the preview
    passes in the reconstructed (as-of-target-tick) object lists
    instead of the live ones."""
    if level_objects is None:
        level_objects = world.level_objects
    if dynamic_objects is None:
        dynamic_objects = world.dynamic_objects
    screen.fill(C.BLACK)
    for rect, _label in world.rooms:
        pygame.draw.rect(screen, C.DARK_GREY, rect)
    for wall in world.static_walls:
        pygame.draw.rect(screen, C.GREY, wall)
    for obj in level_objects:
        obj.render(screen, world)
    for obj in dynamic_objects:
        obj.render(screen, world)


def _draw_ghost_circle(screen, x, y, radius):
    """Respects the Options-panel ghost-opacity setting (C.GHOST_ALPHA)
    via a per-call SRCALPHA surface; a plain draw.circle can't do
    partial transparency on its own."""
    if C.GHOST_ALPHA >= 255:
        pygame.draw.circle(screen, GHOST_COLOR, (int(x), int(y)), radius)
        return
    d = radius * 2 + 4
    surf = pygame.Surface((d, d), pygame.SRCALPHA)
    pygame.draw.circle(surf, (*GHOST_COLOR, max(0, C.GHOST_ALPHA)), (d // 2, d // 2), radius)
    screen.blit(surf, (int(x - d // 2), int(y - d // 2)))


def draw_world(screen, world):
    draw_static_world(screen, world)

    for bullet in world.bullets:
        if bullet.trail > 0:
            pygame.draw.line(screen, bullet.color, (bullet.x, bullet.y),
                             (bullet.x - bullet.vx * bullet.trail, bullet.y - bullet.vy * bullet.trail), 2)
        pygame.draw.circle(screen, bullet.color, (int(bullet.x), int(bullet.y)), bullet.radius)

    small_font = pygame.font.SysFont(None, 18)
    for unit in world.enemies + world.npcs:
        if unit.alive:
            pygame.draw.circle(screen, unit.color, (int(unit.x), int(unit.y)), unit.radius)
            _draw_health_bar(screen, unit, unit.hp / unit.max_hp)

    for pawn in world.player_lineage_pawns():
        color = pawn.color
        if pawn.is_ghost:
            _draw_ghost_circle(screen, pawn.x, pawn.y, pawn.radius)
            color = GHOST_COLOR
        else:
            pygame.draw.circle(screen, color, (int(pawn.x), int(pawn.y)), pawn.radius)
        end_x = pawn.x + pawn.aim_x * (pawn.radius + 14)
        end_y = pawn.y + pawn.aim_y * (pawn.radius + 14)
        pygame.draw.line(screen, color, (pawn.x, pawn.y), (end_x, end_y), 2)
        _draw_health_bar(screen, pawn, pawn.hp / pawn.max_hp)  # each version tracks its own HP now
        label = small_font.render(pawn.version_label, True, C.WHITE)
        screen.blit(label, (pawn.x - label.get_width() // 2, pawn.y - pawn.radius - 22))


def draw_scrub_preview(screen, world, scrub_tick, font):
    """Full-map preview for the scrubber: where every ghost/enemy would
    be at scrub_tick, what state every door/terminal/dropped item would
    be in, plus an X at the player's actual (fixed -- the scrubber
    never moves you, only rewinds time) current position."""
    preview = world.preview_at(scrub_tick)
    draw_static_world(screen, world, preview["level_objects"], preview["dynamic_objects"])

    small_font = pygame.font.SysFont(None, 18)
    for x, y, alive in preview["enemies"]:
        if alive:
            pygame.draw.circle(screen, C.RED, (int(x), int(y)), C.UNIT_RADIUS)
    for x, y, alive in preview["npcs"]:
        if alive:
            pygame.draw.circle(screen, C.TEAL, (int(x), int(y)), C.UNIT_RADIUS)

    for label, x, y in preview["ghosts"]:
        _draw_ghost_circle(screen, x, y, C.PLAYER_RADIUS)
        text = small_font.render(label, True, C.WHITE)
        screen.blit(text, (x - text.get_width() // 2, y - C.PLAYER_RADIUS - 18))

    px, py = world.live_pawn.x, world.live_pawn.y
    pygame.draw.line(screen, C.YELLOW, (px - 11, py - 11), (px + 11, py + 11), 3)
    pygame.draw.line(screen, C.YELLOW, (px - 11, py + 11), (px + 11, py - 11), 3)

    tag = font.render(f"PREVIEWING {scrub_tick / C.TICK_RATE:0.1f}s -- X marks where you are now",
                       True, C.YELLOW)
    screen.blit(tag, (30, 20))


def _draw_health_bar(screen, pawn, pct):
    pct = max(0.0, min(1.0, pct))
    bar_w = pawn.radius * 2
    x, y = pawn.x - pawn.radius, pawn.y - pawn.radius - 10
    pygame.draw.rect(screen, C.DARK_GREY, (x, y, bar_w, 5))
    pygame.draw.rect(screen, C.GREEN if pct > 0.4 else C.RED, (x, y, bar_w * pct, 5))


def _ammo_text(pawn, weapon):
    rounds = pawn.ammo_of(weapon)
    return "unlimited" if rounds is None else str(rounds)


def _weapon_label(pawn, world):
    return f"{get_weapon(pawn.selected_weapon).label}: {_ammo_text(pawn, pawn.selected_weapon)}"


def draw_hud(screen, font, big_font, world, clock):
    help_text = font.render(
        "WASD move | Mouse aim/shoot | E interact | TAB switch | Q drop | SPACE menu",
        True, C.GREY)
    screen.blit(help_text, (30, 20))

    hp_text = font.render(f"HP: {int(world.player_lineage_hp())}", True, C.WHITE)
    screen.blit(hp_text, (30, C.SCREEN_HEIGHT - 60))

    screen.blit(font.render(f"{world.player.version_label}: {_weapon_label(world.player, world)}",
                             True, C.WHITE), (30, C.SCREEN_HEIGHT - 36))

    remaining = sum(1 for e in world.enemies if e.alive)
    screen.blit(font.render(f"Enemies remaining: {remaining}", True, C.WHITE),
                (C.SCREEN_WIDTH - 260, C.SCREEN_HEIGHT - 36))

    if world.npcs:
        npcs_alive = sum(1 for n in world.npcs if n.alive)
        screen.blit(font.render(f"NPCs remaining: {npcs_alive}", True, C.TEAL),
                    (C.SCREEN_WIDTH - 260, C.SCREEN_HEIGHT - 84))

    ghost_count = len(world.active_ghosts)
    screen.blit(font.render(f"Ghosts active: {ghost_count}", True, C.WHITE),
                (C.SCREEN_WIDTH - 260, C.SCREEN_HEIGHT - 60))

    frozen_ticks = max((e.status_remaining_ticks("frozen", world.tick)
                         for e in world.enemies if e.alive), default=0)
    if frozen_ticks > 0:
        text = font.render(f"SYSTEM FREEZE: {frozen_ticks / C.TICK_RATE:0.1f}s", True, C.GREEN)
        screen.blit(text, (C.SCREEN_WIDTH // 2 - 110, 50))

    if C.SHOW_DEBUG_OVERLAY:
        debug_text = font.render(f"FPS: {clock.get_fps():0.0f}  tick: {world.tick}  "
                                  f"difficulty: {C.CURRENT_DIFFICULTY}", True, C.GREEN)
        screen.blit(debug_text, (C.SCREEN_WIDTH // 2 - debug_text.get_width() // 2, 20))

    if world.game_over:
        msg = "MISSION COMPLETE" if world.victory else "MISSION FAILED"
        color = C.GREEN if world.victory else C.RED
        text = big_font.render(msg, True, color)
        rect = text.get_rect(center=(C.SCREEN_WIDTH // 2, C.SCREEN_HEIGHT // 2))
        screen.blit(text, rect)


_INVENTORY_WEAPON_LINES = 9  # room reserved for the weapon list drawn in draw_panel (pistol + up to 5 more)


def _ingredient_drop_rows(world, inventory_rect):
    """(color_index, count, rect) for each ingredient color the player
    currently holds -- "drop anywhere from menu": clicking one drops a
    single ingredient of that color at the player's current position.
    Computed fresh wherever needed (matches build_timeline_entries /
    _options_rows / _level_entries), not cached."""
    start_y = inventory_rect.y + 56 + _INVENTORY_WEAPON_LINES * 24 + 20
    rows = []
    y = start_y
    for color_index in sorted(world.player.ingredients):
        count = world.player.ingredients[color_index]
        if count <= 0:
            continue
        rect = pygame.Rect(inventory_rect.x + 16, y, inventory_rect.w - 32, 28)
        rows.append((color_index, count, rect))
        y += 32
    return rows


def build_timeline_entries(world, panel_rect):
    """(label, target, rect) -- 'redo self' plus every other banked
    ancestor. target is the sentinel "restart" for redo-self, or a
    version_id for retaking a specific ancestor."""
    current = world.timeline.current_version
    entries = [(f"Redo {current.label} (try again)", "restart")]
    for v in sorted(world.available_jump_targets(), key=lambda v: v.start_tick):
        entries.append((f"Become {v.label} (from {v.start_tick / C.TICK_RATE:.1f}s)", v.version_id))

    rects = []
    for i, (label, target) in enumerate(entries):
        rects.append((label, target,
                      pygame.Rect(panel_rect.x + 20, panel_rect.y + 60 + i * 40,
                                  panel_rect.w - 40, 34)))
    return rects


def _panel_layout():
    margin, gap = 40, 20
    col_w = (C.SCREEN_WIDTH - margin * 2 - gap * 2) // 3
    timeline_rect = pygame.Rect(margin, 60, col_w, C.SCREEN_HEIGHT - 100)
    inventory_rect = pygame.Rect(margin + col_w + gap, 60, col_w, C.SCREEN_HEIGHT - 100)
    scrubber_rect = pygame.Rect(margin + (col_w + gap) * 2, 60, col_w, C.SCREEN_HEIGHT - 100)
    scrub_button = pygame.Rect(scrubber_rect.x + 16, scrubber_rect.y + 60, scrubber_rect.w - 32, 34)
    confirm_button = pygame.Rect(scrubber_rect.x + 16, scrubber_rect.y + 110, scrubber_rect.w - 32, 34)
    return margin, timeline_rect, inventory_rect, scrubber_rect, scrub_button, confirm_button


def _slider_rect():
    return pygame.Rect(40, C.SCREEN_HEIGHT - SLIDER_Y, C.SCREEN_WIDTH - 80, 14)


def _tick_from_slider_x(slider_rect, mouse_x, max_tick):
    if max_tick <= 0:
        return 0
    frac = (mouse_x - slider_rect.x) / max(1, slider_rect.w)
    frac = max(0.0, min(1.0, frac))
    return int(round(frac * max_tick))


def draw_slider(screen, font, world, scrub_tick):
    rect = _slider_rect()
    pygame.draw.rect(screen, C.DARK_GREY, rect, border_radius=6)
    max_tick = max(1, world.tick)
    frac = scrub_tick / max_tick
    handle_x = rect.x + int(frac * rect.w)
    pygame.draw.rect(screen, C.GREEN, (rect.x, rect.y, handle_x - rect.x, rect.h), border_radius=6)
    pygame.draw.circle(screen, C.YELLOW, (handle_x, rect.centery), 12)

    label = font.render(
        f"Scrub: {scrub_tick / C.TICK_RATE:0.1f}s / {world.tick / C.TICK_RATE:0.1f}s -- drag, then CONFIRM",
        True, C.WHITE)
    screen.blit(label, (rect.x, rect.y - 24))


def draw_panel(screen, font, header_font, world, timeline_entries, hover_index, scrub_tick):
    overlay = pygame.Surface((C.SCREEN_WIDTH, C.SCREEN_HEIGHT), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, 150))
    screen.blit(overlay, (0, 0))

    margin, timeline_rect, inventory_rect, scrubber_rect, scrub_button, confirm_button = _panel_layout()

    for rect, title in ((timeline_rect, "TIMELINE"), (inventory_rect, "INVENTORY"),
                         (scrubber_rect, "SCRUBBER")):
        pygame.draw.rect(screen, PANEL_BG, rect, border_radius=6)
        screen.blit(header_font.render(title, True, C.WHITE), (rect.x + 16, rect.y + 16))

    for i, (label, _target, rect) in enumerate(timeline_entries):
        bg = C.GREY if i == hover_index else C.DARK_GREY
        pygame.draw.rect(screen, bg, rect, border_radius=4)
        screen.blit(font.render(label, True, C.WHITE), (rect.x + 8, rect.y + 8))

    player = world.player
    lines = [f"Wielding: {get_weapon(player.selected_weapon).label}"]
    for weapon in ["pistol"] + list(player.weapons):
        copies = player.weapons.count(weapon)
        name = get_weapon(weapon).label + (f" x{copies}" if copies > 1 else "")
        lines.append(f"  {name}: {_ammo_text(player, weapon)}")
    lines += ["", "TAB switches weapon, Q drops it."]
    for i, line in enumerate(lines):
        screen.blit(font.render(line, True, C.WHITE if line else C.GREY),
                    (inventory_rect.x + 16, inventory_rect.y + 56 + i * 24))

    ingredient_rows = _ingredient_drop_rows(world, inventory_rect)
    if ingredient_rows:
        header_y = inventory_rect.y + 56 + _INVENTORY_WEAPON_LINES * 24
        screen.blit(font.render("Ingredients (click to drop one):", True, C.WHITE),
                    (inventory_rect.x + 16, header_y))
        for color_index, count, rect in ingredient_rows:
            hovered = hover_index == ("drop_ingredient", color_index)
            pygame.draw.rect(screen, C.GREY if hovered else C.DARK_GREY, rect, border_radius=4)
            pygame.draw.circle(screen, C.INGREDIENT_COLORS[color_index], (rect.x + 16, rect.centery), 10)
            label = font.render(f"{color_index}  x{count}", True, C.WHITE)
            screen.blit(label, (rect.x + 34, rect.y + 5))

    pygame.draw.rect(screen, C.GREY if hover_index == "scrub" else C.DARK_GREY,
                      scrub_button, border_radius=4)
    screen.blit(font.render("<< Travel back to my start", True, C.WHITE),
                (scrub_button.x + 8, scrub_button.y + 8))

    pygame.draw.rect(screen, C.GREY if hover_index == "confirm" else C.DARK_GREY,
                      confirm_button, border_radius=4)
    screen.blit(font.render(f"Travel to {scrub_tick / C.TICK_RATE:0.1f}s (scrubbed)", True, C.WHITE),
                (confirm_button.x + 8, confirm_button.y + 8))

    note = ["Drag the slider below to", "preview any past moment,", "then click CONFIRM above.",
            "", "Hold M to peek at the map."]
    for i, line in enumerate(note):
        screen.blit(font.render(line, True, C.GREY),
                    (scrubber_rect.x + 16, confirm_button.bottom + 16 + i * 22))

    hint = font.render("Esc to close", True, C.GREY)
    screen.blit(hint, (margin, C.SCREEN_HEIGHT - 30))

    draw_slider(screen, font, world, scrub_tick)


def _notification_box_rect():
    w, h = 700, 220
    return pygame.Rect(C.SCREEN_WIDTH // 2 - w // 2, C.SCREEN_HEIGHT // 2 - h // 2, w, h)


def draw_notification_overlay(screen, fonts, text):
    """A TextNotification's consequence: pauses the game (see World.step
    and this file's accumulator gating) until the player clicks inside
    the box. The game world stays visible, dimmed, behind it."""
    overlay = pygame.Surface((C.SCREEN_WIDTH, C.SCREEN_HEIGHT), pygame.SRCALPHA)
    overlay.fill((0, 0, 0, 180))
    screen.blit(overlay, (0, 0))

    box = _notification_box_rect()
    pygame.draw.rect(screen, PANEL_BG, box, border_radius=10)
    pygame.draw.rect(screen, ACCENT, box, width=2, border_radius=10)

    font = fonts["body"]
    max_width = box.w - 48
    lines, current = [], ""
    for word in text.split(" "):
        trial = f"{current} {word}".strip()
        if font.size(trial)[0] <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)

    line_height = font.get_height() + 6
    start_y = box.centery - (len(lines) * line_height) // 2 - 10
    for i, line in enumerate(lines):
        surf = font.render(line, True, C.WHITE)
        screen.blit(surf, (box.centerx - surf.get_width() // 2, start_y + i * line_height))

    hint = font.render("(click to continue)", True, C.GREY)
    screen.blit(hint, (box.centerx - hint.get_width() // 2, box.bottom - 36))


# ------------------------------------------------------------- menu screens

def _back_button_rect():
    return pygame.Rect(30, 30, 120, 40)


def _draw_back_button(screen, font, hovered):
    rect = _back_button_rect()
    pygame.draw.rect(screen, C.GREY if hovered else C.DARK_GREY, rect, border_radius=6)
    text = font.render("< Back", True, C.WHITE)
    screen.blit(text, text.get_rect(center=rect.center))


def _title_buttons():
    labels_and_keys = [("SELECT LEVEL", "level_select"),
                        ("LEVEL MAKER", "level_maker"),
                        ("OPTIONS", "options")]
    w, h, gap = 380, 66, 22
    x = C.SCREEN_WIDTH // 2 - w // 2
    start_y = 400
    return [(label, key, pygame.Rect(x, start_y + i * (h + gap), w, h))
            for i, (label, key) in enumerate(labels_and_keys)]


def draw_title_screen(screen, fonts, hover_key):
    screen.fill(C.BLACK)
    title_surf = fonts["title"].render(C.GAME_TITLE.upper(), True, C.WHITE)
    screen.blit(title_surf, title_surf.get_rect(center=(C.SCREEN_WIDTH // 2, 220)))
    sub_surf = fonts["sub"].render("a time-travel tactics prototype", True, C.GREY)
    screen.blit(sub_surf, sub_surf.get_rect(center=(C.SCREEN_WIDTH // 2, 278)))

    for label, key, rect in _title_buttons():
        hovered = key == hover_key
        pygame.draw.rect(screen, C.GREY if hovered else C.DARK_GREY, rect, border_radius=8)
        pygame.draw.rect(screen, ACCENT if hovered else C.GREY, rect, width=2, border_radius=8)
        text = fonts["body"].render(label, True, C.WHITE)
        screen.blit(text, text.get_rect(center=rect.center))

    hint = fonts["body"].render("Esc to quit", True, C.GREY)
    screen.blit(hint, hint.get_rect(center=(C.SCREEN_WIDTH // 2, C.SCREEN_HEIGHT - 40)))


LEVEL_LIST_TOP = 150


def _level_list_viewport():
    return pygame.Rect(0, LEVEL_LIST_TOP, C.SCREEN_WIDTH, C.SCREEN_HEIGHT - LEVEL_LIST_TOP - 10)


def _level_entries():
    """(key, LevelSpec, rect) for every level -- built-in and saved by the
    level maker -- computed fresh only when this screen is entered, not
    every frame. Rects are laid out top to bottom; the screen scrolls."""
    entries = []
    y = LEVEL_LIST_TOP + 10
    for key, builder in all_levels().items():
        try:
            spec = builder()
        except Exception:
            continue   # a damaged level file shouldn't take down the menu
        rect = pygame.Rect(C.SCREEN_WIDTH // 2 - 380, y, 760, 96)
        entries.append((key, spec, rect))
        y += 96 + 14
    return entries


def _level_max_scroll(entries):
    if not entries:
        return 0
    return max(0, entries[-1][2].bottom + 10 - _level_list_viewport().bottom)


def draw_level_select_screen(screen, fonts, entries, hover_key, back_hovered, scroll=0):
    screen.fill(C.BLACK)
    header = fonts["header"].render("SELECT LEVEL", True, C.WHITE)
    screen.blit(header, header.get_rect(center=(C.SCREEN_WIDTH // 2, 90)))

    viewport = _level_list_viewport()
    screen.set_clip(viewport)
    for key, spec, base_rect in entries:
        rect = base_rect.move(0, -scroll)
        if not rect.colliderect(viewport):
            continue
        hovered = key == hover_key
        pygame.draw.rect(screen, CARD_BG_HOVER if hovered else CARD_BG, rect, border_radius=8)
        pygame.draw.rect(screen, ACCENT if hovered else C.DARK_GREY, rect, width=2, border_radius=8)
        name_surf = fonts["body"].render(spec.name, True, C.WHITE)
        screen.blit(name_surf, (rect.x + 24, rect.y + 14))
        if key.startswith(USER_PREFIX):
            tag = fonts["body"].render("your level", True, C.TEAL)
            screen.blit(tag, (rect.right - tag.get_width() - 20, rect.y + 14))
        enemy_count = sum(1 for u in spec.units if u.faction.value == "enemy")
        npc_count = sum(1 for u in spec.units if u.faction.value == "npc")
        detail = f"{enemy_count} enemies, {npc_count} NPCs -- {len(spec.objectives)} objective(s)"
        screen.blit(fonts["body"].render(detail, True, C.GREY), (rect.x + 24, rect.y + 42))
        if getattr(spec, "description", ""):
            text = spec.description
            while text and fonts["body"].size(text)[0] > rect.w - 48:
                text = text[:-4] + "..."
            screen.blit(fonts["body"].render(text, True, (120, 124, 140)), (rect.x + 24, rect.y + 68))
    screen.set_clip(None)

    max_scroll = _level_max_scroll(entries)
    if max_scroll > 0:
        bar_h = max(30, viewport.h * viewport.h / (viewport.h + max_scroll))
        bar_y = viewport.y + (viewport.h - bar_h) * scroll / max_scroll
        pygame.draw.rect(screen, C.GREY, (C.SCREEN_WIDTH // 2 + 392, bar_y, 6, bar_h), border_radius=3)

    _draw_back_button(screen, fonts["body"], back_hovered)


def _options_rows():
    rows = [
        ("difficulty", "Difficulty", C.CURRENT_DIFFICULTY),
        ("ghost_opacity", "Ghost Opacity", C.CURRENT_GHOST_OPACITY),
        ("debug_overlay", "Show FPS / Tick Counter", "ON" if C.SHOW_DEBUG_OVERLAY else "OFF"),
    ]
    entries = []
    y = 210
    for key, label, value in rows:
        rect = pygame.Rect(C.SCREEN_WIDTH // 2 - 380, y, 760, 64)
        entries.append((key, label, value, rect))
        y += 64 + 16
    return entries


def _cycle_option(key):
    if key == "difficulty":
        order = C.DIFFICULTY_ORDER
        C.set_difficulty(order[(order.index(C.CURRENT_DIFFICULTY) + 1) % len(order)])
    elif key == "ghost_opacity":
        order = C.GHOST_OPACITY_ORDER
        C.set_ghost_opacity(order[(order.index(C.CURRENT_GHOST_OPACITY) + 1) % len(order)])
    elif key == "debug_overlay":
        C.SHOW_DEBUG_OVERLAY = not C.SHOW_DEBUG_OVERLAY


def _legend_button_rect():
    rows = _options_rows()
    last = rows[-1][3]
    return pygame.Rect(last.x, last.bottom + 24, last.w, 56)


def draw_options_screen(screen, fonts, hover_key, back_hovered):
    screen.fill(C.BLACK)
    header = fonts["header"].render("OPTIONS", True, C.WHITE)
    screen.blit(header, header.get_rect(center=(C.SCREEN_WIDTH // 2, 90)))
    note = fonts["body"].render("(work in progress -- more settings coming later)", True, C.GREY)
    screen.blit(note, note.get_rect(center=(C.SCREEN_WIDTH // 2, 130)))

    for key, label, value, rect in _options_rows():
        hovered = key == hover_key
        pygame.draw.rect(screen, CARD_BG_HOVER if hovered else CARD_BG, rect, border_radius=8)
        pygame.draw.rect(screen, ACCENT if hovered else C.DARK_GREY, rect, width=2, border_radius=8)
        label_surf = fonts["body"].render(label, True, C.WHITE)
        screen.blit(label_surf, (rect.x + 24, rect.centery - label_surf.get_height() // 2))
        value_surf = fonts["body"].render(f"{value}   (click to change)", True, ACCENT)
        screen.blit(value_surf, (rect.right - 24 - value_surf.get_width(),
                                  rect.centery - value_surf.get_height() // 2))

    legend_rect = _legend_button_rect()
    legend_hovered = hover_key == "legend"
    pygame.draw.rect(screen, CARD_BG_HOVER if legend_hovered else CARD_BG, legend_rect, border_radius=8)
    pygame.draw.rect(screen, ACCENT if legend_hovered else C.DARK_GREY, legend_rect, width=2, border_radius=8)
    legend_text = fonts["body"].render("VIEW LEGEND -- what objects look like in each state", True, C.WHITE)
    screen.blit(legend_text, legend_text.get_rect(center=legend_rect.center))

    _draw_back_button(screen, fonts["body"], back_hovered)


def _legend_swatch(screen, font, x, y, size, color, label, shape="rect"):
    rect = pygame.Rect(x, y, size, size)
    if shape == "striped":
        pygame.draw.rect(screen, color, rect)
        stripe_w = 6
        for sx in range(rect.x, rect.x + rect.w, stripe_w * 2):
            stripe = pygame.Rect(sx, rect.y, min(stripe_w, rect.right - sx), rect.h)
            pygame.draw.rect(screen, C.BLACK, stripe)
    elif shape == "rounded":
        pygame.draw.rect(screen, color, rect, border_radius=8)
    elif shape == "circle":
        radius = size // 2
        center = (x + radius, y + radius)
        pygame.draw.circle(screen, color, center, radius)
        pygame.draw.circle(screen, C.BLACK, center, radius, width=2)
        pygame.draw.circle(screen, C.BLACK, center, max(2, radius // 3))
    elif shape == "platform":
        pygame.draw.rect(screen, color, rect, border_radius=8)
        pygame.draw.line(screen, C.BLACK, (rect.x + 4, rect.centery), (rect.right - 4, rect.centery), 2)
    else:
        pygame.draw.rect(screen, color, rect)
    text = font.render(label, True, C.GREY)
    screen.blit(text, (x + size // 2 - text.get_width() // 2, y + size + 4))


def draw_legend_screen(screen, fonts, back_hovered):
    screen.fill(C.BLACK)
    font = fonts["body"]
    header = fonts["header"].render("LEGEND", True, C.WHITE)
    screen.blit(header, header.get_rect(center=(C.SCREEN_WIDTH // 2, 56)))

    states = [("Disabled", "disabled"), ("Enabled", "enabled"), ("Activated", "activated")]
    # (name, glyph kind, note). The glyphs are the very ones the game and the level maker draw with.
    object_rows = [
        ("Terminal", "terminal", "A screen: toggles on/off each time it's interacted with."),
        ("Door", "door", "Planks: blocks while closed; gone once activated (dotted)."),
        ("Kill-Gate", "killgate", "Stripes: deadly to anyone who touches it until activated."),
        ("Mixing Pad", "mixing_pad", "A ring: activates once its exact ingredient recipe is on it."),
        ("Target", "target", "A bullseye: toggles each time it's shot, by anyone."),
        ("Platform", "platform", "A plate: active while stood on; off when stepped off."),
    ]

    swatch = 36
    col_gap = 100
    row_y = 112
    label_x = C.SCREEN_WIDTH // 2 - 460
    state_header_x = label_x + 170

    for i, (state_label, _state) in enumerate(states):
        screen.blit(font.render(state_label, True, C.GREY), (state_header_x + i * col_gap, row_y - 24))

    for name, kind, note in object_rows:
        screen.blit(font.render(name, True, C.WHITE), (label_x, row_y + swatch // 2 - 10))
        x = state_header_x
        for _label, state in states:
            draw_glyph(kind, screen, pygame.Rect(x, row_y, swatch, swatch), state)
            x += col_gap
        screen.blit(font.render(note, True, C.GREY), (x + 16, row_y + swatch // 2 - 10))
        row_y += swatch + 26

    # Kill-gate bullet behaviour, which the three swatches above can't say on their own
    screen.blit(font.render("Kill-gate bullets: pass while Disabled (grey) - STOPPED while Enabled (barrier line) - gone once Activated.",
                            True, C.GREY), (label_x, row_y - 12))
    row_y += 22

    screen.blit(font.render("Ingredients", True, C.WHITE), (label_x, row_y + 6))
    x = state_header_x
    for i, color in enumerate(C.INGREDIENT_COLORS):
        pygame.draw.circle(screen, color, (x + 14, row_y + 14), 14)
        pygame.draw.circle(screen, C.BLACK, (x + 14, row_y + 14), 14, width=2)
        num = font.render(str(i), True, C.BLACK)
        screen.blit(num, (x + 14 - num.get_width() // 2, row_y + 14 - num.get_height() // 2))
        x += 36
    screen.blit(font.render("Pick up, carry, and drop anywhere to mix on a pad.", True, C.GREY), (x + 16, row_y + 6))
    row_y += 46

    screen.blit(font.render("Weapons", True, C.WHITE), (label_x, row_y + 6))
    x = state_header_x
    for name in PICKUP_WEAPONS:
        draw_weapon_item(screen, (x + 16, row_y + 14), 15, name)
        x += 40
    screen.blit(font.render("Discs, one color per gun. TAB cycles weapons; Q drops one.", True, C.GREY), (x + 12, row_y + 6))
    row_y += 46

    screen.blit(font.render("Ammo crates", True, C.WHITE), (label_x, row_y + 6))
    x = state_header_x
    for name in ["pistol"] + PICKUP_WEAPONS:
        draw_ammo_item(screen, (x + 16, row_y + 14), 15, name)
        x += 40
    screen.blit(font.render("Boxes in the matching gun's color. Each feeds only its own gun.", True, C.GREY), (x + 12, row_y + 6))
    row_y += 46

    screen.blit(font.render("Pawns", True, C.WHITE), (label_x, row_y + 6))
    x = state_header_x
    for label, color in [("Player", C.BLUE), ("Ghost", GHOST_COLOR), ("Enemy", C.RED), ("NPC", C.TEAL)]:
        pygame.draw.circle(screen, color, (x + 14, row_y + 14), 14)
        screen.blit(font.render(label, True, C.GREY), (x + 32, row_y + 4))
        x += 110

    _draw_back_button(screen, font, back_hovered)


def main(level_name=None):
    pygame.init()
    pygame.display.set_caption(C.GAME_TITLE)
    screen = pygame.display.set_mode((C.SCREEN_WIDTH, C.SCREEN_HEIGHT))
    clock = pygame.time.Clock()
    fonts = {
        "body": pygame.font.SysFont(None, 24),
        "header": pygame.font.SysFont(None, 46),
        "sub": pygame.font.SysFont(None, 26),
        "big": pygame.font.SysFont(None, 56),
        "title": pygame.font.SysFont(None, 88),
    }

    app_screen = SCREEN_TITLE
    world = None
    level_entries = []
    level_scroll = 0
    editor = None
    play_from_editor = False

    menu_open = False
    map_peek = False
    scrub_dragging = False
    scrub_tick = 0
    accumulator = 0.0

    def start_world(spec):
        nonlocal world, app_screen, menu_open, map_peek, scrub_dragging, scrub_tick, accumulator
        world = World(spec)
        # The click that started the level (Select Level, then the level
        # card) is still physically down for a frame or two after this
        # returns -- without this, LiveController reads that as "fire"
        # and the player shoots at the moment of spawning.
        world.live_pawn.controller.suppress_fire_until_release = True
        pygame.display.set_caption(f"{C.GAME_TITLE} - {spec.name}")
        menu_open = False
        map_peek = False
        scrub_dragging = False
        scrub_tick = world.tick
        accumulator = 0.0
        app_screen = SCREEN_PLAYING

    def start_level(key):
        nonlocal play_from_editor
        play_from_editor = False
        start_world(all_levels()[key]())

    def enter_editor(message=None):
        """The editor wants a bigger window than the game; resize on the
        way in, and turn on key-repeat so held Backspace/arrows work."""
        nonlocal app_screen, screen
        screen = pygame.display.set_mode(editor.size)
        pygame.key.set_repeat(400, 35)
        pygame.display.set_caption(f"{C.GAME_TITLE} - Level Maker")
        if message:
            editor.say(message, 5)
        app_screen = SCREEN_LEVEL_EDITOR

    def leave_editor():
        nonlocal screen
        pygame.key.set_repeat()   # back to one KEYDOWN per press, so held keys can't spam the pause menu
        screen = pygame.display.set_mode((C.SCREEN_WIDTH, C.SCREEN_HEIGHT))

    if level_name:
        start_level(level_name)

    running = True
    while running:
        frame_time = min(clock.tick(C.FPS) / 1000.0, 0.25)
        mouse_pos = pygame.mouse.get_pos()

        editor_events = []
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
                continue

            if app_screen == SCREEN_TITLE:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    for _label, key, rect in _title_buttons():
                        if rect.collidepoint(event.pos):
                            if key == "level_select":
                                level_entries = _level_entries()
                                level_scroll = 0
                                app_screen = SCREEN_LEVEL_SELECT
                            elif key == "level_maker":
                                editor = LevelEditor()
                                enter_editor()
                            elif key == "options":
                                app_screen = SCREEN_OPTIONS
                            break
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    running = False

            elif app_screen == SCREEN_LEVEL_SELECT:
                if event.type == pygame.MOUSEWHEEL:
                    level_scroll = max(0, min(_level_max_scroll(level_entries), level_scroll - event.y * 40))
                elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    if _back_button_rect().collidepoint(event.pos):
                        app_screen = SCREEN_TITLE
                    elif _level_list_viewport().collidepoint(event.pos):
                        for key, _spec, rect in level_entries:
                            if rect.move(0, -level_scroll).collidepoint(event.pos):
                                start_level(key)
                                break
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    app_screen = SCREEN_TITLE

            elif app_screen == SCREEN_LEVEL_EDITOR:
                editor_events.append(event)

            elif app_screen == SCREEN_OPTIONS:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    if _back_button_rect().collidepoint(event.pos):
                        app_screen = SCREEN_TITLE
                    elif _legend_button_rect().collidepoint(event.pos):
                        app_screen = SCREEN_LEGEND
                    else:
                        for key, _label, _value, rect in _options_rows():
                            if rect.collidepoint(event.pos):
                                _cycle_option(key)
                                break
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    app_screen = SCREEN_TITLE

            elif app_screen == SCREEN_LEGEND:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 \
                        and _back_button_rect().collidepoint(event.pos):
                    app_screen = SCREEN_OPTIONS
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    app_screen = SCREEN_OPTIONS

            elif app_screen == SCREEN_PLAYING and world.notification_queue:
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 \
                        and _notification_box_rect().collidepoint(event.pos):
                    world.dismiss_notification()

            elif app_screen == SCREEN_PLAYING:
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        if menu_open:
                            menu_open = False
                            map_peek = False
                            scrub_dragging = False
                        elif play_from_editor:
                            world = None
                            play_from_editor = False
                            enter_editor("Back from test play.")
                        else:
                            world = None
                            pygame.display.set_caption(C.GAME_TITLE)
                            app_screen = SCREEN_TITLE
                    elif event.key == pygame.K_SPACE and not world.game_over:
                        menu_open = not menu_open
                        if menu_open:
                            scrub_tick = world.tick
                        else:
                            map_peek = False
                            scrub_dragging = False
                    elif event.key == pygame.K_m and menu_open:
                        map_peek = True
                elif event.type == pygame.KEYUP:
                    if event.key == pygame.K_m:
                        map_peek = False
                elif event.type == pygame.MOUSEBUTTONDOWN and menu_open and not map_peek and event.button == 1:
                    slider_rect = _slider_rect()
                    grabbable = slider_rect.inflate(0, 20)
                    if grabbable.collidepoint(event.pos):
                        scrub_dragging = True
                        scrub_tick = _tick_from_slider_x(slider_rect, event.pos[0], world.tick)
                    else:
                        _margin, timeline_rect, inventory_rect, _scrub_rect, scrub_button, confirm_button = _panel_layout()
                        if scrub_button.collidepoint(event.pos):
                            world.request_jump(None)
                            world.live_pawn.controller.suppress_fire_until_release = True
                            menu_open = False
                        elif confirm_button.collidepoint(event.pos):
                            world.request_jump(target_tick=scrub_tick)
                            world.live_pawn.controller.suppress_fire_until_release = True
                            menu_open = False
                        else:
                            dropped = False
                            for color_index, _count, rect in _ingredient_drop_rows(world, inventory_rect):
                                if rect.collidepoint(event.pos):
                                    world.player.drop_ingredient(world, color_index)
                                    dropped = True
                                    break
                            if not dropped:
                                for label, target, rect in build_timeline_entries(world, timeline_rect):
                                    if rect.collidepoint(event.pos):
                                        if target == "restart":
                                            world.restart_current()
                                        else:
                                            world.request_jump(target)
                                        world.live_pawn.controller.suppress_fire_until_release = True
                                        menu_open = False
                                        break
                elif event.type == pygame.MOUSEMOTION and scrub_dragging:
                    scrub_tick = _tick_from_slider_x(_slider_rect(), event.pos[0], world.tick)
                elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
                    scrub_dragging = False

        if app_screen == SCREEN_LEVEL_EDITOR:
            editor.frame(screen, editor_events, mouse_pos)
            request = editor.take_request()
            if request is not None and request[0] == "exit":
                leave_editor()
                editor = None
                pygame.display.set_caption(C.GAME_TITLE)
                app_screen = SCREEN_TITLE
            elif request is not None and request[0] == "play":
                leave_editor()
                play_from_editor = True
                start_world(request[1])

        if app_screen == SCREEN_TITLE:
            hover_key = next((key for _l, key, rect in _title_buttons() if rect.collidepoint(mouse_pos)), None)
            draw_title_screen(screen, fonts, hover_key)

        elif app_screen == SCREEN_LEVEL_SELECT:
            hover_key = None
            if _level_list_viewport().collidepoint(mouse_pos):
                hover_key = next((key for key, _s, rect in level_entries
                                  if rect.move(0, -level_scroll).collidepoint(mouse_pos)), None)
            back_hovered = _back_button_rect().collidepoint(mouse_pos)
            draw_level_select_screen(screen, fonts, level_entries, hover_key, back_hovered, level_scroll)

        elif app_screen == SCREEN_OPTIONS:
            hover_key = next((key for key, _l, _v, rect in _options_rows() if rect.collidepoint(mouse_pos)), None)
            if hover_key is None and _legend_button_rect().collidepoint(mouse_pos):
                hover_key = "legend"
            back_hovered = _back_button_rect().collidepoint(mouse_pos)
            draw_options_screen(screen, fonts, hover_key, back_hovered)

        elif app_screen == SCREEN_LEGEND:
            back_hovered = _back_button_rect().collidepoint(mouse_pos)
            draw_legend_screen(screen, fonts, back_hovered)

        elif app_screen == SCREEN_PLAYING:
            if not menu_open and not world.notification_queue:
                accumulator += frame_time
                while accumulator >= C.DT:
                    world.step(C.DT)
                    accumulator -= C.DT
            else:
                accumulator = 0.0

            if menu_open and scrub_dragging:
                draw_scrub_preview(screen, world, scrub_tick, fonts["body"])
                draw_slider(screen, fonts["body"], world, scrub_tick)
            else:
                draw_world(screen, world)
                draw_hud(screen, fonts["body"], fonts["big"], world, clock)
                if play_from_editor:
                    tag = fonts["body"].render("TEST PLAY  --  Esc returns to the level maker", True, C.YELLOW)
                    screen.blit(tag, (C.SCREEN_WIDTH // 2 - tag.get_width() // 2, C.SCREEN_HEIGHT - 28))

                if world.notification_queue:
                    draw_notification_overlay(screen, fonts, world.notification_queue[0])
                elif menu_open and not map_peek:
                    _margin, timeline_rect, inventory_rect, _scrub, scrub_button, confirm_button = _panel_layout()
                    entries = build_timeline_entries(world, timeline_rect)
                    hover_index = next((i for i, (_l, _t, r) in enumerate(entries)
                                         if r.collidepoint(mouse_pos)), -1)
                    if scrub_button.collidepoint(mouse_pos):
                        hover_index = "scrub"
                    elif confirm_button.collidepoint(mouse_pos):
                        hover_index = "confirm"
                    else:
                        for color_index, _count, rect in _ingredient_drop_rows(world, inventory_rect):
                            if rect.collidepoint(mouse_pos):
                                hover_index = ("drop_ingredient", color_index)
                                break
                    draw_panel(screen, fonts["body"], fonts["header"], world, entries, hover_index, scrub_tick)
                elif menu_open and map_peek:
                    tag = fonts["body"].render("MAP VIEW -- release M to return to the menu", True, C.GREEN)
                    screen.blit(tag, (30, C.SCREEN_HEIGHT - 90))

        pygame.display.flip()

    pygame.quit()
    sys.exit()


if __name__ == "__main__":
    direct_level = sys.argv[1] if len(sys.argv) > 1 else None
    main(direct_level)
