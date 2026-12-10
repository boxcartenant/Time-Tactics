"""Multiplayer screens: join by IP, the host and client lobbies, stage
download, and the lockstep match itself.

main.py owns one MultiplayerUI and, while the multiplayer screen is active,
forwards it events (`handle_event`), time (`update`) and the screen (`draw`).
When the UI wants to go back it sets `exit_to` to "levels" or "title".

States:  join -> lobby -> match          (any state can end in "message")
"""
from __future__ import annotations
import json
import os
import socket
import threading
import time

import pygame

import constants as C
import firewall
import level_doc
import net
from actions import LiveController
from level_doc import EditorDocument
from mpgame import MPGame

BG = (10, 10, 14)
PANEL = (26, 27, 34)
PANEL_HOVER = (38, 40, 50)
LINE = (60, 62, 74)
TEXT = (230, 230, 238)
DIM = (140, 144, 160)
GOOD = (90, 205, 120)
WARN = (235, 175, 60)
BAD = (225, 90, 90)
BUTTON_OK = (38, 104, 60)


class ConnectTask:
    """Opens the connection on a thread so a slow or failing connect can't freeze the screen."""

    def __init__(self, host, port, name):
        self.session = None
        self.error = None
        self.done = False
        threading.Thread(target=self._work, args=(host, port, name), daemon=True).start()

    def _work(self, host, port, name):
        try:
            self.session = net.ClientSession.connect(host, port, name=name)
        except ConnectionError as exc:
            self.error = str(exc)
        self.done = True


def parse_address(text, default_port=net.PORT):
    """'192.168.1.20' or '192.168.1.20:47077' -> (host, port); raises ValueError with a friendly message."""
    text = text.strip()
    if not text:
        raise ValueError("Type the host's address (shown on their lobby screen).")
    host, _, port = text.partition(":")
    if port:
        if not port.isdigit() or not (0 < int(port) < 65536):
            raise ValueError("That port number isn't valid.")
        return host, int(port)
    return host, default_port


class Match:
    """Everything about a running multiplayer match on this machine."""

    def __init__(self, session, spec, slot, players):
        self.session, self.slot, self.players = session, slot, players
        self.live = LiveController()
        self.live.suppress_fire_until_release = True       # the click that started the match isn't a shot
        self.game = MPGame(session, spec, slot, players, self.capture,
                           delay=getattr(session, "delay", net.INPUT_DELAY))
        self.world = self.game.world
        self.accum = 0.0
        self.stalled = 0.0
        self.scrub_tick = 0

    def capture(self, tick):
        return self.live.get_action(tick, self.world, self.world.live_pawn)

    @property
    def desync_tick(self):
        return self.game.desync_tick


