"""A fake network for testing multiplayer logic without sockets: every
LocalSession delivers what it sends to all the others, as JSON (so anything
that couldn't travel over a real connection fails here too), and the hub
raises `desync` the way the real host does."""
import json

from actions import Action
from mpgame import MPGame


class Hub:
    def __init__(self):
        self.sessions = []
        self._hashes = {}
        self.record = {}            # (group, tick) -> {slot: hash}, kept for tests

    def session(self):
        s = LocalSession(self, len(self.sessions))
        self.sessions.append(s)
        return s

    def deliver(self, sender, msg):
        wire = json.loads(json.dumps(msg))
        for s in self.sessions:
            if s is not sender:
                s._game.append(wire)

    def note_hash(self, sender, tick, h, group):
        book = self._hashes.setdefault((group, tick), {})
        book[sender.slot] = h
        self.record.setdefault((group, tick), {})[sender.slot] = h
        if len(set(book.values())) > 1:
            for s in self.sessions:
                s._events.append({"type": "desync", "tick": tick})
            self._hashes.pop((group, tick), None)


class LocalSession:
    role = "local"
    delay = 6

    def __init__(self, hub, slot):
        self.hub, self.slot = hub, slot
        self._game, self._events = [], []

    def send_game(self, msg):
        self.hub.deliver(self, msg)

    def take_game(self):
        out, self._game = self._game, []
        return out

    def poll(self):
        out, self._events = self._events, []
        return out

    def report_hash(self, tick, h, group=0):
        self.hub.note_hash(self, tick, h, group)

    def close(self):
        pass


def wander(slot):
    """Deterministic 'player input': wander and shoot at a rhythm that depends on the slot."""
    def capture(tick):
        return Action(move_x=(1.0 if (tick // 25 + slot) % 3 else -1.0),
                      move_y=(1.0 if (tick // 40 + slot) % 2 else -1.0),
                      aim_x=1.0, aim_y=0.0, fire=(tick + slot * 7) % 30 < 6, interact=(tick % 90 == slot))
    return capture


def idle(tick):
    return Action()


class Cluster:
    """N machines playing one match over the fake network."""

    def __init__(self, spec, players=None, captures=None, delay=6):
        """`spec` may be a LevelSpec or a function making one: give each machine its own copy, as
        real machines have, so state held in the level's objects can't leak between them."""
        make = spec if callable(spec) else (lambda: spec)
        players = players or make().player_count
        self.hub = Hub()
        self.games = []
        sessions = [self.hub.session() for _ in range(players)]
        for slot, session in enumerate(sessions):
            capture = (captures or {}).get(slot, wander(slot))
            self.games.append(MPGame(session, make(), slot, players, capture, delay=delay))

    def pump_all(self):
        for g in self.games:
            g.pump()

    def run(self, until, max_rounds=20000):
        """Round-robin the machines (each may simulate at most one tick per round) until `until()`.
        Returns False if nobody could move for a long time (a deadlock)."""
        idle_rounds = 0
        for _ in range(max_rounds):
            if until():
                return True
            moved = False
            for g in self.games:
                g.pump()
                if g.step_once():
                    moved = True
            idle_rounds = 0 if moved else idle_rounds + 1
            if idle_rounds > 50 and not any(g.paused for g in self.games):
                return False
            if idle_rounds > 50:
                return until()
        return until()

    def run_until_tick(self, slot, tick, **kw):
        return self.run(lambda: self.games[slot].world.tick >= tick, **kw)
