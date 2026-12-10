"""One player's side of a multiplayer match.

Every machine runs its own World. Everything a machine knows about the other
players comes from the SHARED LOG (mplog.py): their runs, replayed as ghosts.
This class keeps that picture up to date and decides when this machine may
simulate the next tick.

    publish   our own inputs go into our run, a few ticks AHEAD of the tick
              being simulated, and out to everyone in small batches
    wait      we won't simulate tick T until every player in our synchronous
              group has published theirs for T (that is lockstep, and it is
              the only waiting there is)
    pause     we stop simulating and leave the group; everyone else sees us
              vanish where our record ends
    unpause   we carry on with the others as ghosts
    jump      the ordinary time-travel jump of our own timeline, rebuilt from a
              frozen snapshot of the log; our old run ends, a new one starts

What this draft does NOT do yet (see MULTIPLAYER_DESIGN.md): merging
players back into a synchronous group, and orphaned timelines across players.
"""
from __future__ import annotations
import contextlib
import time

import constants as C
import mplog
import net
from actions import Controller
from mplog import Run, SharedLog
from world import World


class RunController(Controller):
    """Drives this player's pawn from their own published run."""

    def __init__(self, run):
        self.run = run

    def get_action(self, tick, world, pawn):
        return self.run.recording.action_at(tick)


