# Multiplayer design (draft 2a)

Status: **built and tested in simulation only** (in-memory and localhost networks). Nothing has
been run across real machines. Items marked **[assumption]** are my reading of the design notes and
are the first things to correct.

## The model in one paragraph

A **run** is one stretch of one player's life: a start tick, a spawn position and kit, then the
controls they pressed on every tick. Every player's runs go into one **shared log** replicated to all
machines. Every machine runs its **own world**: your pawn is driven by your own inputs; every other
player's runs replay as **ghosts**. Nothing but runs (small input records) travels the network; no
world state is ever sent. That is why the existing time-travel machinery carries over: a ghost is just a
recording, and another player's recording is no different from your own earlier life.

## Visibility: who sees what

| Rule from the notes | How it falls out |
|---|---|
| Players in the past see the future as they progress | A viewer behind a run sees it grow: the ghost reads the run as it is written |
| Players in the future must go back to see the past | A ghost **vanishes where the viewer's clock catches up with the end of the record**, and stays gone. Going back (a jump) rebuilds the world from the log as it is *now*, so the newer record shows |
| A paused player disappears for others | Their run stops growing, so everyone who reaches its end sees them vanish |
| Scrubbers don't update while paused | The scrubber works from a **frozen snapshot** of how much of each run was known when you paused; unpausing and pausing again takes a fresh one |
| Others' actions play out in *your* world | Each world is a function of the runs it contains. A run recorded in someone else's world is replayed in yours: if that makes the shot miss, that is the time-travel paradox, handled by the existing marker/inventory premise rules |

A jump (or scrub) uses `World.set_view(snapshot)` so the replay is stable while it runs. A run that
did not exist at the snapshot is invisible to it.

## Groups: the only waiting

Players who started together are in one **group** and play in lockstep: nobody simulates tick T until
every group-mate's input for T has arrived (inputs are published `INPUT_DELAY` = 6 ticks ahead, in
batches of 3). **Pausing, unpausing and jumping each give you a group of your own**, which is all it
takes to become asynchronous: nobody waits for you any more and you wait for nobody.

World agreement is checked by hashing the world every half second and comparing players who report the
same (group, tick). A difference raises "drifted out of sync".

## Scoring

* **Win zone** `Players needed` (0 = all). Reaching is **remembered** per player and shared as a `goal`
  message, so it counts wherever that player's world is. Never asks for more than the players present.
* **Defeat**: any player's death is announced (`defeat`) and ends the match for everyone.
* Starting short-handed is allowed (host's choice). Slots are renumbered to be consecutive at start;
  the first N start positions are used. **[assumption]** "N of M" win needs are capped at N.

## What is NOT built yet

1. **Merging** (the "snap within 1 s" rule). Players who go asynchronous currently stay so.
   *Proposed design*: a merge is a **barrier + rebuild**. The host picks a join tick a little ahead of
   everyone, all members run to it and stop, then every member rebuilds its world from tick 0 using the
   *same snapshot of the log* and carries on in lockstep. Worlds are identical by construction (they are
   functions of the same runs). Cost: one fast-forward per merge on each machine; if the merged world
   differs from what a member had been experiencing, their pawn can end up elsewhere (that is the
   ordinary ghost paradox). Jumper-only rebuilds would be cheaper but cannot guarantee agreement.
2. **Orphans across players, orphaned worlds, and the frontier after erasure.** The within-player rules
   (premise checks, hiding orphaned versions, "more is fine, less breaks the chain") all still run,
   per machine, in a world that now contains other players' ghosts, so a failure in one player's chain
   can cascade into another's *through the world* with no special code, as the notes ask. What is
   missing is the **shared** part: erasing an owner's orphaned runs from everyone's record when they
   jump, the frontier moving, and "orphaned worlds" that stop feeding the shared log.
3. **Retaking an earlier version** from the multiplayer pause screen (jump-to-tick works; the
   version sidebar is not wired in).
4. Reconnection: a player leaving ends the match.

## Assumptions for modest hardware

* **Cost is dominated by reconstruction.** A jump, scrub or merge replays the world from tick 0, so its
  time grows with how long the match has run (a few hundred microseconds a tick on a weak CPU: a
  ten-minute match is a noticeable pause). Nothing else is expensive. If this bites, the fix is
  periodic world snapshots to start replays from, not a faster replay.
* **Slow frames never fall behind silently**: at most 6 ticks are simulated per frame and at most a
  quarter second of catching up, so a stuttering machine slows *its own* game rather than spiralling.
* **Lockstep is as fast as its slowest member.** That is inherent. The 100 ms input delay and 3-tick
  batches are deliberately generous so that Wi-Fi jitter does not stall everyone. Only machines in the
  same group are coupled; a paused or jumped player is not.
* **Small messages**: an input is five numbers; ~20 messages a second per player in each direction.
* **No frame-rate assumptions**: nothing depends on drawing at 60 fps.
* **Cross-platform arithmetic** is the one risk I can't test. Trig functions can differ in the last
  digit between operating systems, which would show as a desync warning. Same OS on all machines
  avoids it.

## Where things live

| File | Role |
|---|---|
| `mplog.py` | `Run`, `SharedLog`, message builders (pure logic) |
| `mpgame.py` | one player's match: publishing, waiting, pause/unpause/jump |
| `world.py` | foreign runs as ghosts (`foreign_runs`, `set_view`, `_sync_foreign_ghosts`) |
| `net.py` | sockets, lobby, stage transfer, compact input codec, desync detection |
| `mp_ui.py` | screens and the match loop |
| `mpsim.py` | in-memory network for tests |
