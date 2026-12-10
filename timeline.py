"""Version and Timeline: the chain-of-attempts data model.

A Version is one "who's live" segment: when it started, where it spawns,
its Recording, and -- once sealed -- when/where it jumped to. Each
Version also stores `required_markers`: a snapshot of the ledger at the
moment its parent created it, i.e. what a future retake of the parent
must reproduce (a superset is fine, order doesn't matter) for this
Version and everything descended from it to survive.

Three kinds of per-version state propagate forward, and they use two
different mechanisms:

HP and ammo are numbers that propagate CONTINUOUSLY: `starting_hp` /
`starting_ammo` are fixed once, at creation, from the parent's value at
that moment; `hp_at_jump` / `ammo_at_jump` get (re)recorded every time
this version's window actually ends, whether that's the live player
jumping or a ghost's window running out, and World compares the fresh
value against the previous one and propagates the difference forward
immediately -- see World._finalize_hp / _finalize_ammo.

Inventory (weapons) propagates via a SWEEP triggered by the live
player's own jump, not continuously -- picking something up as a ghost
doesn't retroactively equip anyone else mid-pass. Beyond that, a swept
change doesn't even become gameplay-visible immediately: it lands in
`pending_starting_inventory`, and only gets promoted to the real
`starting_inventory` the next time the player jumps to a tick strictly
before this version's own start_tick. This is what keeps scrubbing
consistent -- while the player is looking at (or landing at) a tick
at-or-after t1, this version's run has already been observed/committed
with its old inventory, so it keeps using that; only rewinding past t1
gives it a genuine chance to start over with the new information.
`inventory_propagated` tracks the last value actually swept from this
version (regardless of pending/committed status), so the sweep can tell
what's new. See World._sweep_inventory / _commit_pending_inventory.

Timeline just owns the set of all currently-valid Versions and the
tree-pruning operation. World is what actually drives ticks and decides
when a jump happens -- Timeline doesn't know about ticks advancing in
real time at all.
"""
import itertools
from collections import Counter

_version_ids = itertools.count(1)


