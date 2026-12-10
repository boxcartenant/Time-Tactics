# Time-Tactics
Time tactics plans to be a synchronous/asynchronous time-travel puzzle game, oriented toward user-levels. It's mostly vibe-code, but I wrote a little bit of it myself, and I've been building this in small parts: checking/testing as I go, and requiring detailed modifications from the AI writer.

The game revolves around synchronized activation of various objects to open gates, release bad guys, and get weapons or keys. There are a lot of customization options for bad guys and NPCs, including custom pathing, targeting options, friendly fire, ammo, hp, etc.. There are several puzzle objects and different kinds of guns.

A level can be configured for different win conditions: the player reaching a certain location, all players reaching the location, an NPC reaching a location, or all enemies being defeated, or a combination of these. Levels can be lost by player death, NPC death, or enemies reaching a location. 

Items like weapons and keys ("ingredients" for combination locks) can be duplicated in a limited fashion by time traveling with them. You can queue up shots with no weapon equipped, pick up a weapon, travel back in time and drop it off for your past self, and then watch your past self shoot the queued shots.

In multiplayer, the players can desynchronize by traveling to different times. In this event, the players in the past will see the future player's actions replayed while they are actively changing the past, and if the future player time travels back, his old future will be lost. Timelines (and automated "versions" of the player from other times) can be orphaned by failure to perform certain kinds of actions, resulting in those versions disappearing and actions taken on those timelines by players still playing them becoming inaccessible to the other players. 

Shots and HP changes propagate from past-versions to future-versions real-time and stay with you when you time travel. So, if you are at low health, and you want to get healed, the way to do it is to protect your past self.

This game was inspired by terkoiz "time fight" video on youtube. While it clearly does not copy the same time-travel mechanics featured in the video, you could hypothetically make an enemy with a lot of health, path it and set a lose-condition on its reaching some zone, and then make the player complete puzzles to get guns with enough ammo to kill it, and then time travel over and over to make enough copies of yourself to kill it quickly before it reaches the destination.

Start main.py to run the game.

Multiplayer is untested and the code for it is a work in progress. There are still several known bugs and planned features, but the game is tested and basically playable as a single-player sandbox.

This code was built flat (just one folder). Not very pretty, but I had a good reason for it!

Here are some screenshots:

Scrubbing time on a level with a bunch of puzzle elements I was using for testing:
<img width="1200" height="790" alt="Screenshot 2026-12-10 144313" src="https://github.com/user-attachments/assets/c1098b2b-b53f-4e45-9f3d-88385f7fe6de" />

Same level; this is the menu:
<img width="1197" height="826" alt="Screenshot 2026-12-10 144320" src="https://github.com/user-attachments/assets/b2260a6c-0a94-4bf1-9b07-555570cff47b" />

Here's a level I made to test a large battle with lots of enemies and NPCs fighting each other.
<img width="1193" height="822" alt="Screenshot 2026-12-10 145542" src="https://github.com/user-attachments/assets/dce95187-6e8e-430c-a17e-eb478a1d49a7" />

Here's the level maker, showcasing the graphical representation of corequisite and consequent logic options for gate objects.
<img width="1497" height="866" alt="Screenshot 2026-12-10 145810" src="https://github.com/user-attachments/assets/19f193cd-68e2-4bba-b258-8a4f1e68cee3" />
When prerequisite objects are activated, they enable the subject (like, you might have to activate a terminal to enable a platform).
Corequisite means that the two objects have to be activated at the same time to trigger the consequent object.
Consequent points to something which will change state: a door will open; a kill-gate will turn off; a text notification will appear; or a time-freeze will stop all enemy activity for a short time.

And here's the levelmaker, showcasing enemy customization options: you can set its health, movespeed, weapon info, movement strategy, shooting patterns, and friendly fire. If you give the enemy multiple weapons, he'll switch when he runs out of ammo with the first ones.
<img width="1250" height="695" alt="Screenshot 2026-12-10 150150" src="https://github.com/user-attachments/assets/343f89d0-59f2-4746-b372-e89fd4fa636a" />

