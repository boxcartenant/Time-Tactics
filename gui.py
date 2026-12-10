"""A small immediate-mode GUI toolkit for the level maker.

Immediate mode means there are no widget objects to keep in sync: each
frame the editor calls things like `gui.button(rect, "Save")` in the
order it wants them drawn, and each call draws the widget and returns
whether it was used. Persistent state (which text field has focus, the
text being typed, which dropdown is open) lives on the Gui itself,
keyed by a string id.

Frame protocol:
    gui.begin_frame(screen, events, mouse_pos)   # resolves open popups first
    ... widget calls ...
    gui.end_frame()                              # draws popups on top

Input is consumed as widgets claim it (take_click), so overlapping UI
(a popup over a panel, a modal over everything) behaves: whoever is
drawn/processed first wins, and `gui.enabled = False` makes widgets draw
without reacting -- used to freeze the editor underneath a modal dialog.
"""
from __future__ import annotations
import pygame

import constants as C

BG_PANEL = (24, 25, 32)
BG_FIELD = (12, 12, 16)
BG_BUTTON = (44, 46, 56)
BG_BUTTON_HOVER = (64, 67, 82)
BORDER = (72, 74, 88)
ACCENT = C.BLUE
TEXT = C.WHITE
DIM = (140, 142, 154)
DANGER = (150, 52, 52)


