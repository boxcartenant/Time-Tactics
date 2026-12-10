"""Property schema: how an object declares which of its attributes a
level author may edit.

Every editable object type (a Door, an enemy's UnitSpec, a WeaponSpec,
a win region, ...) carries a class-level PROPERTIES list of Prop
entries. The editor's properties panel and the level save format are
both generic walkers over that list -- neither contains a per-type table
of options, so adding a property to an object definition makes it show up
in the panel and round-trip through save/load with no editor changes.

Kinds the editor knows how to render/serialize:
  int / float   numeric field (optional=True: blank means "engine default")
  bool          checkbox
  str           single-line text
  enum          dropdown over an Enum class (choices= narrows it)
  choice        dropdown over a plain list of strings
  color_index   the 8-color ingredient palette (0-7)
  recipe        {color_index: count} editor
  points        ordered list of (x, y) map points (waypoints)
  weapons       list of WeaponSpec sub-objects (each with its own PROPERTIES)
  unit_ref      a reference to another placed unit (picked on the map)
  flags         a subset of a fixed list of strings (checkbox each)

Hooks, all optional, looked up by name on the object:
  on_properties_changed()   called after any property edit (re-derive
                            sizes, repair now-invalid combinations, ...)
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable, Optional


@dataclass
class Prop:
    name: str                       # attribute name on the object
    label: str                      # shown in the panel
    kind: str
    min: Optional[float] = None
    max: Optional[float] = None
    optional: bool = False          # None allowed; shown blank
    enum: Any = None                # Enum class, for kind == "enum"
    choices: Any = None             # list, or callable(obj) -> list (narrows enum / defines choice)
    visible_if: Optional[Callable[[Any], bool]] = None
    help: str = ""
    labels: Any = None              # {value: display name} overriding the default prettified label
    item: Any = None                # class of the entries, for kind == "weapons"

    def label_for(self, value):
        if self.labels and value in self.labels:
            return self.labels[value]
        return pretty(value)

    def choice_list(self, obj):
        if self.choices is not None:
            return list(self.choices(obj)) if callable(self.choices) else list(self.choices)
        if self.enum is not None:
            return list(self.enum)
        return []


def properties_of(obj):
    """The Prop list an object (or class) declares, [] if none."""
    cls = obj if isinstance(obj, type) else type(obj)
    return list(getattr(cls, "PROPERTIES", []))


def visible_properties(obj):
    return [p for p in properties_of(obj) if p.visible_if is None or p.visible_if(obj)]


def set_property(obj, prop: Prop, value):
    setattr(obj, prop.name, value)
    notify_changed(obj)


def notify_changed(obj):
    hook = getattr(obj, "on_properties_changed", None)
    if callable(hook):
        hook()


def pretty(value) -> str:
    """Human-readable label for an enum member / identifier string."""
    name = getattr(value, "name", None)
    text = name if name is not None else str(value)
    return text.replace("_", " ").capitalize()
