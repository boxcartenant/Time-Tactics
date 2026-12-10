"""LAN multiplayer: transport, lobby and lockstep input exchange.

Standard library only (sockets + a reader thread per connection that feeds a
queue the game loop polls), so there is nothing to install.

Topology: one HOST and up to three CLIENTS, a star. The host is also a player
(slot 0). Clients talk only to the host, which relays.

Two phases:

  LOBBY    hello/welcome handshake (protocol + code fingerprint must match),
           the host's stage is offered; a client without it can ask for it
           (`request_level` -> `level_data`) and the game can start only once
           every slot is filled and every player has the stage.

  PLAYING  Every player publishes their own *run* (their inputs, tick by
           tick) into a log shared by everyone, a few ticks ahead of the
           moment it is needed. Other players' runs replay as ghosts in your
           world. Players in the same synchronous group wait for each other's
           inputs (lockstep); everyone else is just a ghost that vanishes
           where its record ends. See mpgame.py and MULTIPLAYER_DESIGN.md.
           Machines in the same group also report a hash of their world every
           HASH_INTERVAL ticks and the host raises `desync` if two disagree --
           the early-warning for "different code" or "different maths".

Built for modest hardware: inputs travel in a compact numeric form, in small
batches, and nobody's frame rate is assumed to be 60.

Messages are length-prefixed JSON: 4 bytes big-endian length, then UTF-8 JSON.
"""
from __future__ import annotations
import hashlib
import json
import os
import queue
import socket
import struct
import threading
import time
from dataclasses import asdict

from actions import Action

PORT = 47077
PROTOCOL_VERSION = 1
INPUT_DELAY = 6              # ticks of input delay (100 ms): generous on purpose, so a slow machine or
                             # a Wi-Fi hiccup doesn't make everyone stall
FLUSH_TICKS = 3              # inputs are sent in batches of this many ticks (20 messages a second)
HASH_INTERVAL = 30           # ticks between world-hash reports
GAME_KINDS = ("run_start", "run_actions", "run_end", "pause", "unpause", "goal", "defeat")
MAX_MESSAGE = 32 * 1024 * 1024
HELLO_TIMEOUT = 5.0

# Files whose contents decide how the world is simulated. Two machines must
# agree on these, byte for byte, or their replays would diverge.
SIM_FILES = ("constants.py", "weapons.py", "units.py", "entities.py", "actions.py", "activation.py",
             "objectives.py", "level_objects.py", "level_spec.py", "ledger.py", "recording.py",
             "timeline.py", "world.py", "schema.py")


# ---------------------------------------------------------------- fingerprints

def code_fingerprint(directory=None):
    """A short hash of the simulation source: a join is refused if it differs."""
    directory = directory or os.path.dirname(os.path.abspath(__file__))
    digest = hashlib.sha256()
    for name in SIM_FILES:
        path = os.path.join(directory, name)
        digest.update(name.encode())
        if os.path.exists(path):
            with open(path, "rb") as fh:
                digest.update(fh.read().replace(b"\r\n", b"\n"))     # same code, any line endings
    return digest.hexdigest()[:16]


def level_fingerprint(level_dict):
    """Identity of a stage's content (not its filename)."""
    blob = json.dumps(level_dict, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def local_ip_addresses():
    """This machine's LAN IPv4 addresses, best first: what other players type to join."""
    found = []
    try:                                              # the interface used to reach the LAN (no packet is sent)
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("10.255.255.255", 1))
        found.append(probe.getsockname()[0])
        probe.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    result = []
    for ip in found:
        if ip not in result and not ip.startswith("127."):
            result.append(ip)
    return result or ["127.0.0.1"]


_FLAGS = ("fire", "interact", "drop", "switch_weapon")


def quantize_action(action):
    """Round an action to what travels over the wire. Everyone (including the
    player who pressed the keys) simulates the rounded version, so the worlds agree."""
    return Action(round(action.move_x, 3), round(action.move_y, 3), round(action.aim_x, 4),
                  round(action.aim_y, 4), action.fire, action.interact, action.drop, action.switch_weapon)


