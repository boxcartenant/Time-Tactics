"""The level maker.

Layout: a top bar (file / edit / view / play), a palette on the left, the
map in the middle, and a properties panel on the right. The map renders
the level exactly as the game does -- same primitives, scaled to fit --
and adds editor-only overlays on top: selection handles, link lines,
movement paths, win/loss regions, and markers for objects that have no
presence in play (text notifications, freeze triggers).

The properties panel is a generic walker over each object's declared
PROPERTIES schema (schema.py): add a property to an object definition and
it appears here and in the save file with no editor changes. The link
sections (prerequisites / corequisites / consequents) appear for any
object that is Activatable.

Editing model: every change goes through commit(), which snapshots the
whole document as a dict and, if it differs from the last snapshot, pushes
the old one on the undo stack. That makes undo/redo correct for every kind
of edit -- drags, property fields, links, deletions -- without each one
needing its own undo logic.
"""
from __future__ import annotations
import math
import pygame

import constants as C
import gui as G
import level_doc
import levels
from gui import Gui
from schema import visible_properties, properties_of, set_property, notify_changed, pretty
from weapons import WEAPONS, PICKUP_WEAPONS, get_weapon, weapon_names
from level_objects import draw_glyph
from level_doc import EditorDocument, Wall, Room, PlayerSpawn, ExtraPlayerSpawn
from units import UnitSpec, WeaponSpec, Faction, MovementMode, TargetMode
from activation import Activatable, ConsequentMode
from level_objects import (Door, Terminal, FreezeTrigger, KillGate, MixingPad, Target, Platform,
                           TextNotification, Pickup, LevelText, _activation_color)
from objectives import (RegionObjective, PlayerEntersRegion, NPCEntersRegion, EnemyEntersRegion)

LEVEL_W, LEVEL_H = C.SCREEN_WIDTH, C.SCREEN_HEIGHT
LEVEL_RECT = pygame.Rect(0, 0, LEVEL_W, LEVEL_H)
MIN_SIZE = 10
UNDO_LIMIT = 80

LINK_SECTIONS = [("prerequisites", "Prerequisites", (90, 140, 230)),
                 ("corequisites", "Corequisites", C.ORANGE),
                 ("consequents", "Consequents", C.GREEN)]
LINK_COLOR = {key: color for key, _t, color in LINK_SECTIONS}


class PaletteEntry:
    def __init__(self, name, category, cls, preset=None, color=C.GREY):
        self.name, self.category, self.cls = name, category, cls
        self.preset = preset or {}
        self.color = color

    @property
    def placement(self):
        return getattr(self.cls, "EDITOR_PLACEMENT", "point")

    @property
    def default_size(self):
        return getattr(self.cls, "EDITOR_DEFAULT_SIZE", (40, 40))


PALETTE = [
    PaletteEntry("Room (floor)", "Terrain", Room, color=(80, 82, 90)),
    PaletteEntry("Wall", "Terrain", Wall, color=C.GREY),
    PaletteEntry("Terminal", "Logic", Terminal, color=C.YELLOW),
    PaletteEntry("Door", "Logic", Door, color=C.YELLOW),
    PaletteEntry("Kill-Gate", "Logic", KillGate, color=C.YELLOW),
    PaletteEntry("Target", "Logic", Target, color=C.YELLOW),
    PaletteEntry("Platform", "Logic", Platform, color=C.YELLOW),
    PaletteEntry("Mixing Pad", "Logic", MixingPad, color=C.YELLOW),
    PaletteEntry("Text Notification", "Logic", TextNotification, color=C.YELLOW),
    PaletteEntry("Freeze Trigger", "Logic", FreezeTrigger, color=C.YELLOW),
    *[PaletteEntry(WEAPONS[name].label, "Items", Pickup, {"kind": name}, color=WEAPONS[name].color)
      for name in PICKUP_WEAPONS],
    PaletteEntry("Ammo", "Items", Pickup, {"kind": "ammo"}, color=C.ORANGE),
    PaletteEntry("Ingredient", "Items", Pickup, {"kind": "ingredient"}, color=C.INGREDIENT_COLORS[0]),
    PaletteEntry("Player Start", "Pawns", PlayerSpawn, color=C.BLUE),
    PaletteEntry("Extra Player (placeholder)", "Pawns", ExtraPlayerSpawn, color=(120, 160, 225)),
    PaletteEntry("Enemy", "Pawns", UnitSpec, {"faction": Faction.ENEMY}, color=C.RED),
    PaletteEntry("NPC", "Pawns", UnitSpec, {"faction": Faction.NPC, "target_mode": TargetMode.NONE}, color=C.TEAL),
    PaletteEntry("Text", "Decor", LevelText, color=C.WHITE),
    PaletteEntry("Win: player in region", "Conditions", PlayerEntersRegion, color=C.GREEN),
    PaletteEntry("Win: NPC in region", "Conditions", NPCEntersRegion, color=C.GREEN),
    PaletteEntry("Loss: enemy in region", "Conditions", EnemyEntersRegion, color=C.RED),
]


def _is_point_entity(e):
    return isinstance(e, (UnitSpec, PlayerSpawn, ExtraPlayerSpawn))


def _entity_radius(e):
    return C.PLAYER_RADIUS if isinstance(e, (PlayerSpawn, ExtraPlayerSpawn)) else C.UNIT_RADIUS


