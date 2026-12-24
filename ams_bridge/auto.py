"""Hand a freshly weighed spool to the next tray that gets loaded.

The scale cannot tell the bridge that a spool was weighed: the protocol only knows `assign`
for a fixed tray. So the bridge offers a virtual printer ("Auto") with one tray. Tapping
that tray on the scale sends `assign`, and the bridge keeps the spool as a note for a few seconds.
The tray shows the spool while the note waits and is empty otherwise. The next tray that goes from empty to loaded on a printer that
takes part (`auto: true`) gets the spool.

One note at a time: weighing the next spool replaces it.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from .adapters.base import Adapter, AdapterError, empty_tray, make_unit
from .events import Events

EXTERNAL_AMS = 255                      # the protocol's id of the external spool holder
BUSY_STATES = ("RUNNING", "PREPARE")      # a paused print takes part: that is where a runout spool is loaded

Key = Tuple[int, int, int]              # printer id, ams id, tray id


class AutoState:
    """The one spool the bridge is waiting to see loaded."""

    def __init__(self, window_s: float = 120.0, clock: Callable[[], float] = time.time,
                 on_expire: Optional[Callable[[int], None]] = None):
        self.window_s = float(window_s)
        self.clock = clock
        self.on_expire = on_expire
        self.generation = 0             # counts the notes, so the watcher notices a new one
        self.wake = threading.Event()
        self._lock = threading.Lock()
        self._spool: Optional[int] = None
        self._since = 0.0

    def arm(self, spool_id: int) -> None:
        with self._lock:
            self._spool = spool_id
            self._since = self.clock()
            self.generation += 1
        self.wake.set()

    def clear(self) -> Optional[int]:
        with self._lock:
            spool, self._spool = self._spool, None
        return spool

    def current(self) -> Optional[int]:
        """The waiting spool, None when there is none or its time ran out."""
        expired = None
        with self._lock:
            if self._spool is not None and self.clock() - self._since > self.window_s:
                expired, self._spool = self._spool, None
            spool = self._spool
        if expired is not None and self.on_expire:
            self.on_expire(expired)
        return spool

    def remaining_s(self) -> int:
        with self._lock:
            if self._spool is None:
                return 0
            return max(0, int(self.window_s - (self.clock() - self._since)))


class AutoAdapter(Adapter):
    """The virtual printer: one unit with one tray (0/0) that shows the waiting spool."""

    def __init__(self, state: AutoState, events: Events, inventory: Any = None):
        self.state = state
        self.events = events
        self.inventory = inventory      # for material and colour of the waiting spool

    def status(self) -> Dict[str, Any]:
        return {"ams_exists": True, "tray_now": 255, "gcode_state": "IDLE", "mc_percent": 0,
                "ams": [make_unit(0, [self._tray()])], "vt_tray": []}

    def _tray(self) -> Dict[str, Any]:
        tray = empty_tray(0)
        spool_id = self.state.current()
        if spool_id is None:
            return tray
        tray.update({"exists": True, "spool_id": spool_id})
        spool = self.inventory.spool(spool_id)[1] if self.inventory else None
        filament = (spool or {}).get("filament") or {}
        material = str(filament.get("material") or "")
        vendor = str((filament.get("vendor") or {}).get("name") or "")
        color = str(filament.get("color_hex") or "").lstrip("#").upper()
        if len(color) == 6:
            color += "FF"
        tray.update({"tray_type": material, "tray_sub_brands": (vendor + " " + material).strip()[:19],
                     "tray_color": color if len(color) == 8 else "00000000"})
        return tray

    @staticmethod
    def _check(ams_id: int, tray_id: int) -> None:
        if (ams_id, tray_id) != (0, 0):
            raise AdapterError(404, "tray %d/%d not found" % (ams_id, tray_id))

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        self._check(ams_id, tray_id)
        self.state.arm(spool_id)
        self.events.add("Auto: spool %d noted, waits %d s for a tray to be loaded" % (
            spool_id, int(self.state.window_s)))

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        self._check(ams_id, tray_id)
        spool = self.state.clear()
        if spool is not None:
            self.events.add("Auto: note for spool %d withdrawn" % spool)
        return spool


def tray_signature(tray: Dict[str, Any]) -> Tuple[str, ...]:
    """What tells one spool in a tray from another: material, colour and the chip's tags."""
    return tuple(str(tray.get(k, "") or "") for k in ("tray_type", "tray_color", "tray_uuid", "tag_uid"))