def encode_action(action):
    """[move_x, move_y, aim_x, aim_y, flags]: about a third the size of the
    named-field form, and cheaper to build and parse."""
    flags = 0
    for i, name in enumerate(_FLAGS):
        if getattr(action, name):
            flags |= 1 << i
    return [action.move_x, action.move_y, action.aim_x, action.aim_y, flags]


def decode_action(data):
    mx, my, ax, ay, flags = data
    return Action(mx, my, ax, ay, *(bool(flags & (1 << i)) for i in range(len(_FLAGS))))


def world_state_hash(world):
    """A hash of everything that matters in the world right now. Two machines
    running the same game in lockstep must produce the same value."""
    parts = [world.tick]

    def f(v):
        return round(float(v), 4)
    for p in sorted(world.player_lineage_pawns(), key=lambda q: (q.slot, q.run_no, q.is_ghost)):
        parts.append(("P", p.slot, p.run_no, f(p.x), f(p.y), f(p.hp), p.selected_weapon,
                      sorted((k, v) for k, v in p.ammo_pools.items()), sorted(p.weapons.counts().items()),
                      sorted(p.ingredients.items())))
    for u in world.enemies + world.npcs:
        parts.append(("U", f(u.x), f(u.y), f(u.hp), u.alive))
    for b in world.bullets:
        parts.append(("B", f(b.x), f(b.y)))
    for o in world.level_objects:
        parts.append(("O", getattr(o, "activated", None), getattr(o, "collected", None)))
    parts.append(("G", world.game_over, world.victory))
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]


# ---------------------------------------------------------------- connection

def _read_exact(sock, n):
    chunks = []
    while n:
        chunk = sock.recv(n)
        if not chunk:
            raise ConnectionError("connection closed")
        chunks.append(chunk)
        n -= len(chunk)
    return b"".join(chunks)


class Connection:
    """One TCP connection: a reader thread decodes messages into `inbox`."""

    def __init__(self, sock):
        self.sock = sock
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.inbox = queue.Queue()
        self.closed = False
        self._send_lock = threading.Lock()
        self.opened_at = time.time()
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self):
        try:
            while not self.closed:
                (length,) = struct.unpack(">I", _read_exact(self.sock, 4))
                if length > MAX_MESSAGE:
                    raise ConnectionError("message too large")
                self.inbox.put(json.loads(_read_exact(self.sock, length).decode("utf-8")))
        except (OSError, ValueError, ConnectionError, struct.error):
            pass
        finally:
            self.closed = True
            self.inbox.put({"type": "_closed"})

    def send(self, message):
        if self.closed:
            return False
        data = json.dumps(message, separators=(",", ":")).encode("utf-8")
        try:
            with self._send_lock:
                self.sock.sendall(struct.pack(">I", len(data)) + data)
            return True
        except OSError:
            self.closed = True
            self.inbox.put({"type": "_closed"})
            return False

    def drain(self):
        out = []
        while True:
            try:
                out.append(self.inbox.get_nowait())
            except queue.Empty:
                return out

    def close(self):
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------- shared session behaviour

class _Session:
    """In-game messages, common to host and client."""

    def __init__(self):
        self._game = []                # game messages received (runs, pauses, ...), not yet taken
        self.started = False
        self.players_total = 0

    def take_game(self):
        out, self._game = self._game, []
        return out


class Peer:
    def __init__(self, slot, name, conn=None, has_level=False):
        self.slot, self.name, self.conn, self.has_level = slot, name, conn, has_level


# ---------------------------------------------------------------- host

