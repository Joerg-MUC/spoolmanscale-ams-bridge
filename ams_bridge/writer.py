"""Sends the filament to a tray that was empty when its spool was assigned.

The natural order on the scale is: take the spool out (the tray is emptied), weigh it, assign it to the
empty tray, load it. At the assignment there is nothing to write to, so the adapter notes the wish and this
watcher fulfils it once the tray reports a spool and has kept it for a few seconds (a chip is read by then).
"""
from __future__ import annotations

import threading
from typing import Any, List

from .events import Events


class FilamentWriter(threading.Thread):
    def __init__(self, printers: List[Any], inventory: Any, events: Events, poll_s: float = 2.0):
        super().__init__(daemon=True, name="filament-writer")
        self.printers = [p for p in printers if getattr(p.adapter, "sets_printer_filament", False)]
        self.inventory = inventory
        self.events = events
        self.poll_s = poll_s
        self.stop_flag = threading.Event()

    def run(self) -> None:
        while not self.stop_flag.wait(self.poll_s):
            try:
                self.once()
            except Exception as e:                       # a failing printer must not end the thread
                self.events.add("Filament writer: %s" % e)

    def once(self) -> None:
        for p in self.printers:
            for spool_id, ams_id, tray_id in p.adapter.due_writes():
                p.adapter.clear_write(ams_id, tray_id)   # one attempt, the result is an event
                status, spool = self.inventory.spool(spool_id)
                if status != "ok":
                    self.events.add("%s %d/%d: filament not sent: spool %d cannot be read from the inventory"
                                    % (p.full_name, ams_id, tray_id, spool_id))
                    continue
                _sent, note = p.adapter.push_filament(spool, ams_id, tray_id)
                p.forget()
                self.events.add("%s %d/%d: %s" % (p.full_name, ams_id, tray_id, note))