class _EditorCore:
    PALETTE_W = 240
    PROPS_W = 360
    TOP_H = 46
    STATUS_H = 28
    WINDOW_BG = (16, 16, 20)

    # ------------------------------------------------------------ setup
    @staticmethod
    def preferred_size():
        try:
            desktop_w, desktop_h = pygame.display.get_desktop_sizes()[0]
        except Exception:
            desktop_w, desktop_h = 1600, 900
        return (max(1100, min(1500, desktop_w - 40)), max(680, min(840, desktop_h - 100)))

    def __init__(self, size=None, directory=None):
        self.gui = Gui()
        self.directory = directory          # where user levels live (tests override)
        self.export_dir = None              # default export folder (None = level_doc.EXPORT_DIR)
        self.request = None                 # ("exit",) or ("play", spec), read by main
        self.map_surface = pygame.Surface((LEVEL_W, LEVEL_H))
        self.scroll = {}
        self.tool = None                    # None = select; else a PaletteEntry
        self.drag = None
        self.pick = None
        self.active_section = None
        self.highlight = None
        self.show_overlays = False
        self.snap_on = True
        self.grid = C.EDITOR_GRID_SIZE
        self.modal = None
        self.status_msg, self.status_until = "", 0
        self.cursor_level = (0, 0)
        self.resize(size or self.preferred_size())
        self.new_document()

    def resize(self, size):
        w, h = size
        self.size = size
        self.r_top = pygame.Rect(0, 0, w, self.TOP_H)
        body_h = h - self.TOP_H - self.STATUS_H
        self.r_palette = pygame.Rect(0, self.TOP_H, self.PALETTE_W, body_h)
        self.r_props = pygame.Rect(w - self.PROPS_W, self.TOP_H, self.PROPS_W, body_h)
        self.r_map = pygame.Rect(self.PALETTE_W, self.TOP_H, w - self.PALETTE_W - self.PROPS_W, body_h)
        self.r_status = pygame.Rect(0, h - self.STATUS_H, w, self.STATUS_H)
        pad = 12
        self.scale = min((self.r_map.w - 2 * pad) / LEVEL_W, (self.r_map.h - 2 * pad) / LEVEL_H)
        self.origin = (self.r_map.centerx - LEVEL_W * self.scale / 2,
                       self.r_map.centery - LEVEL_H * self.scale / 2)

    # --- coordinate helpers --------------------------------------------
    def to_screen(self, p):
        return (self.origin[0] + p[0] * self.scale, self.origin[1] + p[1] * self.scale)

    def to_level(self, p):
        return ((p[0] - self.origin[0]) / self.scale, (p[1] - self.origin[1]) / self.scale)

    def snap(self, v):
        return round(v / self.grid) * self.grid if self.snap_on else round(v)

    def snap_pt(self, p):
        return (self.snap(p[0]), self.snap(p[1]))

    def screen_rect(self, rect):
        x, y = self.to_screen(rect.topleft)
        return pygame.Rect(round(x), round(y), max(1, round(rect.w * self.scale)),
                           max(1, round(rect.h * self.scale)))

    # ------------------------------------------------------------ document management
    def new_document(self):
        self._install(EditorDocument.new_default(), None)
        self.say("New level.")

    def _install(self, doc, path):
        self.doc, self.path = doc, path
        self.selected = None
        self.tool = None
        self.pick = None
        self.drag = None
        self.active_section = None
        self.highlight = None
        self.dirty = False
        self.undo, self.redo = [], []
        self._base = (doc.to_dict(), None)
        self._typing_start = None

    def say(self, message, seconds=3.5):
        self.status_msg = message
        self.status_until = pygame.time.get_ticks() + int(seconds * 1000)

    def title(self):
        return f"{self.doc.name}{'*' if self.dirty else ''}"

    # --- undo / redo -----------------------------------------------------
    def _selection_path(self):
        e = self.selected
        if e is None:
            return None
        if isinstance(e, PlayerSpawn):
            return ("spawn", 0)
        lst = self.doc.list_for(e)
        return (self._category_of(e), lst.index(e)) if lst and e in lst else None

    def _category_of(self, e):
        for cat in EditorDocument.CATEGORIES:
            if e in getattr(self.doc, cat):
                return cat
        return None

    def _resolve_path(self, path):
        if path is None:
            return None
        cat, index = path
        if cat == "spawn":
            return self.doc.spawn
        lst = getattr(self.doc, cat, [])
        return lst[index] if 0 <= index < len(lst) else None

    def commit(self):
        """Record the document's current state if it changed.

        Text fields apply every keystroke, so one typing session would
        otherwise leave an undo step per character. While a field is being
        typed in, changes are folded into a single step that is filed when
        the field loses focus."""
        current = self.doc.to_dict()
        typing = self.gui.text_focused
        if typing and self._typing_start is None:
            if current != self._base[0]:                    # settle anything that changed before typing began
                self.undo.append(self._base)
                del self.undo[:-UNDO_LIMIT]
                self.redo.clear()
                self._base = (current, self._selection_path())
                self.dirty = True
            self._typing_start = self._base                 # the state before the first keystroke
        if not typing and self._typing_start is not None:
            start, self._typing_start = self._typing_start, None
            if current != start[0]:
                self.undo.append(start)
                del self.undo[:-UNDO_LIMIT]
                self.redo.clear()
                self._base = (current, self._selection_path())
                self.dirty = True
                return
        if current != self._base[0]:
            if typing:
                self._base = (current, self._selection_path())   # folded into the open typing step
                self.dirty = True
                return
            self.undo.append(self._base)
            del self.undo[:-UNDO_LIMIT]
            self.redo.clear()
            self._base = (current, self._selection_path())
            self.dirty = True
        else:
            self._base = (self._base[0], self._selection_path())

    def _restore(self, state):
        data, selection = state
        self.doc = EditorDocument.from_dict(data)
        self.selected = self._resolve_path(selection)
        self.pick = self.drag = self.highlight = None
        self.dirty = True

    def undo_action(self):
        if not self.undo:
            self.say("Nothing to undo.")
            return
        self.redo.append((self.doc.to_dict(), self._selection_path()))
        state = self.undo.pop()
        self._restore(state)
        self._base = (self.doc.to_dict(), self._selection_path())
        self._typing_start = None
        self.say("Undo.")

    def redo_action(self):
        if not self.redo:
            self.say("Nothing to redo.")
            return
        self.undo.append((self.doc.to_dict(), self._selection_path()))
        state = self.redo.pop()
        self._restore(state)
        self._base = (self.doc.to_dict(), self._selection_path())
        self._typing_start = None
        self.say("Redo.")

    # --- file operations -------------------------------------------------
    def save(self):
        if self.path is None:
            self.modal = {"type": "saveas", "name": level_doc.slugify(self.doc.name)}
            return
        self.doc.save(self.path)
        self.dirty = False
        self.say(f"Saved {self.path}")

    def save_as(self, stem):
        path = level_doc.user_level_path(stem, self.directory)
        self.doc.save(path)
        self.path = path
        self.dirty = False
        self.say(f"Saved {path}")

    def open_user_level(self, path):
        self._install(EditorDocument.load(path), path)
        self.say(f"Opened {self.doc.name}.")

    def open_builtin(self, key):
        self._install(EditorDocument.from_spec(levels.LEVELS[key]()), None)
        self.say(f"Opened built-in level '{self.doc.name}' as a copy -- Save As to keep your changes.")

    def guard_unsaved(self, action):
        """Run action now, or after the user confirms discarding changes."""
        if self.dirty:
            self.modal = {"type": "confirm", "text": "You have unsaved changes. Discard them?",
                          "yes": "Discard", "action": action}
        else:
            action()

    def try_play(self):
        problems = self.doc.validate()
        if problems:
            self.modal = {"type": "issues", "problems": problems}
        else:
            self.start_play()

    def start_play(self):
        self.request = ("play", self.doc.to_spec())

    def take_request(self):
        request, self.request = self.request, None
        return request

    def delete_selected(self):
        e = self.selected
        if e is None:
            return
        if isinstance(e, PlayerSpawn):
            self.say("The player start can be moved, but not deleted.")
            return
        name = self.doc.describe(e)
        self.doc.delete(e)
        self.selected = None
        self.active_section = self.highlight = None
        self.say(f"Deleted {name}.")

    # ------------------------------------------------------------ map rendering
    def _draw_level_content(self, surf):
        """The level exactly as the game draws it (initial state)."""
        doc = self.doc
        surf.fill(C.BLACK)
        for room in doc.rooms:
            pygame.draw.rect(surf, C.DARK_GREY, room.rect)
        for wall in doc.walls:
            pygame.draw.rect(surf, C.GREY, wall.rect)
        for obj in doc.objects:
            obj.render(surf, None)
        small = pygame.font.SysFont(None, 18)
        for unit in doc.units:
            self._draw_pawn(surf, unit.x, unit.y, C.UNIT_RADIUS,
                            C.RED if unit.faction == Faction.ENEMY else C.TEAL)
        sp = doc.spawn
        self._draw_pawn(surf, sp.x, sp.y, C.PLAYER_RADIUS, C.BLUE)
        pygame.draw.line(surf, C.BLUE, (sp.x, sp.y), (sp.x + C.PLAYER_RADIUS + 14, sp.y), 2)
        label = small.render("V1", True, C.WHITE)
        surf.blit(label, (sp.x - label.get_width() // 2, sp.y - C.PLAYER_RADIUS - 22))

    @staticmethod
    def _draw_pawn(surf, x, y, radius, color):
        pygame.draw.circle(surf, color, (int(x), int(y)), radius)
        pygame.draw.rect(surf, C.DARK_GREY, (x - radius, y - radius - 10, radius * 2, 5))
        pygame.draw.rect(surf, C.GREEN, (x - radius, y - radius - 10, radius * 2, 5))

    def _draw_map(self, screen):
        pygame.draw.rect(screen, (8, 8, 11), self.r_map)
        self._draw_level_content(self.map_surface)
        w, h = round(LEVEL_W * self.scale), round(LEVEL_H * self.scale)
        scaled = pygame.transform.smoothscale(self.map_surface, (w, h))
        screen.set_clip(self.r_map)
        screen.blit(scaled, (round(self.origin[0]), round(self.origin[1])))
        self._draw_overlays(screen)
        screen.set_clip(None)
        pygame.draw.rect(screen, G.BORDER, self.r_map, width=1)

    # --- overlays ----------------------------------------------------------
    def _draw_overlays(self, screen):
        doc, S = self.doc, self.to_screen
        pygame.draw.rect(screen, (60, 62, 74), self.screen_rect(LEVEL_RECT), width=1)
        if self.snap_on:
            step = 50
            for gx in range(step, LEVEL_W, step):
                pygame.draw.line(screen, (28, 29, 36), S((gx, 0)), S((gx, LEVEL_H)), 1)
            for gy in range(step, LEVEL_H, step):
                pygame.draw.line(screen, (28, 29, 36), S((0, gy)), S((LEVEL_W, gy)), 1)

        small = self.gui.fonts["small"]
        for room in doc.rooms:
            if room.label:
                screen.blit(small.render(room.label, True, (110, 112, 124)),
                            (self.screen_rect(room.rect).x + 4, self.screen_rect(room.rect).y + 3))

        for region in doc.regions:
            self._draw_region(screen, region)
        for extra in doc.extra_spawns:
            self._draw_extra_spawn(screen, extra)

        for obj in doc.objects:
            if getattr(type(obj), "EDITOR_ICON", None):
                self._draw_marker_icon(screen, obj)

        if self.show_overlays:
            for obj in doc.objects:
                if isinstance(obj, Activatable):
                    self._draw_links(screen, obj, faint=True)
            for unit in doc.units:
                self._draw_unit_overlay(screen, unit, faint=True)

        e = self.selected
        if e is not None:
            if isinstance(e, Activatable):
                self._draw_links(screen, e, faint=False)
            if isinstance(e, UnitSpec):
                self._draw_unit_overlay(screen, e, faint=False)
            self._draw_selection(screen, e)
        if self.highlight is not None and self.highlight is not e:
            self._draw_ring(screen, self.highlight, C.WHITE)
        if self.pick and self.pick["owner"] is not None:
            self._draw_ring(screen, self.pick["owner"], G.ACCENT)
        self._draw_placement_preview(screen)
        if self.pick:
            self._draw_pick_banner(screen)

    def _draw_extra_spawn(self, screen, extra):
        """Placeholder for an additional player: editor-only, never drawn in play."""
        cx, cy = self.to_screen((extra.x, extra.y))
        radius = C.PLAYER_RADIUS * self.scale
        color = (120, 160, 225)
        for a in range(0, 360, 40):
            a0, a1 = math.radians(a), math.radians(a + 22)
            pygame.draw.line(screen, color, (cx + math.cos(a0) * radius, cy + math.sin(a0) * radius),
                             (cx + math.cos(a1) * radius, cy + math.sin(a1) * radius), 2)
        text = self.gui.fonts["small"].render(extra.label or "P+", True, color)
        screen.blit(text, (cx - text.get_width() // 2, cy - text.get_height() // 2))

    def _draw_region(self, screen, region):
        r = self.screen_rect(region.rect)
        win = region.kind == "win"
        color = C.GREEN if win else C.RED
        overlay = pygame.Surface(r.size, pygame.SRCALPHA)
        overlay.fill((*color, 46))
        screen.blit(overlay, r.topleft)
        pygame.draw.rect(screen, color, r, width=2)
        text = ("WIN" if win else "LOSS") + (f": {region.label}" if region.label else "")
        label = self.gui.fonts["small"].render(text, True, color)
        screen.blit(label, (r.x + 4, r.bottom - label.get_height() - 3))   # bottom-left, clear of room labels

    def _draw_marker_icon(self, screen, obj):
        r = self.screen_rect(obj.rect)
        color = _activation_color(obj)
        pygame.draw.rect(screen, (30, 31, 38), r, border_radius=6)
        pygame.draw.rect(screen, color, r, width=2, border_radius=6)
        cx, cy, u = r.centerx, r.centery, max(3, r.w // 8)
        icon = type(obj).EDITOR_ICON
        if icon == "message":
            bubble = pygame.Rect(0, 0, u * 5, u * 3)
            bubble.center = (cx, cy - u // 2)
            pygame.draw.rect(screen, color, bubble, border_radius=3)
            pygame.draw.polygon(screen, color, [(cx - u, bubble.bottom - 1), (cx - u * 2, bubble.bottom + u),
                                                (cx, bubble.bottom - 1)])
        elif icon == "freeze":
            for ang in (0, 60, 120):
                dx, dy = math.cos(math.radians(ang)) * u * 2.4, math.sin(math.radians(ang)) * u * 2.4
                pygame.draw.line(screen, color, (cx - dx, cy - dy), (cx + dx, cy + dy), 2)

    def _draw_selection(self, screen, e):
        if _is_point_entity(e):
            cx, cy = self.to_screen((e.x, e.y))
            pygame.draw.circle(screen, G.ACCENT, (cx, cy), _entity_radius(e) * self.scale + 5, 2)
            return
        r = self.screen_rect(e.rect)
        pygame.draw.rect(screen, G.ACCENT, r.inflate(4, 4), width=2)
        if getattr(type(e), "SIZABLE", False):
            for rect in self._handles(e).values():
                pygame.draw.rect(screen, C.WHITE, rect)
                pygame.draw.rect(screen, G.ACCENT, rect, width=1)

    def _draw_ring(self, screen, e, color):
        if _is_point_entity(e):
            cx, cy = self.to_screen((e.x, e.y))
            pygame.draw.circle(screen, color, (cx, cy), _entity_radius(e) * self.scale + 8, 2)
        elif getattr(e, "rect", None) is not None:
            pygame.draw.rect(screen, color, self.screen_rect(e.rect).inflate(12, 12), width=2,
                             border_radius=6)

    # --- link lines ----------------------------------------------------------
    def _links_of(self, obj):
        out = [("prerequisites", p) for p in obj.prerequisites]
        out += [("corequisites", c.other) for c in obj.corequisites]
        out += [("consequents", c.target) for c in obj.consequents]
        return out

    def _draw_links(self, screen, obj, faint):
        if obj.rect is None:
            return
        a = self.to_screen(obj.rect.center)
        for section, other in self._links_of(obj):
            if other.rect is None:
                continue
            active = not faint and (self.active_section == section)
            color = LINK_COLOR[section]
            if faint:
                color = tuple(int(c * 0.45) for c in color)
            b = self.to_screen(other.rect.center)
            width = 3 if active else (2 if not faint else 1)
            if section == "corequisites":
                self._dashed_line(screen, color, a, b, width)
            else:
                pygame.draw.line(screen, color, a, b, width)
                self._arrow_head(screen, color, a, b, width + 4)
            if not faint and self.highlight is other:
                pygame.draw.circle(screen, C.WHITE, (int(b[0]), int(b[1])), 6, 2)

    @staticmethod
    def _arrow_head(screen, color, a, b, size):
        dx, dy = b[0] - a[0], b[1] - a[1]
        dist = math.hypot(dx, dy)
        if dist < 1:
            return
        ux, uy = dx / dist, dy / dist
        tip = (b[0] - ux * 12, b[1] - uy * 12)
        left = (tip[0] - ux * size * 1.6 - uy * size, tip[1] - uy * size * 1.6 + ux * size)
        right = (tip[0] - ux * size * 1.6 + uy * size, tip[1] - uy * size * 1.6 - ux * size)
        pygame.draw.polygon(screen, color, [tip, left, right])

    @staticmethod
    def _dashed_line(screen, color, a, b, width=1, dash=9):
        dx, dy = b[0] - a[0], b[1] - a[1]
        dist = math.hypot(dx, dy)
        if dist < 1:
            return
        ux, uy = dx / dist, dy / dist
        pos = 0.0
        while pos < dist:
            end = min(pos + dash, dist)
            pygame.draw.line(screen, color, (a[0] + ux * pos, a[1] + uy * pos),
                             (a[0] + ux * end, a[1] + uy * end), width)
            pos += dash * 2

    # --- unit overlays (paths, hold distance, specific target) ---------------
    def _path_visible(self, unit):
        return bool(unit.waypoints) and unit.movement_mode in (
            MovementMode.PATH_ONE_WAY, MovementMode.PATH_LOOP,
            MovementMode.PATH_STOP_ON_PROXIMITY, MovementMode.PATH_STOP_TO_SHOOT)

    def _draw_unit_overlay(self, screen, unit, faint):
        color = C.RED if unit.faction == Faction.ENEMY else C.TEAL
        if faint:
            color = tuple(int(c * 0.5) for c in color)
        if self._path_visible(unit):
            pts = [self.to_screen((unit.x, unit.y))] + [self.to_screen(p) for p in unit.waypoints]
            if unit.movement_mode == MovementMode.PATH_LOOP and len(pts) > 2:
                pts.append(pts[1])
            pygame.draw.lines(screen, color, False, pts, 1 if faint else 2)
            for i, p in enumerate(pts[1:len(unit.waypoints) + 1], start=1):
                pygame.draw.circle(screen, color, (int(p[0]), int(p[1])), 7)
                pygame.draw.circle(screen, C.BLACK, (int(p[0]), int(p[1])), 7, 1)
                if not faint:
                    num = self.gui.fonts["small"].render(str(i), True, C.BLACK)
                    screen.blit(num, (p[0] - num.get_width() // 2, p[1] - num.get_height() // 2))
        if not faint:
            if getattr(unit, "target_spec", None) is not None:
                self._dashed_line(screen, (190, 140, 230), self.to_screen((unit.x, unit.y)),
                                  self.to_screen((unit.target_spec.x, unit.target_spec.y)), 2)
            shown = [p.name for p in visible_properties(unit)]
            if "fixed_distance" in shown:
                dist = unit.fixed_distance if unit.fixed_distance is not None else C.DEFAULT_UNIT_FIXED_DISTANCE
                cx, cy = self.to_screen((unit.x, unit.y))
                pygame.draw.circle(screen, (110, 112, 126), (int(cx), int(cy)), max(2, int(dist * self.scale)), 1)

    # --- placement preview / pick banner ---------------------------------------
    def _draw_placement_preview(self, screen):
        if self.tool is None or not self.r_map.collidepoint(self.gui.mouse_pos):
            return
        entry = self.tool
        cur = self.snap_pt(self.to_level(self.gui.mouse_pos))
        if self.drag and self.drag["kind"] == "place" and entry.placement == "rect":
            rect = self._drag_rect(self.drag["start"], self.drag["cur"])
            if rect.w < 8 and rect.h < 8:
                rect = self._default_rect(entry, cur)
        elif entry.placement == "rect" or entry.cls in (UnitSpec, PlayerSpawn):
            rect = self._default_rect(entry, cur) if entry.placement == "rect" else \
                pygame.Rect(cur[0] - 12, cur[1] - 12, 24, 24)
        else:
            rect = self._default_rect(entry, cur)
        r = self.screen_rect(rect)
        pygame.draw.rect(screen, entry.color, r, width=2)
        label = self.gui.fonts["small"].render(entry.name, True, entry.color)
        screen.blit(label, (r.x, r.y - 16))

    def _draw_pick_banner(self, screen):
        texts = {
            "prerequisites": "Click a logic object to make it a PREREQUISITE",
            "corequisites": "Click a logic object to link as a COREQUISITE",
            "consequents": "Click a logic object to make it a CONSEQUENT",
            "unit_ref": "Click an NPC to target",
            "waypoints": "Click the map to add waypoints (right-click one to delete it)",
        }
        msg = texts.get(self.pick["mode"], "Click a target") + "   --   Esc to finish"
        font = self.gui.fonts["body"]
        surf = font.render(msg, True, C.WHITE)
        box = pygame.Rect(0, 0, surf.get_width() + 24, 30)
        box.midtop = (self.r_map.centerx, self.r_map.y + 8)
        pygame.draw.rect(screen, (20, 40, 80), box, border_radius=6)
        pygame.draw.rect(screen, G.ACCENT, box, width=2, border_radius=6)
        screen.blit(surf, (box.x + 12, box.y + 6))

    # ------------------------------------------------------------ geometry / hit testing
    def _handles(self, e):
        """Resize handles for a sizable entity. Only those that can't
        swallow the object's own body are offered: on a thin wall or door
        the side handles would sit on top of its center and turn every
        "move" drag into a resize, so they appear only once there's room."""
        r, s = self.screen_rect(e.rect), 9
        pts = {}
        if r.w < 20 and r.h < 20:
            pts["se"] = r.bottomright
        else:
            pts.update({"nw": r.topleft, "ne": r.topright, "sw": r.bottomleft, "se": r.bottomright})
            if r.h >= 24:
                pts["n"], pts["s"] = r.midtop, r.midbottom
            if r.w >= 24:
                pts["w"], pts["e"] = r.midleft, r.midright
        return {name: pygame.Rect(p[0] - s // 2, p[1] - s // 2, s, s) for name, p in pts.items()}

    def _handle_at(self, pos):
        e = self.selected
        if e is None or _is_point_entity(e) or not getattr(type(e), "SIZABLE", False):
            return None
        for name, rect in self._handles(e).items():
            if rect.inflate(4, 4).collidepoint(pos):
                return name
        return None

    @staticmethod
    def _drag_rect(a, b):
        x0, x1 = sorted((a[0], b[0]))
        y0, y1 = sorted((a[1], b[1]))
        return pygame.Rect(x0, y0, x1 - x0, y1 - y0)

    @staticmethod
    def _default_rect(entry, center):
        w, h = entry.default_size
        rect = pygame.Rect(0, 0, w, h)
        rect.center = (round(center[0]), round(center[1]))
        rect.clamp_ip(LEVEL_RECT)
        return rect

    def _hits(self, e, p, tol):
        if _is_point_entity(e):
            return math.hypot(p[0] - e.x, p[1] - e.y) <= _entity_radius(e) + tol
        rect = getattr(e, "rect", None)
        return rect is not None and rect.inflate(2 * tol, 2 * tol).collidepoint(p)

    def entity_at(self, p):
        """Topmost entity under a level-space point (stack: start, units,
        objects, regions, walls, rooms)."""
        doc, tol = self.doc, 4 / self.scale
        stack = ([doc.spawn] + doc.extra_spawns[::-1] + doc.units[::-1] + doc.objects[::-1]
                 + doc.regions[::-1] + doc.walls[::-1] + doc.rooms[::-1])
        for e in stack:
            if self._hits(e, p, tol):
                return e
        return None

    def logic_object_at(self, p):
        tol = 4 / self.scale
        for obj in reversed(self.doc.objects):
            if isinstance(obj, Activatable) and self._hits(obj, p, tol):
                return obj
        return None

    def _waypoint_at(self, pos):
        unit = self.selected
        if not isinstance(unit, UnitSpec):
            return None
        for i, wp in enumerate(unit.waypoints):
            sx, sy = self.to_screen(wp)
            if math.hypot(pos[0] - sx, pos[1] - sy) <= 10:
                return i
        return None

    @staticmethod
    def _geometry(e):
        return (e.x, e.y) if _is_point_entity(e) else e.rect.copy()

    def select(self, entity):
        self.selected = entity
        self.active_section = None
        self.highlight = None
        if "props" in self.scroll:
            self.scroll["props"]["y"] = 0

    # ------------------------------------------------------------ map interaction
    def _handle_map_events(self):
        g = self.gui
        self.cursor_level = self.to_level(g.mouse_pos)
        for ev in list(g.events):
            if ev.type == pygame.MOUSEMOTION:
                self._map_motion(ev.pos)
            elif ev.type == pygame.MOUSEBUTTONDOWN and self.r_map.collidepoint(ev.pos):
                if ev.button in (1, 3):
                    g.events.remove(ev)
                    (self._map_down if ev.button == 1 else self._map_right_click)(ev.pos)
            elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                g.events.remove(ev)
                self._map_up(ev.pos)

    def _map_down(self, pos):
        raw = self.to_level(pos)
        if self.pick:
            self._pick_click(raw)
            return
        if self.tool is not None:
            snapped = self.snap_pt(raw)
            self.drag = {"kind": "place", "start": snapped, "cur": snapped}
            return
        if self.selected is not None:
            handle = self._handle_at(pos)
            if handle:
                self.drag = {"kind": "resize", "handle": handle, "entity": self.selected,
                             "orig": self.selected.rect.copy()}
                return
            waypoint = self._waypoint_at(pos)
            if waypoint is not None:
                self.drag = {"kind": "waypoint", "entity": self.selected, "index": waypoint}
                return
        target = self.entity_at(raw)
        if target is not self.selected:
            self.select(target)
        if target is not None:
            self.drag = {"kind": "move", "entity": target, "start": raw,
                         "orig": self._geometry(target), "moved": False}

    def _map_motion(self, pos):
        d = self.drag
        if not d:
            return
        raw = self.to_level(pos)
        kind = d["kind"]
        if kind == "place":
            d["cur"] = self.snap_pt(raw)
        elif kind == "move":
            e = d["entity"]
            dx, dy = raw[0] - d["start"][0], raw[1] - d["start"][1]
            if not d["moved"] and math.hypot(dx, dy) * self.scale < 3:
                return
            d["moved"] = True
            if _is_point_entity(e):
                ox, oy = d["orig"]
                e.x = min(max(self.snap(ox + dx), 0), LEVEL_W)
                e.y = min(max(self.snap(oy + dy), 0), LEVEL_H)
            else:
                orig = d["orig"]
                rect = orig.copy()
                rect.topleft = (self.snap(orig.x + dx), self.snap(orig.y + dy))
                rect.clamp_ip(LEVEL_RECT)
                e.rect.topleft = rect.topleft
        elif kind == "resize":
            h, orig = d["handle"], d["orig"]
            mx, my = self.snap_pt(raw)
            left, top, right, bottom = orig.left, orig.top, orig.right, orig.bottom
            if "w" in h:
                left = min(mx, right - MIN_SIZE)
            if "e" in h:
                right = max(mx, left + MIN_SIZE)
            if "n" in h:
                top = min(my, bottom - MIN_SIZE)
            if "s" in h:
                bottom = max(my, top + MIN_SIZE)
            left, top = max(0, left), max(0, top)
            right, bottom = min(LEVEL_W, right), min(LEVEL_H, bottom)
            d["entity"].rect.update(left, top, right - left, bottom - top)
            notify_changed(d["entity"])
        elif kind == "waypoint":
            x, y = self.snap_pt(raw)
            d["entity"].waypoints[d["index"]] = (min(max(x, 0), LEVEL_W), min(max(y, 0), LEVEL_H))

    def _map_up(self, pos):
        d, self.drag = self.drag, None
        if d and d["kind"] == "place":
            self._finish_place(d)

    def _make_entity(self, entry, rect, center):
        cls = entry.cls
        if cls in (UnitSpec, ExtraPlayerSpawn):
            entity = cls(center[0], center[1])
        else:
            entity = cls.editor_create(rect)
        for name, value in entry.preset.items():
            setattr(entity, name, value)
        notify_changed(entity)
        return entity

    def _finish_place(self, d):
        entry, start, cur = self.tool, d["start"], d["cur"]
        if entry is None:
            return
        if entry.cls is PlayerSpawn:
            self.doc.spawn.x = min(max(cur[0], 0), LEVEL_W)
            self.doc.spawn.y = min(max(cur[1], 0), LEVEL_H)
            self.select(self.doc.spawn)
            self.say("Moved the player start.")
            return
        if entry.placement == "rect":
            rect = self._drag_rect(start, cur)
            if max(rect.w, rect.h) < 8:
                rect = self._default_rect(entry, cur)
            else:
                # a drag along one axis draws a thin bar: give it the usual thickness
                if rect.w < MIN_SIZE:
                    rect.w = 20
                if rect.h < MIN_SIZE:
                    rect.h = 20
                rect.clamp_ip(LEVEL_RECT)
        else:
            rect = self._default_rect(entry, cur)
        entity = self._make_entity(entry, rect, cur)
        if isinstance(entity, ExtraPlayerSpawn):
            entity.label = f"Player {len(self.doc.extra_spawns) + 2}"
        self.doc.add(entity)
        self.select(entity)
        self.say(f"Placed {self.doc.describe(entity)}. Pick the pointer tool (Esc) to edit or move it.")

    def _pick_click(self, raw):
        pick = self.pick
        mode, owner = pick["mode"], pick["owner"]
        tol = 4 / self.scale
        if mode == "waypoints":
            x, y = self.snap_pt(raw)
            owner.waypoints.append((min(max(x, 0), LEVEL_W), min(max(y, 0), LEVEL_H)))
            self.gui.changed = True
            return
        if mode == "unit_ref":
            for unit in reversed(self.doc.units):
                if unit.faction == Faction.NPC and unit is not owner and self._hits(unit, raw, tol):
                    owner.target_spec = unit
                    self.pick = None
                    self.gui.changed = True
                    self.say(f"Targeting {self.doc.describe(unit)}.")
                    return
            self.say("Click an NPC (Esc to cancel).")
            return
        target = self.logic_object_at(raw)
        if target is None:
            self.say("Click a logic object (Esc to cancel).")
            return
        if mode == "prerequisites":
            ok = self.doc.add_prerequisite(owner, target)
        elif mode == "corequisites":
            ok = self.doc.add_corequisite(owner, target, 0.0)
        else:
            ok = self.doc.add_consequent(owner, target)
        if ok:
            self.active_section, self.highlight = mode, target
            self.say(f"Linked {self.doc.describe(owner)} -> {self.doc.describe(target)}.")
        else:
            self.say("Already linked (or an object can't link to itself).")
        self.pick = None
        self.gui.changed = True

    def _map_right_click(self, pos):
        waypoint = self._waypoint_at(pos)
        if waypoint is not None:
            del self.selected.waypoints[waypoint]
            self.gui.changed = True
            return
        self._cancel_modes()

    def _cancel_modes(self):
        if self.pick:
            self.pick = None
            self.say("Done.")
        elif self.tool is not None:
            self.tool = None
            self.say("Pointer tool.")
        elif self.selected is not None:
            self.select(None)

    # ------------------------------------------------------------ keyboard
    def _handle_keys(self):
        g = self.gui
        if g.text_focused:
            return
        arrows = {pygame.K_LEFT: (-1, 0), pygame.K_RIGHT: (1, 0), pygame.K_UP: (0, -1), pygame.K_DOWN: (0, 1)}
        for ev in list(g.events):
            if ev.type != pygame.KEYDOWN:
                continue
            mods = getattr(ev, "mod", 0)
            ctrl = bool(mods & (pygame.KMOD_CTRL | pygame.KMOD_META))
            shift = bool(mods & pygame.KMOD_SHIFT)
            handled = True
            if ev.key == pygame.K_ESCAPE:
                self._cancel_modes()
            elif ev.key in (pygame.K_DELETE, pygame.K_BACKSPACE):
                self.delete_selected()
            elif ctrl and ev.key == pygame.K_z:
                self.redo_action() if shift else self.undo_action()
            elif ctrl and ev.key == pygame.K_y:
                self.redo_action()
            elif ctrl and ev.key == pygame.K_s:
                self.save()
            elif not ctrl and ev.key == pygame.K_g:
                self.snap_on = not self.snap_on
                self.say(f"Snap to grid {'on' if self.snap_on else 'off'}.")
            elif ev.key in arrows and self.selected is not None:
                self._nudge(*arrows[ev.key])
            else:
                handled = False
            if handled:
                g.events.remove(ev)

    def _nudge(self, dx, dy):
        step = self.grid if self.snap_on else 1
        e = self.selected
        if _is_point_entity(e):
            e.x = min(max(e.x + dx * step, 0), LEVEL_W)
            e.y = min(max(e.y + dy * step, 0), LEVEL_H)
        else:
            e.rect.move_ip(dx * step, dy * step)
            e.rect.clamp_ip(LEVEL_RECT)


_IGNORE = object()


class _PanelsMixin:
    """Row layout, scrolling, the schema-driven property widgets, and the
    four panels. (A mixin only to keep this file readable.)"""

    def _toggle_pick(self, already_picking, mode, owner):
        """Start (or cancel) a click-the-map pick. Picking is a different
        mode from placing, so it hands the mouse back to the pointer."""
        self.pick = None if already_picking else {"mode": mode, "owner": owner}
        if self.pick is not None:
            self.tool = None

    # --- row layout ----------------------------------------------------------
    def _ctx(self, x, y, w, label_w=112):
        self._cx, self._cy, self._cw, self._lw, self._indent = x, y, w, label_w, 0

    def _row(self, h=26, gap=4):
        r = pygame.Rect(self._cx + self._indent, self._cy, self._cw - self._indent, h)
        self._cy += h + gap
        return r

    def _split(self, r):
        lw = self._lw - self._indent
        return pygame.Rect(r.x, r.y, lw, r.h), pygame.Rect(r.x + lw, r.y, r.w - lw, r.h)

    def _scroll_begin(self, key, area):
        st = self.scroll.setdefault(key, {"y": 0, "content": 0})
        delta = self.gui.wheel_delta(area)
        limit = max(0, st["content"] - area.h)
        st["y"] = max(0, min(limit, st["y"] - delta * 40))
        self.gui.push_clip(area)
        return st

    def _scroll_end(self, st, area, bottom):
        st["content"] = bottom - (area.y - st["y"]) + 8
        self.gui.pop_clip()
        if st["content"] > area.h:
            bar_h = max(24, area.h * area.h / st["content"])
            bar_y = area.y + (area.h - bar_h) * (st["y"] / max(1, st["content"] - area.h))
            pygame.draw.rect(self.gui.screen, (64, 66, 82), (area.right - 6, bar_y, 4, bar_h),
                             border_radius=2)

    # --- generic, schema-driven property widgets ----------------------------------
    @staticmethod
    def _fmt(value, kind):
        if kind == "int":
            return str(int(value))
        if kind == "float":
            return f"{value:g}"
        return str(value)

    @staticmethod
    def _parse(text, prop):
        if prop.kind == "str":
            return text
        t = text.strip()
        if t == "":
            return None if prop.optional else _IGNORE
        try:
            v = float(t)
        except ValueError:
            return _IGNORE
        if prop.min is not None:
            v = max(prop.min, v)
        if prop.max is not None:
            v = min(prop.max, v)
        return int(round(v)) if prop.kind == "int" else v

    def _prop_rows(self, entity, prop):
        g, kind = self.gui, prop.kind
        value = getattr(entity, prop.name)
        key = f"{id(entity)}:{prop.name}"
        if kind in ("int", "float", "str"):
            lab, fld = self._split(self._row())
            g.label(lab, prop.label, G.DIM)
            if g.hovering(lab) and prop.help:
                g.hover_tip = prop.help
            text = "" if value is None else self._fmt(value, kind)
            new = g.text_field(key, fld, text, placeholder="default" if prop.optional else "",
                               numeric=(kind != "str"))
            if new is not None:
                parsed = self._parse(new, prop)
                if parsed is not _IGNORE:
                    set_property(entity, prop, parsed)
        elif kind == "bool":
            new = g.checkbox(self._row(), prop.label, bool(value), prop.help)
            if new is not None:
                set_property(entity, prop, new)
        elif kind in ("enum", "choice"):
            lab, fld = self._split(self._row())
            g.label(lab, prop.label, G.DIM)
            options = [(v, prop.label_for(v)) for v in prop.choice_list(entity)]
            new = g.dropdown(key, fld, prop.label_for(value), options, prop.help)
            if new is not None:
                set_property(entity, prop, new)
        elif kind == "tristate":
            # None = "follow the level's setting"; True/False force it. The dropdown deals in
            # strings so that "no choice yet" (None) can't be confused with the value None.
            lab, fld = self._split(self._row())
            g.label(lab, prop.label, G.DIM)
            if g.hovering(lab) and prop.help:
                g.hover_tip = prop.help
            names = {None: "default", True: "on", False: "off"}
            options = [(names[v], prop.label_for(v)) for v in (None, True, False)]
            new = g.dropdown(key, fld, prop.label_for(value), options, prop.help)
            if new is not None:
                set_property(entity, prop, {"default": None, "on": True, "off": False}[new])
        elif kind == "color_index":
            g.label(self._row(20, 0), prop.label, G.DIM)
            r = self._row(30)
            size = min(30, (r.w - 28) // 8)
            for i, color in enumerate(C.INGREDIENT_COLORS):
                cell = pygame.Rect(r.x + i * (size + 4), r.y, size, r.h)
                if g.swatch(cell, color, i, selected=(value == i), tip=f"Color {i}"):
                    set_property(entity, prop, i)
        elif kind == "recipe":
            self._recipe_rows(entity, prop, dict(value))
        elif kind == "points":
            self._points_rows(entity, prop, list(value))
        elif kind == "weapons":
            self._weapon_rows(entity, prop, value)
        elif kind == "unit_ref":
            self._unit_ref_rows(entity, prop, value)
        elif kind == "flags":
            g.label(self._row(20, 0), prop.label, G.DIM)
            current = list(value)
            for choice in prop.choice_list(entity):
                new = g.checkbox(self._row(24, 2), pretty(choice), choice in current, prop.help)
                if new is not None:
                    current = [c for c in current if c != choice] + ([choice] if new else [])
                    set_property(entity, prop, current)

    def _recipe_rows(self, entity, prop, recipe):
        g = self.gui
        g.label(self._row(20, 0), prop.label + "  (ingredients needed on the pad)", G.DIM)
        changed = False
        for row_i in range(4):
            r = self._row(26, 2)
            for col in range(2):
                idx = row_i + col * 4
                x0 = r.x + col * (r.w // 2)
                g.swatch(pygame.Rect(x0, r.y + 1, 24, 24), C.INGREDIENT_COLORS[idx], idx)
                count = recipe.get(idx, 0)
                if g.button(pygame.Rect(x0 + 30, r.y + 1, 24, 24), "-"):
                    count, changed = max(0, count - 1), True
                g.label(pygame.Rect(x0 + 56, r.y, 26, r.h), str(count), align="center")
                if g.button(pygame.Rect(x0 + 84, r.y + 1, 24, 24), "+"):
                    count, changed = min(9, count + 1), True
                recipe[idx] = count
        if changed:
            set_property(entity, prop, {k: v for k, v in recipe.items() if v > 0})

    def _points_rows(self, entity, prop, points):
        g = self.gui
        g.label(self._row(20, 0), f"{prop.label} ({len(points)})", G.DIM)
        r = self._row()
        picking = bool(self.pick and self.pick["mode"] == "waypoints" and self.pick["owner"] is entity)
        half = r.w // 2 - 3
        if g.button(pygame.Rect(r.x, r.y, half, r.h), "Done adding" if picking else "Add on map",
                    active=picking, tip="Click the map to add waypoints in order; drag one to move it"):
            self._toggle_pick(picking, "waypoints", entity)
        if g.button(pygame.Rect(r.x + half + 6, r.y, half, r.h), "Clear all", enabled=bool(points)):
            set_property(entity, prop, [])
        delete = None
        for i, (x, y) in enumerate(points):
            row = self._row(22, 2)
            g.label(pygame.Rect(row.x, row.y, row.w - 30, row.h), f"{i + 1}:  ({x:g}, {y:g})")
            if g.button(pygame.Rect(row.right - 24, row.y, 24, row.h), "x", color=G.DANGER, tip="Delete waypoint"):
                delete = i
        if delete is not None:
            set_property(entity, prop, points[:delete] + points[delete + 1:])

    def _weapon_rows(self, entity, prop, weapons):
        g = self.gui
        g.label(self._row(20, 0), f"{prop.label} ({len(weapons)})", G.DIM)
        remove = None
        for i, weapon in enumerate(weapons):
            r = self._row(24, 2)
            g.separator(pygame.Rect(r.x, r.y, r.w - 76, r.h), f"Weapon {i + 1}")
            if g.button(pygame.Rect(r.right - 70, r.y, 70, r.h), "Remove", color=G.DANGER):
                remove = i
            self._indent += 10
            for wp in visible_properties(weapon):
                self._prop_rows(weapon, wp)
            self._indent -= 10
        if remove is not None:
            weapons.pop(remove)
            notify_changed(entity)
            g.changed = True
        added = g.dropdown(f"{id(entity)}:add_weapon", self._row(), "+ Add weapon...",
                           [(t, get_weapon(t).label) for t in weapon_names() if not (prop.item and t == "pistol")],
                           tip="Adding a weapon gives it its own ammo, damage and fire-rate settings")
        if added is not None:
            item_cls = prop.item or WeaponSpec
            weapons.append(item_cls(added, get_weapon(added).default_ammo) if prop.item else item_cls(added))
            notify_changed(entity)
            g.changed = True

    def _unit_ref_rows(self, entity, prop, target):
        g = self.gui
        lab, fld = self._split(self._row())
        g.label(lab, prop.label, G.DIM)
        g.label(fld, self.doc.describe(target) if target is not None else "(none picked)",
                G.TEXT)
        r = self._row()
        picking = bool(self.pick and self.pick["mode"] == "unit_ref" and self.pick["owner"] is entity)
        half = r.w // 2 - 3
        if g.button(pygame.Rect(r.x, r.y, half, r.h), "Cancel pick" if picking else "Pick on map",
                    active=picking, tip="Then click the NPC to target"):
            self._toggle_pick(picking, "unit_ref", entity)
        if g.button(pygame.Rect(r.x + half + 6, r.y, half, r.h), "Clear", enabled=target is not None):
            set_property(entity, prop, None)

    # --- logic-object link sections -------------------------------------------------
    def _link_sections(self, obj):
        g, doc = self.gui, self.doc
        self._row(6, 0)
        for key, title, color in LINK_SECTIONS:
            entries = list(self._links_of(obj))
            entries = [other for section, other in entries if section == key]
            active = self.active_section == key
            r = self._row(26, 2)
            pygame.draw.rect(g.screen, color, (r.x, r.y + 4, 4, r.h - 8))
            if g.button(pygame.Rect(r.x + 8, r.y, r.w - 8, r.h), f"{title} ({len(entries)})", active=active,
                        tip="Select to draw these links on the map"):
                self.active_section = None if active else key
                self.highlight = None
            drop = None
            for other in entries:
                row = self._row(26, 2)
                name = doc.describe(other)
                right = row.right
                if g.button(pygame.Rect(right - 24, row.y, 24, row.h), "x", color=G.DANGER, tip="Remove this link"):
                    drop = other
                right -= 28
                if key == "corequisites":
                    coreq = next(c for c in obj.corequisites if c.other is other)
                    window = doc.corequisite_window(coreq)
                    new = g.text_field(f"{id(obj)}:cw:{id(other)}", pygame.Rect(right - 52, row.y, 52, row.h),
                                       f"{window:g}", numeric=True)
                    g.label(pygame.Rect(right - 100, row.y, 46, row.h), "window", G.DIM, "small", "right")
                    if g.hovering(pygame.Rect(right - 100, row.y, 100, row.h)):
                        g.hover_tip = "Seconds both must activate within. 0 = just both active at once."
                    right -= 106
                    if new is not None:
                        try:
                            doc.set_corequisite_window(obj, other, max(0.0, float(new)))
                        except ValueError:
                            pass
                elif key == "consequents":
                    cons = next(c for c in obj.consequents if c.target is other)
                    one_shot = cons.mode == ConsequentMode.ONE_SHOT
                    if g.button(pygame.Rect(right - 84, row.y, 84, row.h), "one-shot" if one_shot else "continuous",
                                tip="One-shot: stays on once triggered. Continuous: turns off when requisites stop being met."):
                        doc.set_consequent_mode(obj, other, ConsequentMode.CONTINUOUS if one_shot
                                                else ConsequentMode.ONE_SHOT)
                        g.changed = True
                    right -= 90
                lit = self.highlight is other
                if g.button(pygame.Rect(row.x + 8, row.y, max(40, right - row.x - 12), row.h), name, active=lit,
                            tip="Click to highlight it on the map"):
                    self.highlight = None if lit else other
                    self.active_section = key
            if drop is not None:
                if key == "prerequisites":
                    doc.remove_prerequisite(obj, drop)
                elif key == "corequisites":
                    doc.remove_corequisite(obj, drop)
                else:
                    doc.remove_consequent(obj, drop)
                if self.highlight is drop:
                    self.highlight = None
                g.changed = True
            r = self._row(26, 8)
            picking = bool(self.pick and self.pick["mode"] == key and self.pick["owner"] is obj)
            label = {"prerequisites": "+ Add prerequisite", "corequisites": "+ Add corequisite",
                     "consequents": "+ Add consequent"}[key]
            if g.button(pygame.Rect(r.x + 8, r.y, r.w - 8, r.h), "Click an object... (Esc)" if picking else label,
                        active=picking,
                        tip={"prerequisites": "Must all be active before this can activate",
                             "corequisites": "Must be active together with this (linked both ways)",
                             "consequents": "Activated when this (and its corequisites) is satisfied"}[key]):
                self._toggle_pick(picking, key, obj)
                self.active_section = key

    # --- panels ---------------------------------------------------------------------------
    def _draw_properties(self, screen):
        g, rect, e = self.gui, self.r_props, self.selected
        pygame.draw.rect(screen, G.BG_PANEL, rect)
        pygame.draw.line(screen, G.BORDER, rect.topleft, rect.bottomleft)
        title = self.doc.describe(e) if e is not None else "Properties"
        g.label(pygame.Rect(rect.x + 8, rect.y + 4, rect.w - 100, 28), title, G.TEXT, "header")
        if e is not None and not isinstance(e, PlayerSpawn):
            if g.button(pygame.Rect(rect.right - 84, rect.y + 6, 76, 24), "Delete", color=G.DANGER,
                        tip="Delete this object (Del)"):
                self.delete_selected()
                e = None
        area = pygame.Rect(rect.x, rect.y + 38, rect.w, rect.h - 38)
        st = self._scroll_begin("props", area)
        self._ctx(area.x + 10, area.y + 4 - st["y"], area.w - 28)
        if e is None:
            self._summary_rows()
        else:
            for prop in visible_properties(e):
                self._prop_rows(e, prop)
            if isinstance(e, ExtraPlayerSpawn):
                self.gui.wrapped(self._row(60), "Placeholder: this marks where an additional player will "
                                 "start once multiplayer exists. It is saved with the level but has no "
                                 "effect in play yet.", G.DIM, "small")
            if isinstance(e, Activatable):
                self._link_sections(e)
        self._scroll_end(st, area, self._cy)

    def _summary_rows(self):
        g, doc = self.gui, self.doc
        r = self._row(80)
        g.wrapped(r, "Nothing selected. Pick the Pointer tool and click an object to edit it, or choose "
                     "something from the palette and click (or drag) on the map to place it. "
                     "The properties of the last thing you place show up here.", G.DIM, "small")
        self._row(6, 0)
        g.label(self._row(22), "This level", G.TEXT)
        for text in (f"{len(doc.rooms)} rooms, {len(doc.walls)} walls",
                     f"{len(doc.objects)} objects, {len(doc.regions)} win/loss regions",
                     f"{sum(1 for u in doc.units if u.faction == Faction.ENEMY)} enemies, "
                     f"{sum(1 for u in doc.units if u.faction == Faction.NPC)} NPCs"):
            g.label(self._row(20, 0), text, G.DIM, "small")
        problems = doc.validate()
        self._row(6, 0)
        if problems:
            g.label(self._row(22), f"{len(problems)} issue(s):", C.ORANGE)
            for p in problems:
                r = self._row(34, 2)
                g.wrapped(r, "- " + p, C.ORANGE, "small")
        else:
            g.label(self._row(22), "No issues found.", C.GREEN)

    _GLYPH_KINDS = {Terminal: "terminal", Door: "door", KillGate: "killgate",
                    MixingPad: "mixing_pad", Target: "target", Platform: "platform"}

    def _draw_palette_icon(self, screen, entry, box):
        """A palette entry's little picture: the same glyph the object has in
        play and in the legend (weapons get their own colored disc)."""
        kind = self._GLYPH_KINDS.get(entry.cls)
        if kind:
            draw_glyph(kind, screen, box, "enabled")
        elif entry.preset.get("kind") in WEAPONS:
            pygame.draw.circle(screen, entry.color, box.center, 8)
            pygame.draw.circle(screen, C.BLACK, box.center, 8, width=1)
        else:
            pygame.draw.rect(screen, entry.color, box, border_radius=3)

    def _draw_palette(self, screen):
        g, rect = self.gui, self.r_palette
        pygame.draw.rect(screen, G.BG_PANEL, rect)
        pygame.draw.line(screen, G.BORDER, rect.topright, rect.bottomright)
        st = self._scroll_begin("palette", rect)
        y = rect.y + 6 - st["y"]
        r = pygame.Rect(rect.x + 8, y, rect.w - 22, 28)
        if g.button(r, "Pointer  (select / move)", active=self.tool is None, key="palette:pointer",
                    tip="Select, move, resize or delete placed objects. (Esc)"):
            self.tool, self.pick = None, None
        y += 34
        last = None
        for entry in PALETTE:
            if entry.category != last:
                last = entry.category
                g.label(pygame.Rect(rect.x + 8, y, rect.w - 16, 16), entry.category.upper(), G.DIM, "small")
                y += 17
            r = pygame.Rect(rect.x + 8, y, rect.w - 22, 22)
            active = self.tool is entry
            how = "Click-drag on the map to place" if entry.placement == "rect" else "Click the map to place"
            if g.button(r, "", active=active, tip=f"{entry.name}: {how}", key=f"palette:{entry.name}"):
                self.tool, self.pick = entry, None
            self._draw_palette_icon(screen, entry, pygame.Rect(r.x + 3, r.y, 22, 22))
            g.label(pygame.Rect(r.x + 26, r.y, r.w - 28, r.h), entry.name)
            y += 24
        self._scroll_end(st, rect, y)

    def _draw_topbar(self, screen):
        g = self.gui
        pygame.draw.rect(screen, (20, 21, 27), self.r_top)
        pygame.draw.line(screen, G.BORDER, self.r_top.bottomleft, self.r_top.bottomright)
        x, y, h = 8, 8, 30

        def btn(label, w, **kw):
            nonlocal x
            r = pygame.Rect(x, y, w, h)
            x += w + 6
            return g.button(r, label, **kw)

        if btn("New", 48, tip="Start a new level"):
            self.guard_unsaved(self.new_document)
        if btn("Open", 54, tip="Open a saved or built-in level"):
            self.guard_unsaved(lambda: setattr(self, "modal", {"type": "open"}))
        if btn("Save", 52, tip="Save to your levels (Ctrl+S)"):
            self.save()
        if btn("Save As", 68, tip="Save under a new name"):
            self.modal = {"type": "saveas", "name": level_doc.slugify(self.doc.name)}
        if btn("Import", 62, tip="Load a level file from anywhere on disk"):
            self.modal = {"type": "import", "path": ""}
        if btn("Export", 62, tip="Write this level to a .json file you can share"):
            self.modal = {"type": "export", "path": level_doc.default_export_path(self.doc, self.export_dir)}
        x += 8
        if btn("Undo", 52, enabled=bool(self.undo), tip="Undo (Ctrl+Z)"):
            self.undo_action()
        if btn("Redo", 52, enabled=bool(self.redo), tip="Redo (Ctrl+Y)"):
            self.redo_action()
        x += 8
        if btn("Level Info", 88, tip="Name, description, start message, win and loss conditions"):
            self.modal = {"type": "meta"}
        if btn(f"Snap: {'on' if self.snap_on else 'off'}", 78, active=self.snap_on, tip="Snap to grid (G)"):
            self.snap_on = not self.snap_on
        if btn(f"Links: {'all' if self.show_overlays else 'selected'}", 116, active=self.show_overlays,
               tip="Show every link and movement path, or only the selected object's"):
            self.show_overlays = not self.show_overlays
        right = self.r_top.right - 8
        exit_r = pygame.Rect(right - 60, y, 60, h)
        play_r = pygame.Rect(exit_r.x - 116, y, 110, h)
        if g.button(exit_r, "Exit", tip="Back to the title screen"):
            self.guard_unsaved(lambda: setattr(self, "request", ("exit",)))
        if g.button(play_r, "> Test Play", color=(38, 104, 60), tip="Play this level; Esc returns here"):
            self.try_play()
        g.label(pygame.Rect(x + 8, y, play_r.x - x - 16, h), self.title(), G.TEXT, "header")

    def _draw_status(self, screen):
        g = self.gui
        pygame.draw.rect(screen, (20, 21, 27), self.r_status)
        pygame.draw.line(screen, G.BORDER, self.r_status.topleft, self.r_status.topright)
        if pygame.time.get_ticks() < self.status_until:
            msg, color = self.status_msg, G.TEXT
        elif g.hover_tip:
            msg, color = g.hover_tip, G.TEXT
        elif self.pick:
            msg, color = "Linking... click the target on the map. Esc to cancel.", G.TEXT
        elif self.tool is not None:
            how = "drag" if self.tool.placement == "rect" else "click"
            msg, color = f"Placing {self.tool.name}: {how} on the map. Right-click or Esc for the pointer.", G.DIM
        else:
            msg, color = ("Click to select - drag to move - handles to resize - Del deletes - "
                          "Ctrl+Z undoes - arrow keys nudge"), G.DIM
        g.label(pygame.Rect(8, self.r_status.y, self.r_status.w - 230, self.r_status.h), msg, color, "small")
        cx, cy = self.cursor_level
        inside = 0 <= cx <= LEVEL_W and 0 <= cy <= LEVEL_H
        pos = f"x {int(cx)}  y {int(cy)}" if inside else ""
        g.label(pygame.Rect(self.r_status.right - 220, self.r_status.y, 212, self.r_status.h),
                f"{pos}   zoom {self.scale:.2f}", G.DIM, "small", "right")


class _ModalsMixin:
    """Modal dialogs: level info, open, save as, import, export, issues
    before a test play, and confirmations."""

    def _modal_box(self, screen, w, h, title):
        dim = pygame.Surface(screen.get_size(), pygame.SRCALPHA)
        dim.fill((0, 0, 0, 175))
        screen.blit(dim, (0, 0))
        box = pygame.Rect(0, 0, w, h)
        box.center = screen.get_rect().center
        pygame.draw.rect(screen, G.BG_PANEL, box, border_radius=10)
        pygame.draw.rect(screen, G.ACCENT, box, width=2, border_radius=10)
        self.gui.label(pygame.Rect(box.x + 14, box.y + 8, box.w - 28, 34), title, G.TEXT, "header")
        return box

    def _modal_tip(self, box):
        g = self.gui
        if g.hover_tip:
            g.wrapped(pygame.Rect(box.x + 22, box.bottom - 60, box.w - 250, 44), g.hover_tip, G.DIM, "small")

    def _escape_pressed(self):
        g = self.gui
        if g.text_focused:
            return False
        for ev in list(g.events):
            if ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE:
                g.events.remove(ev)
                return True
        return False

    def _close_modal(self):
        self.modal = None

    def _draw_modal(self, screen):
        m = self.modal
        handler = getattr(self, f"_modal_{m['type']}")
        handler(screen, m)
        if self.modal is m and self._escape_pressed():
            self.modal = None

    def _focus_once(self, m, key, text):
        if not m.get("focused"):
            self.gui.focus, self.gui.edit_text = key, text
            m["focused"] = True

    def _enter_pressed(self):
        return any(ev.type == pygame.KEYDOWN and ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER)
                   for ev in self.gui.events)

    # --- individual dialogs -------------------------------------------------------
    def _modal_meta(self, screen, m):
        g = self.gui
        props = EditorDocument.META_PROPERTIES
        box = self._modal_box(screen, 660, 130 + 34 * len(props), "Level Info")
        self._ctx(box.x + 24, box.y + 54, box.w - 48, label_w=190)
        for prop in props:
            self._prop_rows(self.doc, prop)
        self._modal_tip(box)
        if g.button(pygame.Rect(box.right - 120, box.bottom - 46, 100, 32), "Done", color=(38, 104, 60)):
            self.modal = None

    def _modal_open(self, screen, m):
        g = self.gui
        box = self._modal_box(screen, 620, 460, "Open a level")
        entries = []
        for key, builder in levels.LEVELS.items():
            entries.append((f"{builder().name}   (built-in -- opens as a copy)",
                            lambda k=key: self.open_builtin(k)))
        for stem, path, name in level_doc.list_user_levels(self.directory):
            entries.append((f"{name}   [{stem}.json]", lambda p=path: self.open_user_level(p)))
        area = pygame.Rect(box.x + 16, box.y + 52, box.w - 32, box.h - 112)
        st = self._scroll_begin("open", area)
        y = area.y - st["y"]
        chosen = None
        for label, action in entries:
            r = pygame.Rect(area.x, y, area.w - 12, 30)
            if g.button(r, label):
                chosen = action
            y += 34
        self._scroll_end(st, area, y)
        if g.button(pygame.Rect(box.right - 116, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None
        if chosen is not None:
            self.modal = None
            chosen()

    def _modal_saveas(self, screen, m):
        g = self.gui
        box = self._modal_box(screen, 560, 230, "Save level as")
        self._focus_once(m, "saveas", m["name"])
        g.label(pygame.Rect(box.x + 24, box.y + 56, 200, 24), "File name", G.DIM)
        submit = self._enter_pressed()
        new = g.text_field("saveas", pygame.Rect(box.x + 24, box.y + 82, box.w - 48, 32), m["name"])
        if new is not None:
            m["name"] = new
        stem = level_doc.slugify(m["name"])
        target = level_doc.user_level_path(stem, self.directory)
        exists = __import__("os").path.exists(target)
        g.label(pygame.Rect(box.x + 24, box.y + 122, box.w - 48, 22),
                f"{stem}.json" + ("   -- already exists and will be overwritten" if exists else ""),
                C.ORANGE if exists else G.DIM, "small")
        do_save = g.button(pygame.Rect(box.right - 236, box.bottom - 46, 100, 32), "Save", color=(38, 104, 60))
        if g.button(pygame.Rect(box.right - 126, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None
        elif do_save or (submit and new is not None):
            self.modal = None
            self.save_as(m["name"])

    def _modal_export(self, screen, m):
        g = self.gui
        box = self._modal_box(screen, 700, 280, "Export level")
        self._focus_once(m, "export_path", m["path"])
        g.wrapped(pygame.Rect(box.x + 24, box.y + 50, box.w - 48, 40),
                  "Writes this level to a .json file you can keep, share, or Import on another machine. "
                  "Give a file path, or a folder to use the level's name.", G.DIM, "small")
        submit = self._enter_pressed()
        new = g.text_field("export_path", pygame.Rect(box.x + 24, box.y + 100, box.w - 48, 32), m["path"])
        if new is not None:
            m["path"] = new
        if m.get("error"):
            g.wrapped(pygame.Rect(box.x + 24, box.y + 142, box.w - 48, 40), m["error"], C.ORANGE, "small")
        do_export = g.button(pygame.Rect(box.right - 236, box.bottom - 46, 100, 32), "Export", color=(38, 104, 60))
        if g.button(pygame.Rect(box.right - 126, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None
        elif do_export or (submit and new is not None):
            try:
                written = level_doc.export_level(self.doc, m["path"])
            except level_doc.LevelFileError as exc:
                m["error"] = str(exc)
            else:
                self.modal = None
                self.say(f"Exported to {written}", 6)

    def _modal_import(self, screen, m):
        g = self.gui
        box = self._modal_box(screen, 700, 420, "Import level")
        self._focus_once(m, "import_path", m["path"])
        g.wrapped(pygame.Rect(box.x + 24, box.y + 50, box.w - 48, 40),
                  "Type or paste the path of a level .json file, or pick one from the exports folder. "
                  "It opens in the editor; Save to add it to your levels.", G.DIM, "small")
        submit = self._enter_pressed()
        new = g.text_field("import_path", pygame.Rect(box.x + 24, box.y + 100, box.w - 48, 32), m["path"],
                           placeholder="/path/to/level.json")
        if new is not None:
            m["path"] = new
        files = level_doc.list_export_files(self.export_dir)
        if files:
            g.label(pygame.Rect(box.x + 24, box.y + 142, 300, 20), "In the exports folder:", G.DIM, "small")
            area = pygame.Rect(box.x + 24, box.y + 164, box.w - 48, 130)
            st = self._scroll_begin("import_files", area)
            y = area.y - st["y"]
            for name, path in files:
                if g.button(pygame.Rect(area.x, y, area.w - 12, 26), name):
                    m["path"] = path
                    g.focus = None
                y += 30
            self._scroll_end(st, area, y)
        if m.get("error"):
            g.wrapped(pygame.Rect(box.x + 24, box.bottom - 100, box.w - 48, 40), m["error"], C.ORANGE, "small")
        do_import = g.button(pygame.Rect(box.right - 236, box.bottom - 46, 100, 32), "Import", color=(38, 104, 60))
        if g.button(pygame.Rect(box.right - 126, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None
        elif do_import or (submit and new is not None):
            try:
                doc = level_doc.read_level_file(m["path"])
            except level_doc.LevelFileError as exc:
                m["error"] = str(exc)
            else:
                self.modal = None
                self.guard_unsaved(lambda d=doc: self.import_document(d))

    def import_document(self, doc):
        self._install(doc, None)
        self.dirty = True
        self.say(f"Imported '{doc.name}'. Save to add it to your levels.", 6)

    def _modal_issues(self, screen, m):
        g = self.gui
        problems = m["problems"]
        box = self._modal_box(screen, 640, min(560, 150 + 46 * len(problems)), "Before you play...")
        y = box.y + 52
        for problem in problems:
            y += g.wrapped(pygame.Rect(box.x + 24, y, box.w - 48, 40), "- " + problem, C.ORANGE, "body") + 8
        if g.button(pygame.Rect(box.right - 236, box.bottom - 46, 100, 32), "Play anyway", color=(38, 104, 60)):
            self.modal = None
            self.start_play()
        if g.button(pygame.Rect(box.right - 126, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None

    def _modal_confirm(self, screen, m):
        g = self.gui
        box = self._modal_box(screen, 520, 190, "Are you sure?")
        g.wrapped(pygame.Rect(box.x + 24, box.y + 56, box.w - 48, 50), m["text"], G.TEXT, "body")
        if g.button(pygame.Rect(box.right - 236, box.bottom - 46, 100, 32), m["yes"], color=G.DANGER):
            self.modal = None
            m["action"]()
        if g.button(pygame.Rect(box.right - 126, box.bottom - 46, 100, 32), "Cancel"):
            self.modal = None


class LevelEditor(_ModalsMixin, _PanelsMixin, _EditorCore):
    """The level maker. Call frame() once per display frame."""

    def frame(self, screen, events, mouse_pos):
        g = self.gui
        g.begin_frame(screen, events, mouse_pos)
        any_input = any(ev.type in (pygame.MOUSEBUTTONUP, pygame.KEYDOWN) for ev in g.events)
        if self.modal is None:
            self._handle_keys()
            self._handle_map_events()
        screen.fill(self.WINDOW_BG)
        self._draw_map(screen)
        g.enabled = self.modal is None
        self._draw_palette(screen)
        self._draw_properties(screen)
        self._draw_topbar(screen)
        self._draw_status(screen)
        g.enabled = True
        if self.modal is not None:
            self._draw_modal(screen)
        g.end_frame()
        if any_input or g.changed:
            self.commit()
