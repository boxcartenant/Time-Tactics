# Multiplayer (LAN)

Up to 4 players on one local network, playing a stage together.

## Playing

**Make a multiplayer stage.** In the level maker, place a Player Start for
player 1 as usual, then add **Extra Player Start** pieces (up to 3). Players
are numbered in the order the starts were placed, and each shows in their own
color (P1 blue, P2 green, P3 amber, P4 violet). Every player begins with the
kit set on the main Player Start. A win zone has a **Players needed** field
(0 = all of them). Any player dying loses the level.

Save it. A stage with more than one player appears **only** in the
multiplayer list; single-player never shows it.

**Host.** Main menu → **Multiplayer** → pick the stage. A lobby opens for as
many players as the stage has, and shows **your address** (for example
`192.168.1.23`). Tell the other players. START lights up once everyone who is present has the stage;
you can start short-handed.

**Join.** Main menu → **Multiplayer** → **Join a game...** (the top item), type
the host's address, press Enter. If you don't have the stage, press
**Download stage** in the lobby; it's saved into your own `user_levels/`.

## The firewall

Only the host needs an inbound rule (TCP port **47077**). When you host, the
game checks for a rule named *Time Tactics LAN* and creates it if it's
missing.

- **Windows:** one UAC ("do you want to allow this app to make changes")
  prompt, once. The rule is permanent after that. Windows may also show its
  own "allow access" box the first time a program listens: allow it.
  If you decline, the lobby shows the exact `netsh` command to run in an
  Administrator prompt.
- **Linux:** if firewalld or ufw is active it tries `pkexec`; otherwise it
  tells you the `sudo` command. No firewall means nothing to do.
- **macOS:** the system asks the first time a player connects.

## How it works

Every machine runs its own copy of the world. Each player's controls are published as a *run*; other
players' runs replay in your world as ghosts. Players who started together wait for each other's
inputs (about 100 ms of delay, unnoticeable on a LAN); the moment someone **pauses or travels in
time** they are on their own and nobody waits for them. See `MULTIPLAYER_DESIGN.md` for the full
model and what is not built yet.

For the same reason **every computer must run exactly the same game files**: a join is refused with
"version mismatch" if the simulation code differs. Copy the whole folder to each machine.

## In a match

* **Space** pauses (the others carry on; you vanish from their view where your record ends).
  While paused: **Left/Right** scrub (Shift for faster), **Enter** travels to that moment, **Space**
  resumes.
* **Esc** leaves the match.
* A match can start with fewer players than the stage has; the host decides. If the stage cannot be
  won short-handed, that is up to the players.

## Not built yet

* Rejoining synchronous play after pausing or travelling (the "snap within a second" rule).
* Orphaned timelines across players and what they do to everyone else's record.
* Retaking an earlier life from the multiplayer pause screen.
* Chat, and reconnecting after a drop (a player leaving ends the match).

## Troubleshooting

| Symptom | What to check |
|---|---|
| "Couldn't reach ..." | Same network? Address exactly as shown on the lobby? Host lobby still open? |
| "version mismatch" | The two copies of the game differ: copy the same folder to both |
| "The lobby is full" | The stage's player count is fixed by its Player Starts |
| "Couldn't open the game port" | Another copy of the game is already hosting on this computer |
| Firewall line stays red | Run the command it shows in an Administrator prompt, or allow Python through Windows Defender Firewall |
| "drifted out of sync" | Likely different game files, or a Windows/Linux mix (trig functions can differ in the last digit). Use the same OS |