class MultiplayerUI:
    def __init__(self, hooks, settings_path=None):
        """`hooks` supplies what lives in main.py: `fonts` (dict), `draw_world(screen, world)` and
        `draw_hud(screen, world)`."""
        self.hooks = hooks
        self.settings_path = settings_path or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                           "mp_settings.json")
        self.settings = self._load_settings()
        self.state = "idle"
        self.exit_to = None
        self.message = ""
        self.message_kind = "info"
        self.after_message = None            # state to return to after an error message
        self.buttons = []                    # (key, rect, label, enabled) rebuilt each draw
        self.session = None
        self.match = None
        self.firewall_task = None
        self.addresses = []
        self.address_text = ""
        self.connect_task = None
        self.level_dict = None
        self.level_name = ""
        self.has_level = False
        self.downloading = False
        self.mouse = (0, 0)
        self.host_port = net.PORT            # 0 lets the OS pick (tests)

    # ------------------------------------------------------------ settings
    def _load_settings(self):
        try:
            with open(self.settings_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
        data.setdefault("name", (socket.gethostname() or "Player")[:16])
        data.setdefault("last_host", "")
        return data

    def _save_settings(self):
        try:
            with open(self.settings_path, "w", encoding="utf-8") as fh:
                json.dump(self.settings, fh)
        except OSError:
            pass

    @property
    def player_name(self):
        return self.settings["name"]

    # ------------------------------------------------------------ entering
    def open_host(self, level_key):
        """Host the stage `level_key` ("user:<stem>"): open a lobby for as many players as it has."""
        self.close_session()
        stem = level_key.split(":", 1)[1]
        try:
            doc = EditorDocument.load(level_doc.user_level_path(stem))
        except (OSError, ValueError, KeyError) as exc:
            return self._show("Couldn't load that stage: %s" % exc, "error", "levels")
        self.level_dict, self.level_name = doc.to_dict(), doc.name
        try:
            self.session = net.HostSession(doc.name, self.level_dict, doc.player_count,
                                           host_name=self.player_name, port=self.host_port)
        except OSError as exc:
            return self._show("Couldn't open the game port (%s). Is another copy of the game already "
                              "hosting?" % (exc.strerror or exc), "error", "levels")
        self.has_level = True
        self.addresses = net.local_ip_addresses()
        self.firewall_task = firewall.FirewallTask(self.session.port)
        self.state = "lobby"

    def open_join(self):
        self.close_session()
        self.address_text = self.settings.get("last_host", "")
        self.state = "join"

    def close_session(self):
        if self.session is not None:
            self.session.close()
        self.session = None
        self.match = None
        self.connect_task = None
        self.firewall_task = None
        self.level_dict = None
        self.has_level = False
        self.downloading = False

    def leave(self, to="levels"):
        self.close_session()
        self.state = "idle"
        self.exit_to = to

    def _show(self, text, kind="info", back_to="levels"):
        self.message, self.message_kind, self.after_message = text, kind, back_to
        self.state = "message"

    # ------------------------------------------------------------ stage files
    def _find_local_stage(self, fp):
        for _stem, path, _name in level_doc.list_user_levels():
            try:
                if net.level_fingerprint(EditorDocument.load(path).to_dict()) == fp:
                    return path
            except (OSError, ValueError, KeyError):
                continue
        return None

    def _save_downloaded_stage(self, data):
        doc = EditorDocument.from_dict(data)
        fp = net.level_fingerprint(doc.to_dict())
        path = level_doc.user_level_path(f"{level_doc.slugify(doc.name)}_{fp[:6]}")
        doc.save(path)
        return path

    # ------------------------------------------------------------ events
    def handle_event(self, event):
        if self.state == "match":
            return self._match_event(event)
        if self.state == "join" and event.type == pygame.KEYDOWN:
            if event.key == pygame.K_ESCAPE:
                return self.leave("levels")
            if event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                return self._connect()
            if event.key == pygame.K_BACKSPACE:
                self.address_text = self.address_text[:-1]
            elif event.unicode and event.unicode.isprintable() and len(self.address_text) < 40:
                self.address_text += event.unicode
            return
        if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
            if self.state == "lobby":
                return self.leave("levels")
            if self.state == "message":
                return self._dismiss_message()
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for key, rect, _label, enabled in self.buttons:
                if enabled and rect.collidepoint(event.pos):
                    self._press(key)
                    return

    def _match_event(self, event):
        m = self.match
        g = m.game
        if event.type == pygame.MOUSEBUTTONDOWN and m.world.game_over:
            return self._end_match("")
        if event.type != pygame.KEYDOWN:
            return
        if event.key == pygame.K_ESCAPE:
            return self._end_match("You left the match." if not m.world.game_over else "")
        if m.world.game_over:
            return
        if event.key == pygame.K_SPACE:
            if g.paused:
                g.unpause()
            else:
                g.pause()
                m.scrub_tick = m.world.tick
        elif g.paused:
            step = 180 if event.mod & pygame.KMOD_SHIFT else 30
            if event.key == pygame.K_LEFT:
                m.scrub_tick = max(0, m.scrub_tick - step)
            elif event.key == pygame.K_RIGHT:
                m.scrub_tick = min(m.world.tick, m.scrub_tick + step)
            elif event.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
                if m.scrub_tick < m.world.tick and g.jump(target_tick=m.scrub_tick):
                    m.accum = 0.0

    def _press(self, key):
        if key == "back":
            self.leave("levels")
        elif key == "connect":
            self._connect()
        elif key == "start":
            if self.session.start():
                self._begin_match()
        elif key == "download":
            self.session.request_level()
            self.downloading = True
        elif key == "ok":
            self._dismiss_message()

    def _dismiss_message(self):
        target, self.after_message = self.after_message, None
        if target == "join":
            self.state = "join"
        else:
            self.leave(target or "levels")

    def _connect(self):
        try:
            host, port = parse_address(self.address_text)
        except ValueError as exc:
            self.message, self.message_kind = str(exc), "error"
            return
        self.message, self.message_kind = "", "info"
        self.settings["last_host"] = self.address_text.strip()
        self._save_settings()
        self.connect_task = ConnectTask(host, port, self.player_name)

    # ------------------------------------------------------------ per-frame
    def update(self, dt):
        if self.state == "join" and self.connect_task is not None and self.connect_task.done:
            task, self.connect_task = self.connect_task, None
            if task.error:
                self.message, self.message_kind = task.error, "error"
            else:
                self.session = task.session
                self.has_level, self.downloading, self.level_dict = False, False, None
                self.state = "lobby"
        elif self.state == "lobby":
            self._update_lobby()
        elif self.state == "match":
            self._update_match(dt)

    def _update_lobby(self):
        s = self.session
        for ev in s.poll():
            kind = ev.get("type")
            if s.role == "client":
                if kind == "welcome":
                    path = self._find_local_stage(s.level_fp)
                    self.level_name = s.level_name
                    self.has_level = path is not None
                    s.report_has_level(self.has_level)
                elif kind == "reject" or s.rejected:
                    return self._show(s.rejected or ev.get("reason", "The host refused the connection."),
                                      "error", "join")
                elif kind == "level_data":
                    self._save_downloaded_stage(ev["data"])
                    self.has_level, self.downloading = True, False
                    s.report_has_level(True)
                elif kind == "_closed":
                    return self._show("The host closed the lobby.", "info", "levels")
        if s.role == "client" and s.started:
            self._begin_match()

    def _begin_match(self):
        s = self.session
        data = self.level_dict
        if s.role == "client":
            path = self._find_local_stage(s.level_fp)
            if path is None:
                return self._show("You don't have this stage yet.", "error", "levels")
            data = EditorDocument.load(path).to_dict()
        spec = EditorDocument.from_dict(data).to_spec()
        slot = 0 if s.role == "host" else s.slot
        self.match = Match(s, spec, slot, s.players_total)
        self.state = "match"
        pygame.display.set_caption(f"{C.GAME_TITLE} - {spec.name} (P{slot + 1})")

    def _end_match(self, text):
        self.close_session()
        pygame.display.set_caption(C.GAME_TITLE)
        if text:
            self._show(text, "info", "levels")
        else:
            self.state = "idle"
            self.exit_to = "levels"

    def _update_match(self, dt):
        m = self.match
        g = m.game
        g.pump()
        if g.ended:
            return self._end_match(g.ended)
        g.notification_tick()
        if g.paused:
            m.accum = 0.0
            return
        m.accum = min(m.accum + dt, 0.25)              # never try to catch up more than a quarter second
        steps = 0
        while m.accum >= C.DT and steps < 6:           # and never more than 6 ticks a frame, whatever the frame rate
            if not g.step_once():
                if not m.world.game_over and not m.world.notification_queue:
                    m.stalled += dt
                break
            m.stalled = 0.0
            m.accum -= C.DT
            steps += 1

    # ------------------------------------------------------------ drawing
    def draw(self, screen, mouse_pos):
        self.mouse = mouse_pos
        self.buttons = []
        if self.state == "match":
            return self._draw_match(screen)
        screen.fill(BG)
        if self.state == "join":
            self._draw_join(screen)
        elif self.state == "lobby":
            self._draw_lobby(screen)
        elif self.state == "message":
            self._draw_message(screen)

    def _text(self, screen, text, pos, font="body", color=TEXT, center=False):
        surf = self.hooks.fonts[font].render(text, True, color)
        rect = surf.get_rect(center=pos) if center else surf.get_rect(topleft=pos)
        screen.blit(surf, rect)
        return rect

    def _button(self, screen, key, rect, label, enabled=True, color=None):
        hovered = enabled and rect.collidepoint(self.mouse)
        base = color or PANEL
        fill = tuple(min(255, c + 14) for c in base) if hovered else base
        if not enabled:
            fill = (30, 30, 36)
        pygame.draw.rect(screen, fill, rect, border_radius=8)
        pygame.draw.rect(screen, C.BLUE if hovered else LINE, rect, width=2, border_radius=8)
        self._text(screen, label, rect.center, "sub", TEXT if enabled else (90, 92, 104), center=True)
        self.buttons.append((key, rect, label, enabled))

    def _draw_message(self, screen):
        color = BAD if self.message_kind == "error" else TEXT
        self._wrapped(screen, self.message, pygame.Rect(150, 260, C.SCREEN_WIDTH - 300, 200), color, "sub")
        self._button(screen, "ok", pygame.Rect(C.SCREEN_WIDTH // 2 - 90, 520, 180, 54), "OK")

    def _wrapped(self, screen, text, rect, color, font="body", line_h=30):
        words, line, y = text.split(), "", rect.y
        font_obj = self.hooks.fonts[font]
        for word in words:
            trial = (line + " " + word).strip()
            if font_obj.size(trial)[0] > rect.w and line:
                screen.blit(font_obj.render(line, True, color), (rect.x, y))
                y += line_h
                line = word
            else:
                line = trial
        if line:
            screen.blit(font_obj.render(line, True, color), (rect.x, y))
            y += line_h
        return y

    def _draw_join(self, screen):
        self._text(screen, "JOIN A GAME", (C.SCREEN_WIDTH // 2, 100), "header", TEXT, True)
        self._wrapped(screen, "Type the address shown on the host's lobby screen, then press Enter. "
                      "Both computers must be on the same network.",
                      pygame.Rect(200, 170, C.SCREEN_WIDTH - 400, 80), DIM)
        box = pygame.Rect(C.SCREEN_WIDTH // 2 - 260, 290, 520, 60)
        pygame.draw.rect(screen, PANEL, box, border_radius=8)
        pygame.draw.rect(screen, C.BLUE, box, width=2, border_radius=8)
        shown = self.address_text + ("|" if int(time.time() * 2) % 2 == 0 else "")
        self._text(screen, shown or "192.168.1.20", (box.x + 18, box.y + 16), "header",
                   TEXT if self.address_text else (90, 92, 104))
        if self.connect_task is not None:
            self._text(screen, "Connecting...", (C.SCREEN_WIDTH // 2, 385), "sub", WARN, True)
        elif self.message:
            self._wrapped(screen, self.message, pygame.Rect(200, 380, C.SCREEN_WIDTH - 400, 100),
                          BAD if self.message_kind == "error" else DIM)
        self._button(screen, "connect", pygame.Rect(C.SCREEN_WIDTH // 2 - 200, 520, 190, 54), "CONNECT",
                     self.connect_task is None, BUTTON_OK)
        self._button(screen, "back", pygame.Rect(C.SCREEN_WIDTH // 2 + 10, 520, 190, 54), "BACK")

    def _slot_rows(self, screen, players, maximum, y0):
        by_slot = {p["slot"]: p for p in players}
        for slot in range(maximum):
            row = pygame.Rect(C.SCREEN_WIDTH // 2 - 360, y0 + slot * 62, 720, 52)
            pygame.draw.rect(screen, PANEL, row, border_radius=8)
            pygame.draw.circle(screen, C.PLAYER_SLOT_COLORS[slot], (row.x + 28, row.centery), 14)
            p = by_slot.get(slot)
            if p is None:
                self._text(screen, "Waiting for a player...", (row.x + 60, row.y + 15), "sub", DIM)
                continue
            self._text(screen, f"P{slot + 1}  {p['name']}" + ("  (host)" if slot == 0 else ""),
                       (row.x + 60, row.y + 15), "sub", TEXT)
            label, color = ("has the stage", GOOD) if p["has_level"] else ("needs the stage", WARN)
            tag = self.hooks.fonts["sub"].render(label, True, color)
            screen.blit(tag, (row.right - 20 - tag.get_width(), row.y + 15))

    def _draw_lobby(self, screen):
        s = self.session
        host = s.role == "host"
        info = s.lobby_info() if host else (s.lobby or {"players": [], "max": s.players_total})
        self._text(screen, (f"HOSTING: {s.level_name}" if host else f"LOBBY: {s.level_name or '...'}"),
                   (C.SCREEN_WIDTH // 2, 70), "header", TEXT, True)
        if host:
            ip = self.addresses[0]
            self._text(screen, f"Other players join with the address   {ip}", (C.SCREEN_WIDTH // 2, 125),
                       "sub", GOOD, True)
            if len(self.addresses) > 1:
                self._text(screen, "(other addresses of this computer: " + ", ".join(self.addresses[1:]) + ")",
                           (C.SCREEN_WIDTH // 2, 152), "body", DIM, True)
            task = self.firewall_task
            if task is not None:
                if not task.done:
                    self._text(screen, "Checking the firewall... (you may see a Windows permission prompt)",
                               (C.SCREEN_WIDTH // 2, 185), "body", WARN, True)
                else:
                    ok = task.result.fine
                    self._wrapped(screen, task.result.message, pygame.Rect(150, 175, C.SCREEN_WIDTH - 300, 50),
                                  DIM if ok else BAD, "body", 24)
        else:
            self._text(screen, "Connected to the host. Waiting for the game to start.", (C.SCREEN_WIDTH // 2, 125),
                       "sub", DIM, True)
        self._slot_rows(screen, info["players"], info["max"], 250)
        base_y = 250 + info["max"] * 62 + 30
        if host:
            ready = s.ready()
            self._button(screen, "start", pygame.Rect(C.SCREEN_WIDTH // 2 - 200, base_y, 190, 54), "START",
                         ready, BUTTON_OK)
            here, room = len(info["players"]), info["max"]
            if not ready:
                reason = "Everyone who is here needs the stage before the game can start."
            elif here < room:
                reason = (f"You can start now with {here} of {room} players, "
                          f"or wait for {room - here} more.")
            else:
                reason = ""
            if reason:
                self._text(screen, reason, (C.SCREEN_WIDTH // 2, base_y + 80), "body", DIM, True)
            self._button(screen, "back", pygame.Rect(C.SCREEN_WIDTH // 2 + 10, base_y, 190, 54), "CLOSE LOBBY")
        else:
            if s.slot is not None and not self.has_level:
                label = "DOWNLOADING..." if self.downloading else "DOWNLOAD STAGE"
                self._button(screen, "download", pygame.Rect(C.SCREEN_WIDTH // 2 - 200, base_y, 190, 54), label,
                             not self.downloading, BUTTON_OK)
                self._text(screen, "You don't have this stage. Download it from the host to play.",
                           (C.SCREEN_WIDTH // 2, base_y + 80), "body", WARN, True)
            self._button(screen, "back", pygame.Rect(C.SCREEN_WIDTH // 2 + 10, base_y, 190, 54), "LEAVE")

    def _draw_match(self, screen):
        m = self.match
        g = m.game
        screen.fill(BG)
        if g.paused:
            with g.preview_view():
                self.hooks.draw_scrub_preview(screen, m.world, m.scrub_tick)
            self._draw_pause(screen)
        else:
            self.hooks.draw_world(screen, m.world)
            self.hooks.draw_hud(screen, m.world)
        self._draw_roster(screen)
        if m.world.notification_queue:
            self._wrapped(screen, m.world.notification_queue[0], pygame.Rect(200, 90, C.SCREEN_WIDTH - 400, 60),
                          WARN, "sub")
        if not g.paused and not m.world.game_over:
            status = ("playing together with " + ", ".join(f"P{r.player + 1}" for r in g._group_mates())
                      if g.synchronous else "playing on your own; the others are ghosts")
            self._text(screen, status + "   (Space: pause / timeline)", (C.SCREEN_WIDTH // 2, C.SCREEN_HEIGHT - 24),
                       "body", DIM, True)
        if m.stalled > 0.6:
            self._text(screen, "Waiting for other players...", (C.SCREEN_WIDTH // 2, C.SCREEN_HEIGHT - 60),
                       "sub", WARN, True)
        if m.desync_tick is not None:
            self._text(screen, "Warning: this game has drifted out of sync between computers.",
                       (C.SCREEN_WIDTH // 2, C.SCREEN_HEIGHT - 90), "body", BAD, True)
        if m.world.game_over:
            word, color = ("VICTORY", GOOD) if m.world.victory else ("DEFEAT", BAD)
            self._text(screen, word, (C.SCREEN_WIDTH // 2, 300), "big", color, True)
            self._text(screen, "Click or press Esc to leave", (C.SCREEN_WIDTH // 2, 360), "sub", DIM, True)

    def _draw_roster(self, screen):
        """Who's where, as far as this machine can tell."""
        m = self.match
        g = m.game
        x = C.SCREEN_WIDTH - 230
        here = {p.slot: p for p in m.world.foreign_ghosts.values()}
        for slot in range(m.players):
            y = 14 + slot * 26
            color = C.PLAYER_SLOT_COLORS[slot]
            pygame.draw.circle(screen, color, (x, y + 9), 8)
            if slot == m.slot:
                pawn = m.world.live_pawn
                text = f"P{slot + 1}  {int(max(0, pawn.hp))} HP  (you)"
            elif slot in here:
                text = f"P{slot + 1}  {int(max(0, here[slot].hp))} HP"
            else:
                text = f"P{slot + 1}  not here"
            self._text(screen, text, (x + 16, y), "body", TEXT if slot in here or slot == m.slot else DIM)
        self._text(screen, f"others reach {g.frontier() / C.TICK_RATE:0.1f}s", (x - 4, 14 + m.players * 26),
                   "body", DIM)

    def _draw_pause(self, screen):
        m = self.match
        veil = pygame.Surface((C.SCREEN_WIDTH, 120), pygame.SRCALPHA)
        veil.fill((0, 0, 0, 170))
        screen.blit(veil, (0, C.SCREEN_HEIGHT - 120))
        bar = pygame.Rect(120, C.SCREEN_HEIGHT - 60, C.SCREEN_WIDTH - 240, 14)
        pygame.draw.rect(screen, (60, 62, 74), bar, border_radius=7)
        top = max(1, m.world.tick)
        handle = bar.x + int(bar.w * m.scrub_tick / top)
        pygame.draw.rect(screen, GOOD, (bar.x, bar.y, handle - bar.x, bar.h), border_radius=7)
        pygame.draw.circle(screen, C.YELLOW, (handle, bar.centery), 11)
        self._text(screen, f"PAUSED   viewing {m.scrub_tick / C.TICK_RATE:0.1f}s of {m.world.tick / C.TICK_RATE:0.1f}s"
                   "   (the others carry on)", (bar.x, C.SCREEN_HEIGHT - 106), "sub", TEXT)
        self._text(screen, "Left/Right: scrub (Shift: faster)    Enter: travel here    Space: resume",
                   (bar.x, C.SCREEN_HEIGHT - 82), "body", DIM)