def _ammo_dict(value):
    """Rounds per weapon. A bare int is the old single (pistol) pool."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    return {"pistol": value}


class Version:
    def __init__(self, start_tick, parent, spawn_position, starting_hp, starting_ammo,
                 starting_inventory=None, required_markers=frozenset()):
        self.version_id = next(_version_ids)  # internal identity, never reused/displayed
        self.depth = 1 if parent is None else parent.depth + 1
        self.start_tick = start_tick
        self.parent = parent
        self.spawn_position = spawn_position
        self.required_markers = required_markers
        self.recording = None  # set by World when this version becomes live
        self.jump_tick = None
        self.target_tick = None
        self.markers_at_jump = frozenset()

        self.starting_hp = starting_hp
        self.hp_at_jump = None

        self.starting_ammo = _ammo_dict(starting_ammo)   # weapon -> rounds (None = unlimited)
        self.ammo_at_jump = None

        # Everything carried through time, as COUNTS (two rifles = {"rifle": 2}):
        # weapon names, and "ingredient:<color>" for ingredients.
        self.starting_inventory = Counter(starting_inventory or {})
        self.inventory_at_jump = None       # raw snapshot, recorded whenever this window ends
        self.inventory_propagated = Counter()    # last outcome actually swept forward to the child
        self.pending_starting_inventory = None   # swept but not yet committed -- see module docstring

        # Set when a ghost of this version's PARENT was seen to finish with LESS
        # (or other) than this version was born holding -- more is fine, less
        # breaks the chain -- i.e. this version's premise was contradicted
        # by events. It, and everything after it, then stops
        # appearing as a ghost anywhere except in its own lineage. See
        # Timeline.is_orphaned and World._sync_active_ghosts.
        self.orphaned = False

        self.child = None

    @property
    def label(self):
        return f"V{self.depth}"

    def __repr__(self):
        return f"<Version {self.label} start={self.start_tick} jump={self.jump_tick}>"


class Timeline:
    def __init__(self, root_spawn_position, root_starting_hp, root_starting_ammo):
        self.root = Version(start_tick=0, parent=None, spawn_position=root_spawn_position,
                             starting_hp=root_starting_hp, starting_ammo=root_starting_ammo)
        self.current_version = self.root
        self.all_versions = [self.root]

    def version_with_start_tick(self, tick, exclude=None):
        for v in self.all_versions:
            if v.start_tick == tick and v is not exclude:
                return v
        return None

    def version_with_id(self, version_id):
        for v in self.all_versions:
            if v.version_id == version_id:
                return v
        return None

    def create_child(self, parent, start_tick, spawn_position, starting_hp, starting_ammo,
                      starting_inventory=None):
        child = Version(
            start_tick=start_tick,
            parent=parent,
            spawn_position=spawn_position,
            starting_hp=starting_hp,
            starting_ammo=starting_ammo,
            starting_inventory=starting_inventory,
            required_markers=parent.markers_at_jump,
        )
        # The child was just born holding exactly what the parent ended with,
        # so that outcome counts as already propagated: later sweeps move
        # only *differences*, never the whole inventory again (which, with
        # counts, would double it).
        parent.inventory_propagated = Counter(starting_inventory or {})
        self.all_versions.append(child)
        return child

    def prune_subtree(self, version):
        """Permanently discards `version` and everything descended from
        it. No undo -- matches 'permanently overwrites any future
        branches beyond that point.' Anything time-copied through this
        version (items propagated onto it) is discarded along with it,
        since that state only ever lived on the Version object itself."""
        stack = [version]
        while stack:
            v = stack.pop()
            if v.child is not None:
                stack.append(v.child)
            if v in self.all_versions:
                self.all_versions.remove(v)

    def sealed_versions(self):
        """Versions available to jump to from the sidebar: anyone who's
        been sealed (has a defined [start, jump) window), excluding the
        currently-live one."""
        return [v for v in self.all_versions
                if v is not self.current_version and v.jump_tick is not None]

    def path_from_root(self, version):
        """Root-to-version chain, inclusive, as a list."""
        path = []
        v = version
        while v is not None:
            path.append(v)
            v = v.parent
        path.reverse()
        return path

    def is_orphaned(self, version):
        """True if this version, or anything it descends from, had its
        premise contradicted (see Version.orphaned)."""
        v = version
        while v is not None:
            if v.orphaned:
                return True
            v = v.parent
        return False

    def lineage_ids(self, version):
        """Ids of `version` and every ancestor: the versions that are part
        of the history leading to it, and so always allowed to appear."""
        return {v.version_id for v in self.path_from_root(version)} if version is not None else set()

    _SNAPSHOT_FIELDS = ("jump_tick", "target_tick", "markers_at_jump", "hp_at_jump", "starting_hp",
                        "ammo_at_jump", "starting_ammo", "starting_inventory", "inventory_at_jump",
                        "inventory_propagated", "pending_starting_inventory", "orphaned", "child",
                        "required_markers")

    def snapshot_state(self):
        """Copy every Version's mutable bookkeeping so a speculative
        reconstruction (the scrubber preview) can be undone exactly."""
        import copy
        return (list(self.all_versions), self.current_version,
                {v.version_id: {f: copy.deepcopy(getattr(v, f)) if f != "child" else v.child
                                for f in self._SNAPSHOT_FIELDS} for v in self.all_versions})

    def restore_state(self, snap):
        versions, current, fields = snap
        self.all_versions[:] = versions
        self.current_version = current
        for v in versions:
            for name, value in fields[v.version_id].items():
                setattr(v, name, value)

    def ancestors_of(self, version):
        """Root-to-parent chain, EXCLUSIVE of version itself -- these are
        the only versions selectable for retake from version's own
        current run, since anything else is a descendant that (from
        this attempt's perspective) hasn't happened yet."""
        return self.path_from_root(version)[:-1]