class Gui:
    def __init__(self):
        self.fonts = {
            "body": pygame.font.SysFont(None, 22),
            "small": pygame.font.SysFont(None, 18),
            "header": pygame.font.SysFont(None, 28),
        }
        self.screen = None
        self.events = []
        self.mouse_pos = (0, 0)
        self.enabled = True
        self.changed = False          # any widget changed a value this frame
        self.hover_tip = ""           # tooltip text of the widget under the mouse
        self.clip_stack = []
        self.rects = {}               # widget key -> last drawn rect (used by tests/automation)

        self.focus = None             # key of the focused text field
        self.edit_text = ""
        self._focus_rect = None
        self._blur_pending = False
        self._edit_original = ""      # what the focused field held when it gained focus (Esc restores it)
        self._deferred = None         # (key, text) of a field that lost focus before it was drawn
        self._focus_seen = False
        self.popup = None             # {"key", "rect", "options"} while a dropdown is open
        self._popup_rects = []
        self._popup_result = None     # (key, value) set by a popup click, read by dropdown()

    # --- frame ----------------------------------------------------------
    @property
    def text_focused(self):
        return self.focus is not None

    def begin_frame(self, screen, events, mouse_pos):
        self.screen = screen
        self.events = list(events)
        self.mouse_pos = mouse_pos
        self.changed = False
        self.hover_tip = ""
        self.clip_stack = []
        self.rects = {}
        self.enabled = True
        self._blur_pending = False
        self._deferred = None
        self._focus_seen = False

        if self.popup is not None:
            self._layout_popup()
            for event in list(self.events):
                if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
                    self.events.remove(event)
                    for rect, value in self._popup_rects:
                        if rect.collidepoint(event.pos):
                            self._popup_result = (self.popup["key"], value)
                            break
                    self.popup = None
                    break

        if self.focus is not None and self._focus_rect is not None:
            for event in self.events:
                if (event.type == pygame.MOUSEBUTTONDOWN and event.button == 1
                        and not self._focus_rect.collidepoint(event.pos)):
                    self._blur_pending = True

    def end_frame(self):
        if self.popup is not None:
            self._draw_popup()
        if self.focus is not None and not self._focus_seen:
            self.focus = None             # the focused field is no longer on screen

    # --- input helpers ---------------------------------------------------
    def _clipped_in(self, pos):
        return all(clip.collidepoint(pos) for clip in self.clip_stack)

    def push_clip(self, rect):
        self.clip_stack.append(rect)
        self.screen.set_clip(rect)

    def pop_clip(self):
        self.clip_stack.pop()
        self.screen.set_clip(self.clip_stack[-1] if self.clip_stack else None)

    def hovering(self, rect):
        return self.enabled and rect.collidepoint(self.mouse_pos) and self._clipped_in(self.mouse_pos)

    def take_click(self, rect, button=1):
        """Claim the first mouse click inside rect, or None."""
        if not self.enabled:
            return None
        for event in self.events:
            if (event.type == pygame.MOUSEBUTTONDOWN and event.button == button
                    and rect.collidepoint(event.pos) and self._clipped_in(event.pos)):
                self.events.remove(event)
                return event.pos
        return None

    def wheel_delta(self, rect):
        """Total scroll-wheel movement while the mouse is over rect."""
        total = 0
        if self.enabled and rect.collidepoint(self.mouse_pos):
            for event in list(self.events):
                if event.type == pygame.MOUSEWHEEL:
                    total += event.y
                    self.events.remove(event)
        return total

    # --- text -------------------------------------------------------------
    def text(self, pos, string, color=TEXT, font="body", max_width=None):
        surf = self.fonts[font].render(str(string), True, color)
        if max_width is not None and surf.get_width() > max_width:
            clipped = str(string)
            while clipped and self.fonts[font].size(clipped + "...")[0] > max_width:
                clipped = clipped[:-1]
            surf = self.fonts[font].render(clipped + "...", True, color)
        self.screen.blit(surf, pos)
        return surf.get_width()

    def label(self, rect, string, color=TEXT, font="body", align="left"):
        surf = self.fonts[font].render(str(string), True, color)
        y = rect.centery - surf.get_height() // 2
        if align == "center":
            x = rect.centerx - surf.get_width() // 2
        elif align == "right":
            x = rect.right - surf.get_width() - 4
        else:
            x = rect.x + 4
        prev = self.screen.get_clip()
        self.screen.set_clip(rect.clip(prev) if prev else rect)
        self.screen.blit(surf, (x, y))
        self.screen.set_clip(prev)

    def wrapped(self, rect, string, color=DIM, font="small", line_gap=2):
        """Word-wrapped text; returns the height used."""
        f = self.fonts[font]
        lines, current = [], ""
        for word in str(string).split(" "):
            trial = f"{current} {word}".strip()
            if f.size(trial)[0] <= rect.w:
                current = trial
            else:
                if current:
                    lines.append(current)
                current = word
        if current:
            lines.append(current)
        y = rect.y
        for line in lines:
            self.screen.blit(f.render(line, True, color), (rect.x, y))
            y += f.get_linesize() + line_gap
        return y - rect.y

    # --- widgets ----------------------------------------------------------
    def button(self, rect, label, active=False, enabled=True, tip="", color=None,
               font="body", key=None):
        self.rects[key or f"btn:{label}"] = rect
        usable = self.enabled and enabled
        hovered = usable and self.hovering(rect)
        if color is not None:
            bg = color
        elif active:
            bg = ACCENT
        else:
            bg = BG_BUTTON_HOVER if hovered else BG_BUTTON
        pygame.draw.rect(self.screen, bg, rect, border_radius=5)
        pygame.draw.rect(self.screen, ACCENT if (active or hovered) else BORDER, rect, width=1,
                         border_radius=5)
        self.label(rect, label, TEXT if usable else DIM, font=font, align="center")
        if hovered and tip:
            self.hover_tip = tip
        if usable and self.take_click(rect) is not None:
            return True
        return False

    def checkbox(self, rect, label, value, tip=""):
        """Returns the new value if toggled this frame, else None."""
        self.rects[f"chk:{label}"] = rect
        box = pygame.Rect(rect.x, rect.centery - 8, 16, 16)
        hovered = self.hovering(rect)
        pygame.draw.rect(self.screen, BG_FIELD, box, border_radius=3)
        pygame.draw.rect(self.screen, ACCENT if hovered else BORDER, box, width=1, border_radius=3)
        if value:
            pygame.draw.line(self.screen, C.GREEN, (box.x + 3, box.centery),
                             (box.x + 7, box.bottom - 4), 2)
            pygame.draw.line(self.screen, C.GREEN, (box.x + 7, box.bottom - 4),
                             (box.right - 3, box.y + 3), 2)
        self.label(pygame.Rect(box.right + 6, rect.y, rect.w - 22, rect.h), label,
                   TEXT if self.enabled else DIM)
        if hovered and tip:
            self.hover_tip = tip
        if self.take_click(rect) is not None:
            self.changed = True
            return not value
        return None

    def text_field(self, key, rect, value, placeholder="", numeric=False):
        """A single-line field that saves as you type: it returns the new
        text every time the text changes (and on Enter/Tab/click-away), so
        an edit can never be lost by clicking somewhere else. Esc hands
        back the text the field started with, undoing what was typed.
        While focused, all key presses belong to the field."""
        self.rects[key] = rect
        focused = self.focus == key
        result = None
        text_before = self.edit_text if focused else None
        if self._deferred is not None and self._deferred[0] == key:
            result, self._deferred = self._deferred[1], None
        if focused:
            self._focus_seen = True
            self._focus_rect = rect
            for event in list(self.events):
                if event.type != pygame.KEYDOWN:
                    continue
                self.events.remove(event)
                if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER, pygame.K_TAB):
                    result, self.focus = self.edit_text, None
                    break
                if event.key == pygame.K_ESCAPE:
                    result, self.focus = self._edit_original, None
                    break
                if event.key == pygame.K_BACKSPACE:
                    self.edit_text = self.edit_text[:-1]
                elif event.unicode and event.unicode.isprintable():
                    if not numeric or event.unicode in "0123456789.-":
                        self.edit_text += event.unicode
            if self.focus == key and self._blur_pending:
                result, self.focus = self.edit_text, None
            elif self.focus == key and self.edit_text != text_before:
                result = self.edit_text          # live: apply every change as it's typed
            focused = self.focus == key
        elif self.enabled and self.take_click(rect) is not None:
            if self.focus is not None:
                self._deferred = (self.focus, self.edit_text)   # the field we're leaving still commits
            self.focus, self.edit_text = key, str(value)
            self._edit_original = self.edit_text
            self._focus_rect = rect
            self._focus_seen = True
            focused = True

        pygame.draw.rect(self.screen, BG_FIELD, rect, border_radius=4)
        pygame.draw.rect(self.screen, ACCENT if focused else BORDER, rect, width=1, border_radius=4)
        shown = self.edit_text if focused else str(value)
        color = TEXT
        if not focused and shown == "" and placeholder:
            shown, color = placeholder, DIM
        font = self.fonts["body"]
        while len(shown) > 1 and font.size(shown)[0] > rect.w - 10:
            shown = shown[1:]            # keep the tail visible while typing
        prev = self.screen.get_clip()
        self.screen.set_clip(rect.inflate(-4, -2).clip(prev) if prev else rect.inflate(-4, -2))
        surf = font.render(shown, True, color)
        self.screen.blit(surf, (rect.x + 6, rect.centery - surf.get_height() // 2))
        if focused and (pygame.time.get_ticks() // 450) % 2 == 0:
            cx = rect.x + 7 + surf.get_width()
            pygame.draw.line(self.screen, TEXT, (cx, rect.y + 5), (cx, rect.bottom - 5), 1)
        self.screen.set_clip(prev)
        if result is not None:
            self.changed = True
        return result

    def dropdown(self, key, rect, current_label, options, tip=""):
        """options: [(value, label)]. Returns the chosen value (once), or None."""
        self.rects[key] = rect
        if self.popup is not None and self.popup["key"] == key:
            pass
        elif self.hovering(rect) and tip:
            self.hover_tip = tip
        hovered = self.hovering(rect)
        pygame.draw.rect(self.screen, BG_BUTTON_HOVER if hovered else BG_BUTTON, rect, border_radius=4)
        pygame.draw.rect(self.screen, ACCENT if hovered else BORDER, rect, width=1, border_radius=4)
        self.label(pygame.Rect(rect.x, rect.y, rect.w - 18, rect.h), current_label)
        cx, cy = rect.right - 11, rect.centery
        pygame.draw.polygon(self.screen, DIM, [(cx - 4, cy - 2), (cx + 4, cy - 2), (cx, cy + 3)])
        if self.take_click(rect) is not None:
            self.popup = {"key": key, "rect": rect.copy(), "options": list(options)}
        if self._popup_result is not None and self._popup_result[0] == key:
            value = self._popup_result[1]
            self._popup_result = None
            self.changed = True
            return value
        return None

    def swatch(self, rect, color, label="", selected=False, tip=""):
        hovered = self.hovering(rect)
        pygame.draw.rect(self.screen, color, rect, border_radius=4)
        pygame.draw.rect(self.screen, TEXT if selected else (ACCENT if hovered else BORDER), rect,
                         width=3 if selected else 1, border_radius=4)
        if label != "":
            surf = self.fonts["body"].render(str(label), True, C.BLACK)
            self.screen.blit(surf, (rect.centerx - surf.get_width() // 2,
                                    rect.centery - surf.get_height() // 2))
        if hovered and tip:
            self.hover_tip = tip
        return self.take_click(rect) is not None

    def separator(self, rect, title=""):
        pygame.draw.line(self.screen, BORDER, (rect.x, rect.centery), (rect.right, rect.centery), 1)
        if title:
            surf = self.fonts["small"].render(title, True, DIM)
            pygame.draw.rect(self.screen, BG_PANEL, (rect.x + 6, rect.y, surf.get_width() + 8, rect.h))
            self.screen.blit(surf, (rect.x + 10, rect.centery - surf.get_height() // 2))

    # --- popup (open dropdown) --------------------------------------------
    def _layout_popup(self):
        rect, options = self.popup["rect"], self.popup["options"]
        row_h = 26
        height = row_h * len(options)
        screen_h = self.screen.get_height()
        y = rect.bottom + 2
        if y + height > screen_h - 4:
            y = max(4, rect.y - height - 2)
        self._popup_rects = [(pygame.Rect(rect.x, y + i * row_h, max(rect.w, 150), row_h), value)
                             for i, (value, _label) in enumerate(options)]

    def _draw_popup(self):
        options = self.popup["options"]
        self.screen.set_clip(None)
        if not self._popup_rects:
            return
        first = self._popup_rects[0][0]
        box = pygame.Rect(first.x, first.y, first.w, first.h * len(options))
        pygame.draw.rect(self.screen, BG_FIELD, box.inflate(4, 4), border_radius=5)
        pygame.draw.rect(self.screen, ACCENT, box.inflate(4, 4), width=1, border_radius=5)
        for (rect, _value), (_v, label) in zip(self._popup_rects, options):
            if rect.collidepoint(self.mouse_pos):
                pygame.draw.rect(self.screen, ACCENT, rect)
            self.label(rect, label)
