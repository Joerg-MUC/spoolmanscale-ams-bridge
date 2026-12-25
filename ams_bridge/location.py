"""Keeps the Spoolman location and slot of the spools on the printers that ask for it.

`set_location` maintains the spool's `location` (the printer's name), `set_slot` the extra field
`slot` (the tray inside that printer: T1, A2, Ext). Both are switches of their own.

- A spool that has held a tray for `settle_s` gets the printer's name and the tray's slot, when it
  does not have them yet. That covers a spool the printer names by itself (a Bambu chip) as well as
  one assigned on the scale. The check is repeated every `recheck_s`.
- A spool that was on a printer with `set_location` and is in no tray of any printer any more for
  `settle_s` is set to `default_location`, but only when its location is still the name of the printer
  it was registered on. Any other location (put there by hand, or the name of another printer) is left
  alone. Without `default_location` nothing is reset.
- A slot the bridge wrote is removed when the spool has left that printer for `settle_s`, but only
  while it still reads as the bridge wrote it. A slot put there by hand is replaced only when the
  spool is loaded into a printer.
- A printer with a single tray has no slot. A spool loaded there loses the slot it had.

A spool is "gone" only when the printer it was registered on answers, so an offline printer never
loses its own spools. A printer without the switches is not changed, but its trays count as "still
on a printer". What was written is kept in a small file next to the config, so a spool that left
while the bridge was down is dealt with after the restart.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .events import Events
from .inventory import slot_value

EXTERNAL_IDS = (254, 255)          # the ids of the external spool holder in the Bambu shape
BAMBU_HT_FIRST = 128               # unit ids of the AMS HT


def tray_count(snap: Dict[str, Any]) -> int:
    return sum(len(u.get("tray", []) or []) for u in snap.get("ams", []) or []) + len(snap.get("vt_tray", []) or [])


def slot_label(kind: str, ams_id: int, tray_id: int, external: bool = False) -> str:
    """The name of a tray as the printer's own user knows it."""
    if external:
        return "Ext"
    if kind.startswith("u1"):
        return "T%d" % (tray_id + 1)                  # tool heads, counted from 1 like on the printer
    if kind == "bambu":
        if ams_id >= BAMBU_HT_FIRST:
            return "HT%d" % (ams_id - BAMBU_HT_FIRST + 1)
        return "%s%d" % (chr(ord("A") + ams_id), tray_id + 1)
    return str(ams_id * 4 + tray_id + 1)              # Klipper: slots are shown in units of four


def slot_of(kind: str, snap: Dict[str, Any], ams_id: int, tray_id: int) -> Optional[str]:
    """The slot of one tray, None on a printer with a single tray."""
    if tray_count(snap) < 2:
        return None
    return slot_label(kind, ams_id, tray_id, external=ams_id in EXTERNAL_IDS)


def places_in(kind: str, snap: Dict[str, Any]) -> Dict[int, Optional[str]]:
    """Spool id -> slot of the tray that holds it, for the trays of a status document."""
    single = tray_count(snap) < 2
    found: Dict[int, Optional[str]] = {}
    for unit in snap.get("ams", []) or []:
        for tray in unit.get("tray", []) or []:
            if tray.get("spool_id"):
                label = slot_label(kind, int(unit.get("id", 0)), int(tray.get("id", 0)))
                found[int(tray["spool_id"])] = None if single else label
    for tray in snap.get("vt_tray", []) or []:
        if tray.get("spool_id"):
            found[int(tray["spool_id"])] = None if single else "Ext"
    return found


def spools_in(snap: Dict[str, Any]) -> Set[int]:
    """The ids of the spools in the trays of a status document."""
    return set(places_in("", snap))