class MPGame:
    def __init__(self, session, spec, slot, players, capture, delay=net.INPUT_DELAY):
        """`capture(tick)` reads this player's controls (the argument is the tick the input is for)."""
        self.session, self.me, self.players, self.capture, self.delay = session, slot, players, capture, delay
        self.world = World(spec, local_slot=slot, player_count=players)
        self.log = SharedLog()
        spawns = spec.all_player_spawns()
        ammo, inventory = World._starting_kit(spec)
        for p in range(players):                    # everyone begins together, in group 0
            self.log.add_run(Run(p, 0, 0, 0, spawns[p], spec.player_hp, ammo, inventory, group=0))
        self.own_run = self.log.runs[(slot, 0)]
        self.world.foreign_runs = self.log.others(slot)
        self.world.live_pawn.controller = RunController(self.own_run)
        self.world.live_pawn.run_no = 0
        self.unsent = []
        self.unsent_from = 0
        self.paused = False
        self.view = None                            # frozen run extents while paused
        self._groups = 0
        self.ended = None                           # a reason, once the match is over for us
        self.desync_tick = None
        self.stalled_for = 0.0
        self.note_since = None
        self._goals_sent = set()
        self._defeat_sent = False

    # ------------------------------------------------------------ groups and waiting
    def _new_group(self):
        self._groups += 1
        return (self.me + 1) * 1_000_000 + self._groups

    def _group_mates(self):
        """Foreign runs of players we are playing in lockstep with right now."""
        w = self.world
        return [r for r in w.foreign_runs
                if r.live and r.group == self.own_run.group and r.key not in w.foreign_vanished]

    def blocking(self):
        """Group members whose input for the current tick hasn't arrived."""
        t = self.world.tick
        return [r for r in self._group_mates() if r.start_tick <= t and r.extent <= t]

    @property
    def synchronous(self):
        return bool(self._group_mates())

    # ------------------------------------------------------------ publishing our inputs
    def _feed(self):
        """Keep our run `delay` ticks ahead of the world when others are waiting on us."""
        ahead = self.delay if self.synchronous else 0
        need = self.world.tick + ahead
        run = self.own_run
        while run.extent <= need:
            tick = run.extent
            action = net.quantize_action(self.capture(tick))
            if not self.unsent:
                self.unsent_from = tick
            run.add(tick, action)
            self.unsent.append(action)

    def _flush(self, force=False):
        if self.unsent and (force or len(self.unsent) >= net.FLUSH_TICKS):
            self.session.send_game(mplog.msg_run_actions(self.own_run, self.unsent_from, self.unsent,
                                                         self.world.tick))
            self.unsent = []
        self.log.now[self.me] = self.world.tick

    # ------------------------------------------------------------ receiving
    def pump(self):
        for msg in self.session.take_game():
            self._apply(msg)
        for event in self.session.poll():
            kind = event.get("type")
            if kind == "desync":
                self.desync_tick = event["tick"]
            elif kind in ("player_left", "_closed") and not self.ended and not self.world.game_over:
                self.ended = ("A player left, so the match has ended." if kind == "player_left"
                              else "The connection to the host was lost.")

    def _apply(self, msg):
        kind = msg["type"]
        if kind in ("run_start", "run_actions", "run_end", "pause", "unpause"):
            run = self.log.apply(msg)
            if kind == "run_start" and run is not None:
                self.world.foreign_runs = self.log.others(self.me)
        elif kind == "goal":
            objective = self.world.objectives[msg["obj"]]
            if hasattr(objective, "_reached"):
                objective._reached.add(msg["p"])
            self.world._check_win_loss()
        elif kind == "defeat":
            self._defeat_sent = True                # already announced; don't echo it back
            self.world.game_over, self.world.victory = True, False

    # ------------------------------------------------------------ stepping
    def step_once(self):
        """Simulate one tick if we're allowed to. Returns True if the world advanced."""
        w = self.world
        if self.paused or w.game_over or self.ended:
            return False
        self._feed()
        self._flush()
        if self.blocking():
            return False
        before = w.tick
        w.step(C.DT)
        if w.tick == before:
            return False                            # a notification is up (World.step refuses meanwhile)
        self._after_step()
        return True

    def _after_step(self):
        w = self.world
        self.log.now[self.me] = w.tick
        for index, objective in enumerate(w.objectives):
            reached = getattr(objective, "_reached", None)
            if reached is not None and self.me in reached and index not in self._goals_sent:
                self._goals_sent.add(index)
                self.session.send_game({"type": "goal", "p": self.me, "obj": index})
        if w.game_over and not w.victory and not self._defeat_sent:
            self._defeat_sent = True
            self.session.send_game({"type": "defeat", "p": self.me})
        if w.tick % net.HASH_INTERVAL == 0 and self.synchronous:
            self.session.report_hash(w.tick, net.world_state_hash(w), self.own_run.group)

    # ------------------------------------------------------------ pause, unpause, jump
    def pause(self):
        if self.paused:
            return
        self._flush(force=True)
        self.paused = True
        self.view = self.log.snapshot_extents(self.me)
        self.own_run.group = self._new_group()      # leaving whatever synchronous group we were in
        self.session.send_game(mplog.msg_pause(self.me, self.world.tick, self.own_run.group))

    def unpause(self):
        if not self.paused:
            return
        self.paused = False
        self.view = None
        self.session.send_game(mplog.msg_unpause(self.me, self.world.tick, self.own_run.group))

    @contextlib.contextmanager
    def preview_view(self):
        """While scrubbing, the world looks at the frozen snapshot taken when we paused."""
        self.world.set_view(self.view if self.view is not None else self.log.snapshot_extents(self.me))
        try:
            yield
        finally:
            self.world.set_view(None)

    def jump(self, target_tick=None, target_version_id=None):
        """Time-travel: the ordinary jump of our own timeline, but the other players' ghosts come
        from the snapshot of the log taken at this moment (a player in the future has to go back
        to see what players in the past did). Returns True if the jump happened."""
        w = self.world
        snapshot = self.view if self.view is not None else self.log.snapshot_extents(self.me)
        end_tick, old_run, old_version = w.tick, self.own_run, w.timeline.current_version
        self._flush(force=True)
        w.set_view(snapshot)
        try:
            w.request_jump(target_version_id=target_version_id, target_tick=target_tick)
        finally:
            w.set_view(None)
        version = w.timeline.current_version
        if version is old_version and w.tick == end_tick:
            return False
        old_run.truncate(end_tick)
        old_run.live = False
        self.session.send_game(mplog.msg_run_end(old_run, end_tick))
        run_no = max(r.run_no for r in self.log.runs_of(self.me)) + 1
        run = Run(self.me, run_no, version.version_id, version.start_tick, version.spawn_position,
                  version.starting_hp, version.starting_ammo, version.starting_inventory,
                  group=self._new_group())
        version.run_no = run_no
        w.live_pawn.run_no = run_no
        w.live_pawn.controller = RunController(run)
        self.log.add_run(run)
        self.own_run = run
        self.session.send_game(mplog.msg_run_start(run))
        self.unsent, self.unsent_from = [], run.start_tick
        self.paused, self.view = False, None
        return True

    # ------------------------------------------------------------ reading state
    def frontier(self):
        return max(self.log.frontier(), self.world.tick)

    def notification_tick(self):
        """Messages can't pause a shared game by waiting for a click, so they fade after a few
        seconds. Call once per frame; returns True if the world should now be allowed to move."""
        if not self.world.notification_queue:
            self.note_since = None
            return True
        now = time.monotonic()
        if self.note_since is None:
            self.note_since = now
        if now - self.note_since > 4.0:
            self.world.dismiss_notification()
            self.note_since = None
        return False
