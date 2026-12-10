"""Registry of available levels.

Built-in levels are code: one file per level (built from level_objects.py
+ objectives.py primitives) and one line in LEVELS below. Levels saved by
the level maker are JSON files in user_levels/ and are discovered
automatically by all_levels() -- no engine or registry changes needed
either way."""
import armory_breach
import level_doc

LEVELS = {
    "armory_breach": armory_breach.build,
}

USER_PREFIX = "user:"


def all_levels():
    """Every level key -> builder: built-ins first, then saved user levels
    (re-scanned each call, so a level saved a moment ago is already here)."""
    levels = dict(LEVELS)
    for stem, path, _name in level_doc.list_user_levels():
        levels[USER_PREFIX + stem] = (lambda path=path: level_doc.load_level_spec(path))
    return levels