class LocationWatcher(threading.Thread):
    def __init__(self, printers: List[Any], inventory: Any, events: Events, default_location: Optional[str] = None,
                 poll_s: float = 5.0, settle_s: float = 15.0, recheck_s: float = 600.0,
                 clock: Callable[[], float] = time.time, state_path: str = ""):
        super().__init__(daemon=True, name="location-watcher")
        self.printers = [p for p in printers if not p.virtual]
        self.managed = [p for p in self.printers if p.set_location or getattr(p, "set_slot", False)]
        self.inventory = inventory
        self.events = events
        self.default_location = default_location
        self.poll_s, self.settle_s, self.recheck_s = poll_s, settle_s, recheck_s
        self.clock = clock
        self.state_path = state_path
        self.stop_flag = threading.Event()
        self._since: Dict[Tuple[int, int, str], float] = {}   # (printer, spool, slot) -> first seen there
        self._checked: Dict[Tuple[int, int, str], float] = {} # the same -> last time Spoolman was verified
        self._known: Dict[int, str] = {}                      # spool -> printer its location was set for
        self._slots: Dict[int, Tuple[str, str]] = {}          # spool -> (printer, slot) as written
        self._gone: Dict[int, float] = {}                     # spool -> since when it is in no tray
        self._slot_gone: Dict[int, float] = {}                # spool -> since when it left the slot's printer
        self._save_lock = threading.Lock()
        self._saved = ""
        self._load()

    def run(self) -> None:
        while not self.stop_flag.wait(self.poll_s):
            try:
                self.step()
            except Exception as e:                            # the thread must not die on one bad read
                self.events.add("Location: error %s: %s" % (type(e).__name__, e))

    def stop(self) -> None:
        self.stop_flag.set()

    def register(self, spool: int, printer_name: str) -> None:
        """Called when a spool was assigned on a printer: it counts as registered there from now on, even if it
        is replaced before it has been in the tray for `settle_s`."""
        self._known[spool] = printer_name
        self._gone.pop(spool, None)
        self._save()

    def assigned(self, p: Any, spool: int, ams_id: int, tray_id: int) -> None:
        """Writes the slot right after an assignment on the scale."""
        self._slot_gone.pop(spool, None)
        if not self._ensure_slot(p, spool, slot_of(p.kind, p.snapshot(), ams_id, tray_id)):
            self.events.add("Could not set the slot of spool %d" % spool)
        self._save()

    # -- one pass

    def step(self) -> None:
        now = self.clock()
        snaps = {p.id: p.snapshot() for p in self.printers}
        elsewhere: Set[int] = set()
        for snap in snaps.values():                           # an offline printer keeps its last known trays
            elsewhere |= spools_in(snap)
        self._watch_trays(now, snaps)
        by_name = {p.full_name: p for p in self.printers}
        self._leave_locations(now, snaps, by_name, elsewhere)
        self._leave_slots(now, snaps, by_name)
        self._save()

    def _watch_trays(self, now: float, snaps: Dict[int, Dict[str, Any]]) -> None:
        present: Set[Tuple[int, int, str]] = set()
        for p in self.managed:
            if not snaps[p.id].get("connected"):
                continue
            for spool, slot in places_in(getattr(p, "kind", ""), snaps[p.id]).items():
                key = (p.id, spool, slot or "")
                present.add(key)
                since = self._since.setdefault(key, now)
                if now - since < self.settle_s or now - self._checked.get(key, -1e12) < self.recheck_s:
                    continue
                done = True
                if p.set_location:
                    done = self._ensure(p, spool)
                    if done:
                        self._known[spool] = p.full_name
                if getattr(p, "set_slot", False):
                    done = self._ensure_slot(p, spool, slot) and done
                if done:
                    self._checked[key] = now
        for key in [k for k in self._since if k not in present]:      # left the tray (or the printer is offline)
            if snaps[key[0]].get("connected"):
                del self._since[key]
                self._checked.pop(key, None)

    def _leave_locations(self, now: float, snaps, by_name, elsewhere: Set[int]) -> None:
        for spool, name in list(self._known.items()):
            home = by_name.get(name)
            if home is None:                                  # the printer was removed or renamed: cannot tell
                self._known.pop(spool, None)
                continue
            if spool in elsewhere or not snaps[home.id].get("connected"):
                self._gone.pop(spool, None)
                continue
            since = self._gone.setdefault(spool, now)
            if now - since >= self.settle_s and self._leave(spool, name):
                self._known.pop(spool, None)
                self._gone.pop(spool, None)

    def _leave_slots(self, now: float, snaps, by_name) -> None:
        for spool, (name, slot) in list(self._slots.items()):
            home = by_name.get(name)
            if home is None:
                self._slots.pop(spool, None)
                continue
            if not snaps[home.id].get("connected") or spool in spools_in(snaps[home.id]):
                self._slot_gone.pop(spool, None)
                continue
            since = self._slot_gone.setdefault(spool, now)
            if now - since >= self.settle_s and self._clear_slot(spool, name, slot):
                self._slot_gone.pop(spool, None)

    # -- the writes

    def _ensure(self, p: Any, spool: int) -> bool:
        """The spool's location is the printer's name. False when Spoolman could not be asked or written."""
        status, doc = self.inventory.spool(spool, fresh=True)
        if status == "missing":
            return True                                       # a spool Spoolman does not know: nothing to do
        if status != "ok" or doc is None:
            return False
        if (doc.get("location") or "") == p.full_name:
            return True
        old = doc.get("location") or ""
        if self.inventory.set_location(spool, p.full_name):
            self.events.add("Location of spool %d: %s -> %s" % (spool, old or "(empty)", p.full_name))
            return True
        self.events.add("Could not set the location of spool %d" % spool)
        return False

    def _ensure_slot(self, p: Any, spool: int, slot: Optional[str]) -> bool:
        """The spool's slot is that of its tray, none on a printer with a single tray."""
        status, doc = self.inventory.spool(spool, fresh=True)
        if status == "missing":
            return True
        if status != "ok" or doc is None:
            return False
        old = slot_value(doc)
        if old != (slot or ""):
            if not self.inventory.set_slot(spool, slot):
                return False
            self.events.add("Slot of spool %d: %s -> %s" % (spool, old or "(empty)", slot or "(empty)"))
        if slot:
            self._slots[spool] = (p.full_name, slot)
        else:
            self._slots.pop(spool, None)
        return True

    def _clear_slot(self, spool: int, printer_name: str, slot: str) -> bool:
        """The spool left the printer. True when its slot is dealt with, False to try again."""
        status, doc = self.inventory.spool(spool, fresh=True)
        if status == "down":
            return False
        if status == "ok" and doc is not None and slot_value(doc) == slot:    # else: written by somebody else
            if not self.inventory.set_slot(spool, None):
                return False
            self.events.add("Slot of spool %d removed (left %s %s)" % (spool, printer_name, slot))
        if self._slots.get(spool) == (printer_name, slot):
            self._slots.pop(spool, None)
        return True

    def _leave(self, spool: int, printer_name: str) -> bool:
        """The spool left the printer it was registered on. True when it is dealt with, False to try again."""
        if self.default_location is None:
            return True
        status, doc = self.inventory.spool(spool, fresh=True)
        if status == "down":
            return False
        if status == "missing" or doc is None:
            return True
        location = doc.get("location") or ""
        if location != printer_name:
            return True                                       # put there by hand, or the name of another printer
        if self.inventory.set_location(spool, self.default_location):
            self.events.add("Location of spool %d: %s -> %s (left the printer)" % (spool, location, self.default_location))
            return True
        self.events.add("Could not set the location of spool %d" % spool)
        return False

    # -- what was written, across restarts

    def _load(self) -> None:
        if not self.state_path or not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._known = {int(k): str(v) for k, v in (data.get("locations") or {}).items()}
            self._slots = {int(k): (str(v[0]), str(v[1])) for k, v in (data.get("slots") or {}).items()}
        except (OSError, ValueError, TypeError, AttributeError, IndexError) as e:
            self.events.add("Location: %s is not readable, starting empty (%s)" % (
                os.path.basename(self.state_path), type(e).__name__))

    def _save(self) -> None:
        if not self.state_path:
            return
        with self._save_lock:
            text = json.dumps({"locations": {str(k): v for k, v in sorted(list(self._known.items()))},
                               "slots": {str(k): list(v) for k, v in sorted(list(self._slots.items()))}})
            if text == self._saved:
                return
            try:
                with open(self.state_path + ".tmp", "w", encoding="utf-8") as f:
                    f.write(text + "\n")
                os.replace(self.state_path + ".tmp", self.state_path)
                self._saved = text
            except OSError as e:
                self.events.add("Location: %s cannot be written (%s)" % (
                    os.path.basename(self.state_path), type(e).__name__))