class HostSession(_Session):
    """Owns the lobby and relays inputs. `poll()` must be called every frame;
    it returns a list of events for the UI: {"type": "lobby"|"player_left"|"desync"|...}."""

    def __init__(self, level_name, level_dict, max_players, host_name="Host", port=PORT, code_fp=None):
        super().__init__()
        self.role = "host"
        self.level_name = level_name
        self.level_dict = level_dict
        self.level_fp = level_fingerprint(level_dict)
        self.max_players = max_players
        self.players_total = max_players
        self.code_fp = code_fp or code_fingerprint()
        self.peers = {0: Peer(0, host_name, None, True)}
        self._pending = []                       # connections that haven't said hello yet
        self._hashes = {}
        self.closed = False
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("", port))
        self.server.listen(8)
        self.server.settimeout(0.2)
        self.port = self.server.getsockname()[1]
        self._new = queue.Queue()
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._accept_thread.start()

    def _accept_loop(self):
        while not self.closed:
            try:
                sock, _addr = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self._new.put(Connection(sock))

    # --- lobby state
    def lobby_info(self):
        return {"type": "lobby", "level_name": self.level_name, "max": self.max_players,
                "players": [{"slot": s, "name": p.name, "has_level": p.has_level}
                            for s, p in sorted(self.peers.items())],
                "ready": self.ready()}

    def ready(self):
        """The match can begin as soon as everyone who is here has the stage. It does NOT have to
        be full: a stage nobody can win short-handed is the players' problem, not the lobby's."""
        return bool(self.peers) and all(p.has_level for p in self.peers.values())

    def _broadcast(self, message, skip=None):
        for slot, peer in self.peers.items():
            if peer.conn is not None and slot != skip:
                peer.conn.send(message)

    def _broadcast_lobby(self):
        self._broadcast(self.lobby_info())

    def start(self):
        """Begin the match if everyone present has the stage. Players are renumbered into
        consecutive slots (a lobby slot may have emptied), and only that many start positions
        are used."""
        if self.started or not self.ready():
            return False
        self.started = True
        order = sorted(self.peers)
        mapping = {old: new for new, old in enumerate(order)}
        self.peers = {mapping[old]: peer for old, peer in self.peers.items()}
        for slot, peer in self.peers.items():
            peer.slot = slot
        self.players_total = len(self.peers)
        self._broadcast({"type": "start", "delay": INPUT_DELAY, "players": self.players_total,
                         "slots": {str(old): new for old, new in mapping.items()}, "level_fp": self.level_fp})
        return True

    # --- the per-frame pump
    def poll(self):
        events = []
        while True:
            try:
                self._pending.append(self._new.get_nowait())
            except queue.Empty:
                break
        for conn in list(self._pending):
            for msg in conn.drain():
                if msg.get("type") == "hello":
                    self._pending.remove(conn)
                    events += self._handle_hello(conn, msg)
                    break
                if msg.get("type") == "_closed":
                    self._pending.remove(conn)
                    break
            else:
                if time.time() - conn.opened_at > HELLO_TIMEOUT:
                    self._pending.remove(conn)
                    conn.close()
        for slot, peer in list(self.peers.items()):
            if peer.conn is None:
                continue
            for msg in peer.conn.drain():
                events += self._handle(slot, peer, msg)
        return events

    def _handle_hello(self, conn, msg):
        if msg.get("protocol") != PROTOCOL_VERSION or msg.get("code") != self.code_fp:
            conn.send({"type": "reject", "reason": "Your copy of the game differs from the host's "
                                                  "(version mismatch). Both players need the same version."})
            conn.close()
            return []
        free = [s for s in range(1, self.max_players) if s not in self.peers]
        if self.started or not free:
            conn.send({"type": "reject", "reason": "The game has already started." if self.started
                       else "The lobby is full."})
            conn.close()
            return []
        slot = free[0]
        self.peers[slot] = Peer(slot, str(msg.get("name", f"Player {slot + 1}"))[:24], conn, False)
        conn.send({"type": "welcome", "slot": slot, "level_name": self.level_name, "level_fp": self.level_fp,
                   "max": self.max_players})
        self._broadcast_lobby()
        return [self.lobby_info()]

    def _handle(self, slot, peer, msg):
        kind = msg.get("type")
        if kind == "has_level":
            peer.has_level = bool(msg.get("ok"))
            self._broadcast_lobby()
            return [self.lobby_info()]
        if kind == "request_level":
            peer.conn.send({"type": "level_data", "name": self.level_name, "fp": self.level_fp,
                            "data": self.level_dict})
            return []
        if kind in GAME_KINDS:
            self._game.append(msg)
            self._broadcast(msg, skip=slot)
            return []
        if kind == "hash":
            return self._note_hash(slot, msg["tick"], msg["h"], msg.get("g", 0))
        if kind in ("leave", "_closed"):
            return self._drop(slot)
        return []

    def _drop(self, slot):
        peer = self.peers.pop(slot, None)
        if peer is None:
            return []
        if peer.conn is not None:
            peer.conn.close()
        self._broadcast({"type": "player_left", "slot": slot})
        if not self.started:
            self._broadcast_lobby()
        return [{"type": "player_left", "slot": slot}, self.lobby_info()]

    def _note_hash(self, slot, tick, h, group=0):
        """Compare world fingerprints of players who report the same (group, tick): machines that
        are playing the same synchronous group must agree. Players in different groups run different
        worlds on purpose, so they're never compared."""
        book = self._hashes.setdefault((group, tick), {})
        book[slot] = h
        if len(set(book.values())) > 1:
            self._broadcast({"type": "desync", "tick": tick})
            self._hashes.pop((group, tick), None)
            return [{"type": "desync", "tick": tick}]
        for old in [k for k in self._hashes if k[1] < tick - 600]:
            del self._hashes[old]
        return []

    # --- in-game sending
    def send_game(self, msg):
        self._broadcast(msg)

    def report_hash(self, tick, h, group=0):
        return self._note_hash(0, tick, h, group)

    def close(self):
        """Stop listening and drop everyone. Waits for the accept thread so the
        port is really free when this returns (a lobby can be reopened at once)."""
        self.closed = True
        try:
            self.server.shutdown(socket.SHUT_RDWR)          # wakes a blocked accept on most systems
        except OSError:
            pass
        try:
            self.server.close()
        except OSError:
            pass
        self._accept_thread.join(timeout=1.0)
        for peer in self.peers.values():
            if peer.conn is not None:
                peer.conn.close()
        for conn in self._pending:
            conn.close()


