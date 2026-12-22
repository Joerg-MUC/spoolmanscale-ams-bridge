"""The contract between the server and a printer adapter."""
from __future__ import annotations

from typing import Any, Dict, Optional


class AdapterError(Exception):
    """A failure the server answers with an HTTP error.

    code follows the protocol: 400 bad request, 404 unknown tray, 502 the printer
    answered but did not do it, 503 the printer cannot be reached or is busy.
    """

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def empty_tray(tray_id: int) -> Dict[str, Any]:
    return {"id": tray_id, "tray_type": "", "tray_sub_brands": "", "tray_color": "00000000",
            "remain": -1, "exists": False, "spool_id": None, "remain_g": None}


def make_unit(unit_id: int, trays: list, module_type: str = "") -> Dict[str, Any]:
    """One AMS-like unit in the status shape of the protocol."""
    return {"id": unit_id, "module_type": module_type, "is_ams_ht": False, "humidity": None,
            "temp": None, "dry_status": 0, "dry_time": 0, "dry_target_temp": None, "tray": trays}


class Adapter:
    """What the server needs from a printer. Adapters are synchronous and may block."""

    def status(self) -> Dict[str, Any]:
        """The printer's status: ams, vt_tray, tray_now, gcode_state, mc_percent, ams_exists.

        Raises AdapterError(503) when the printer cannot be reached. The server adds
        `connected` and fills `remain_g` from the inventory.
        """
        raise NotImplementedError

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        """Puts a spool into a tray and ends any other assignment of the same spool.

        Raises AdapterError. The spool id is already known to exist in the inventory.
        """
        raise NotImplementedError

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        """Takes the spool out of a tray, returns the id it held (None when empty)."""
        raise NotImplementedError
