"""Snapmaker U1 through Moonraker.

Reads `print_task_config` (four channels with vendor, type, colour, exist and the
Spoolman id), `print_stats`, `toolhead` and `virtual_sdcard`. Assigning uses the
`SET_SPOOL_ID` macro of the PAXX extended firmware (SpoolLink). The stock firmware
has no such macro and no spool id, so assigning needs the PAXX firmware.

The U1 reports one unit (id 0) with four trays. Channel n is tray n and also
the toolhead `extruder` (n = 0) or `extruderN`.
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Set

from .base import Adapter, AdapterError, empty_tray, make_unit
from .moonraker import MoonrakerClient

CHANNELS = 4                  # used when the printer does not say how many channels it has
MAX_CHANNELS = 16
CHANNEL_KEYS = ("filament_exist", "filament_type", "filament_vendor", "filament_color_rgba", "filament_spool_id")
OBJECTS = "print_stats&print_task_config&toolhead&virtual_sdcard"

# Klipper's print_stats.state as the Bambu-style gcode_state the scale shows.
STATE_MAP = {"standby": "IDLE", "printing": "RUNNING", "paused": "PAUSE",
             "complete": "FINISH", "cancelled": "IDLE", "error": "FAILED"}
BUSY = ("printing", "paused")           # a job is running, for the status
# States in which the bridge writes to the printer, a paused print included (filament runout).
WRITABLE = ("standby", "paused", "complete", "cancelled", "error")


def extruder_index(name: str) -> Optional[int]:
    """'extruder' -> 0, 'extruder2' -> 2, anything else None."""
    if name == "extruder":
        return 0
    if name.startswith("extruder") and name[8:].isdigit():
        return int(name[8:])
    return None


def _at(seq: Any, i: int, default: Any) -> Any:
    try:
        return seq[i]
    except (IndexError, TypeError, KeyError):
        return default


def check_writable(state: str) -> None:
    """Refuses while printing or when the state is unknown."""
    if state not in WRITABLE:
        raise AdapterError(503, "printer is printing" if state == "printing" else "printer state unknown")


def channel_count(cfg: Dict[str, Any]) -> int:
    """How many channels the printer has: the length of its per-channel lists in print_task_config."""
    sizes = [len(cfg[k]) for k in CHANNEL_KEYS if isinstance(cfg.get(k), list)]
    n = max(sizes) if sizes else CHANNELS
    return max(1, min(n, MAX_CHANNELS))


class U1Adapter(Adapter):
    def __init__(self, client: MoonrakerClient, settle_s: float = 6.0, poll_s: float = 0.5,
                 tag_owners: Optional[Callable[[str], Optional[Set[int]]]] = None):
        self.client = client
        # Who holds a tag UID in the inventory. SET_SPOOL_ID links the scanned tag to the spool
        # and takes it from any other spool, so a mismatch is refused before the macro runs.
        self.tag_owners = tag_owners
        self.settle_s = settle_s
        self.poll_s = poll_s

    # -- reading ---------------------------------------------------------------

    def status(self) -> Dict[str, Any]:
        return self.map_status(self.client.query(OBJECTS))

    @staticmethod
    def map_status(raw: Dict[str, Any]) -> Dict[str, Any]:
        cfg = raw.get("print_task_config") or {}
        state = (raw.get("print_stats") or {}).get("state", "")
        trays: List[Dict[str, Any]] = []
        for n in range(channel_count(cfg)):
            tray = empty_tray(n)
            exists = bool(_at(cfg.get("filament_exist"), n, False))
            vendor = str(_at(cfg.get("filament_vendor"), n, "") or "")
            ftype = str(_at(cfg.get("filament_type"), n, "") or "")
            if exists:
                tray.update({"tray_type": ftype, "tray_sub_brands": (vendor + " " + ftype).strip()[:19],
                             "tray_color": str(_at(cfg.get("filament_color_rgba"), n, "00000000")),
                             "exists": True})
            try:
                spool_id = int(_at(cfg.get("filament_spool_id"), n, 0) or 0)
            except (TypeError, ValueError):
                spool_id = 0
            tray["spool_id"] = spool_id if spool_id > 0 else None
            trays.append(tray)

        tray_now = 255
        if state in BUSY:
            idx = extruder_index((raw.get("toolhead") or {}).get("extruder", ""))
            if idx is not None and idx < len(trays):
                tray_now = idx
        if state in BUSY:
            progress = (raw.get("virtual_sdcard") or {}).get("progress") or 0
            percent = max(0, min(100, int(round(float(progress) * 100))))
        else:
            percent = 100 if state == "complete" else 0
        return {"ams_exists": True, "tray_now": tray_now, "gcode_state": STATE_MAP.get(state, "IDLE"),
                "mc_percent": percent, "ams": [make_unit(0, trays)], "vt_tray": []}

    # -- writing ---------------------------------------------------------------

    @staticmethod
    def _channel(ams_id: int, tray_id: int, cfg: Dict[str, Any]) -> int:
        if ams_id != 0 or not 0 <= tray_id < channel_count(cfg):
            raise AdapterError(404, "tray %d/%d not found" % (ams_id, tray_id))
        return tray_id

    def _write_config(self) -> Dict[str, Any]:
        """The task config, only while the bridge may write to the printer."""
        raw = self.client.query("print_stats&print_task_config")
        check_writable((raw.get("print_stats") or {}).get("state", ""))
        return raw.get("print_task_config") or {}

    def _spool_at(self, channel: int) -> int:
        cfg = self.client.query("print_task_config").get("print_task_config") or {}
        try:
            return int(_at(cfg.get("filament_spool_id"), channel, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _card_uid(self, channel: int) -> str:
        """The UID of the tag the reader sees at this channel, as the macro builds it, or ''."""
        info = self.client.query("filament_detect").get("filament_detect", {}).get("info")
        raw = _at(info, channel, {}).get("CARD_UID") if isinstance(_at(info, channel, None), dict) else None
        if isinstance(raw, list) and raw and all(isinstance(b, int) for b in raw):
            return "".join("%02X" % b for b in raw)
        return ""

    def _check_tag(self, spool_id: int, channel: int) -> None:
        if self.tag_owners is None:
            return
        card = self._card_uid(channel)
        if not card:
            return                                   # no tag at the reader: nothing gets linked
        owners = self.tag_owners(card)
        if owners is None:
            raise AdapterError(502, "inventory not answering")
        if owners and spool_id not in owners:
            raise AdapterError(400, "the tag in channel %d belongs to spool %s, not %d" % (
                channel, ", ".join(str(i) for i in sorted(owners)), spool_id))

    def _clear(self, channel: int) -> None:
        # The line of SET_SPOOL_ID for SPOOL_ID=0 that only empties the channel. The macro
        # itself would also unlink the scanned RFID card from Spoolman.
        extruder = "extruder%d" % channel if channel else "extruder"
        before = self._pressure_advance(extruder)
        self.client.gcode("SET_PRINT_FILAMENT_CONFIG CONFIG_EXTRUDER=%d FILAMENT_SPOOL_ID=0 FORCE=1" % channel)
        # The command also resets the head's pressure advance. The value belongs to nozzle and filament
        # and came with the g-code, the bridge has nothing better to set, so it is put back.
        if before is not None and self._pressure_advance(extruder) != before:
            self.client.gcode("SET_PRESSURE_ADVANCE EXTRUDER=%s ADVANCE=%.6g" % (extruder, before))

    def _pressure_advance(self, extruder: str) -> Optional[float]:
        value = (self.client.query(extruder).get(extruder) or {}).get("pressure_advance")
        return float(value) if isinstance(value, (int, float)) else None

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        cfg = self._write_config()
        channel = self._channel(ams_id, tray_id, cfg)
        self._check_tag(spool_id, channel)
        # One tray per spool: the same spool in another channel has to go first.
        for other in range(channel_count(cfg)):
            if other != channel and int(_at(cfg.get("filament_spool_id"), other, 0) or 0) == spool_id:
                self._clear(other)
        self.client.gcode("SET_SPOOL_ID CHANNEL=%d SPOOL_ID=%d" % (channel, spool_id))
        deadline = time.time() + self.settle_s
        while True:
            if self._spool_at(channel) == spool_id:
                return
            if time.time() >= deadline:
                raise AdapterError(502, "the printer did not take the spool")
            time.sleep(self.poll_s)

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        cfg = self._write_config()
        channel = self._channel(ams_id, tray_id, cfg)
        held = int(_at(cfg.get("filament_spool_id"), channel, 0) or 0)
        if held:
            self._clear(channel)
        return held or None