# ---------------------------------------------------------------- client

class ClientSession(_Session):
    role = "client"

    def __init__(self, conn, name):
        super().__init__()
        self.conn = conn
        self.name = name
        self.slot = None
        self.level_name = ""
        self.level_fp = ""
        self.level_data = None           # the stage's JSON once downloaded
        self.lobby = None
        self.delay = INPUT_DELAY
        self.rejected = None
        self.closed = False

    @classmethod
    def connect(cls, host, port=PORT, name="Player", code_fp=None, timeout=4.0):
        """Open a connection and say hello. Raises ConnectionError with a message
        fit to show the user. The welcome (or rejection) arrives via poll()."""
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except (OSError, ValueError) as exc:
            raise ConnectionError(f"Couldn't reach {host}:{port} ({exc.__class__.__name__}). "
                                  "Check the address, that the host has opened a lobby, and that "
                                  "you're on the same network.")
        sock.settimeout(None)
        session = cls(Connection(sock), name)
        session.conn.send({"type": "hello", "protocol": PROTOCOL_VERSION,
                           "code": code_fp or code_fingerprint(), "name": name})
        return session

    def poll(self):
        events = []
        for msg in self.conn.drain():
            kind = msg.get("type")
            if kind == "welcome":
                self.slot, self.level_name, self.level_fp = msg["slot"], msg["level_name"], msg["level_fp"]
                self.players_total = msg["max"]
            elif kind == "reject":
                self.rejected = msg["reason"]
            elif kind == "lobby":
                self.lobby = msg
            elif kind == "level_data":
                self.level_data = msg["data"]
            elif kind == "start":
                self.started, self.delay, self.players_total = True, msg["delay"], msg["players"]
                if self.slot is not None:
                    self.slot = msg.get("slots", {}).get(str(self.slot), self.slot)
            elif kind in GAME_KINDS:
                self._game.append(msg)
                continue
            elif kind == "_closed":
                self.closed = True
            events.append(msg)
        return events

    def report_has_level(self, ok):
        self.conn.send({"type": "has_level", "ok": bool(ok)})

    def request_level(self):
        self.conn.send({"type": "request_level"})

    def send_game(self, msg):
        self.conn.send(msg)

    def report_hash(self, tick, h, group=0):
        self.conn.send({"type": "hash", "tick": tick, "h": h, "g": group})

    def leave(self):
        self.conn.send({"type": "leave"})
        self.conn.close()
        self.closed = True

    close = leave
