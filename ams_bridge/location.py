"""Keeps the Spoolman location of the spools on the printers that have `set_location`.

For every printer with `set_location` the bridge watches the trays and the spool each one holds:

- A spool that has held a tray for `settle_s` gets the printer's name as its location, when it does not
  have it yet. That covers a spool the printer names by itself (a Bambu chip) as well as one assigned
  on the scale. The check is repeated every `recheck_s`.
- A spool that was on such a printer and is in no tray of any printer any more for `settle_s` is set
  to `default_location`, but only when its location is still the name of the printer it was registered
  on. Any other location (put there by hand, or the name of another printer) is left alone. Without
  `default_location` nothing is reset.

Nothing is decided on a printer that cannot be reached: a spool is "gone" only when every printer
answered, so an offline printer never makes its spools disappear. Printers without `set_location`
are not changed, but their trays count as "still on a printer". After a restart of the bridge a
spool that left while it was down is not reset.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .events import Events


def spools_in(snap: Dict[str, Any]) -> Set[int]:
    """The ids of the spools in the trays of a status document."""
    found = set()
    for unit in snap.get("ams", []) or []:
        for tray in unit.get("tray", []) or []:
            if tray.get("spool_id"):
                found.add(int(tray["spool_id"]))
    for tray in snap.get("vt_tray", []) or []:
        if tray.get("spool_id"):
            found.add(int(tray["spool_id"]))
    return found


class LocationWatcher(threading.Thread):
    def __init__(self, printers: List[Any], inventory: Any, events: Events, default_location: Optional[str] = None,
                 poll_s: float = 5.0, settle_s: float = 15.0, recheck_s: float = 600.0,
                 clock: Callable[[], float] = time.time):
        super().__init__(daemon=True, name="location-watcher")
        self.printers = [p for p in printers if not p.virtual]
        self.managed = [p for p in self.printers if p.set_location]
        self.inventory = inventory
        self.events = events
        self.default_location = default_location
        self.poll_s, self.settle_s, self.recheck_s = poll_s, settle_s, recheck_s
        self.clock = clock
        self.stop_flag = threading.Event()
        self._since: Dict[Tuple[int, int], float] = {}        # (printer, spool) -> when it was first seen there
        self._checked: Dict[Tuple[int, int], float] = {}      # (printer, spool) -> last time the location was verified
        self._known: Dict[int, str] = {}                      # spool -> name of the managed printer it is registered on
        self._gone: Dict[int, float] = {}                     # spool -> since when it is in no tray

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

    # -- one pass

    def step(self) -> None:
        now = self.clock()
        snaps = {p.id: p.snapshot() for p in self.printers}
        everyone = all(snaps[p.id].get("connected") for p in self.printers)
        elsewhere: Set[int] = set()
        for snap in snaps.values():
            elsewhere |= spools_in(snap)

        present: Set[Tuple[int, int]] = set()
        for p in self.managed:
            if not snaps[p.id].get("connected"):
                continue
            for spool in spools_in(snaps[p.id]):
                key = (p.id, spool)
                present.add(key)
                since = self._since.setdefault(key, now)
                if now - since >= self.settle_s and now - self._checked.get(key, -1e12) >= self.recheck_s:
                    if self._ensure(p, spool):
                        self._checked[key] = now
                        self._known[spool] = p.full_name
        for key in [k for k in self._since if k not in present]:      # left the tray (or the printer is offline)
            if snaps[key[0]].get("connected"):
                del self._since[key]
                self._checked.pop(key, None)

        if not everyone:                                      # somebody is offline: nothing counts as gone
            self._gone.clear()
            return
        for spool in list(self._known):
            if spool in elsewhere:
                self._gone.pop(spool, None)
                continue
            since = self._gone.setdefault(spool, now)
            if now - since >= self.settle_s and self._leave(spool, self._known[spool]):
                del self._known[spool]
                self._gone.pop(spool, None)

    # -- the two writes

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