class AutoWatcher(threading.Thread):
    """Looks at the printers that take part while a spool is waiting.

    When the note is set, the state of all their trays is the baseline. A tray that then goes
    from empty to loaded (or whose spool is swapped) becomes the candidate. After `settle_s`
    the tray still holds a spool, and the printer is idle, the spool is assigned to it. The
    delay lets a printer that reads tags (U1 with SpoolLink, a Bambu AMS with chip) name the
    spool itself first.
    """

    def __init__(self, state: AutoState, printers: List[Any], assign: Callable[[Any, int, int, int], None],
                 events: Events, poll_s: float = 1.5, settle_s: float = 8.0,
                 clock: Callable[[], float] = time.time):
        super().__init__(daemon=True, name="auto-watcher")
        self.state = state
        self.printers = list(printers)
        self.assign = assign
        self.events = events
        self.poll_s = poll_s
        self.settle_s = settle_s
        self.clock = clock
        self.stop_flag = threading.Event()
        self._gen = -1
        self._baseline: Dict[Key, Tuple[bool, Tuple[str, ...]]] = {}
        self._cand: Optional[Dict[str, Any]] = None

    def run(self) -> None:
        while not self.stop_flag.is_set():
            idle = self.state.current() is None
            self.state.wake.wait(5.0 if idle else self.poll_s)
            self.state.wake.clear()
            try:
                self.step()
            except Exception as e:                      # the thread must not die on one bad read
                self.events.add("Auto: error %s: %s" % (type(e).__name__, e))

    def stop(self) -> None:
        self.stop_flag.set()
        self.state.wake.set()

    # -- one pass

    def _observe(self) -> Tuple[Dict[Key, Tuple[bool, Tuple[str, ...], Dict[str, Any]]], Set[int]]:
        """The trays of every printer that can be read and is idle, and the ids that were skipped."""
        seen: Dict[Key, Tuple[bool, Tuple[str, ...], Dict[str, Any]]] = {}
        skipped: Set[int] = set()
        for p in self.printers:
            try:
                doc = p.snapshot()
            except Exception:
                skipped.add(p.id)
                continue
            if not doc.get("connected") or doc.get("gcode_state") in BUSY_STATES:
                skipped.add(p.id)
                continue
            for unit in doc.get("ams", []):
                for tray in unit.get("tray", []):
                    seen[(p.id, int(unit["id"]), int(tray["id"]))] = (bool(tray.get("exists")),
                                                                       tray_signature(tray), tray)
            for tray in doc.get("vt_tray", []):
                seen[(p.id, EXTERNAL_AMS, int(tray["id"]))] = (bool(tray.get("exists")),
                                                                tray_signature(tray), tray)
        return seen, skipped

    def step(self) -> None:
        spool = self.state.current()
        if spool is None:
            self._baseline, self._cand, self._gen = {}, None, -1
            return
        seen, skipped = self._observe()
        if self._gen != self.state.generation:           # a new note: start from what is there now
            self._gen = self.state.generation
            self._baseline = {k: (v[0], v[1]) for k, v in seen.items()}
            self._cand = None
            return

        now = self.clock()
        if self._cand is not None:
            self._settle(spool, seen, skipped, now)
            if self.state.current() != spool:            # the note was used up by the settle
                for k, (exists, sig, _t) in seen.items():
                    self._baseline[k] = (exists, sig)
                return

        fresh = [k for k, (exists, sig, _t) in seen.items()
                 if exists and k in self._baseline
                 and (not self._baseline[k][0] or self._baseline[k][1] != sig)
                 and not (self._cand and self._cand["key"] == k)]
        for k, (exists, sig, _t) in seen.items():
            self._baseline[k] = (exists, sig)
        if not fresh:
            return
        if len(fresh) > 1 or self._cand is not None:
            self.events.add("Auto: more than one tray changed, nothing assigned (spool %d keeps waiting)" % spool)
            self._cand = None
            return
        key = fresh[0]
        self._cand = {"key": key, "since": now}
        self.events.add("Auto: tray %s loaded, spool %d is assigned in %d s unless the printer names it" % (
            self._describe(key), spool, int(self.settle_s)))
        if self.settle_s <= 0:
            self._settle(spool, seen, skipped, now)

    def _describe(self, key: Key) -> str:
        pid, ams_id, tray_id = key
        name = next((p.full_name for p in self.printers if p.id == pid), str(pid))
        return "%s %d/%d" % (name, ams_id, tray_id)

    def _settle(self, spool: int, seen, skipped: Set[int], now: float) -> None:
        cand = self._cand
        if cand is None:
            return
        key: Key = cand["key"]
        if key[0] in skipped:
            self.events.add("Auto: %s is busy or not reachable, candidate dropped" % self._describe(key))
            self._cand = None
            return
        cur = seen.get(key)
        if cur is None or not cur[0]:
            self.events.add("Auto: tray %s was emptied again, candidate dropped" % self._describe(key))
            self._cand = None
            return
        if now - cand["since"] < self.settle_s:
            return
        self._cand = None
        held = cur[2].get("spool_id")
        if held == spool:
            self.state.clear()
            self.events.add("Auto: the printer already named spool %d in %s" % (spool, self._describe(key)))
            return
        if held:
            self.events.add("Auto: %s holds spool %s, spool %d keeps waiting" % (
                self._describe(key), held, spool))
            return
        printer = next(p for p in self.printers if p.id == key[0])
        try:
            self.assign(printer, spool, key[1], key[2])
        except AdapterError as e:
            self.events.add("Auto: assigning spool %d to %s failed: %s" % (spool, self._describe(key), e.message))
            return
        self.state.clear()
        self.events.add("Auto: spool %d -> %s" % (spool, self._describe(key)))
