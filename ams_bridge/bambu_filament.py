"""The messages that put a Spoolman spool's material and colour into a Bambu Lab tray.

Two messages go to `device/<serial>/request`, the same pair Bambu Studio sends when a user edits
a tray: `ams_filament_setting` (profile, colour, nozzle temperatures, type) and then
`extrusion_cali_sel` (which pressure advance value the tray uses). The second one with
`cali_idx` -1 selects the default value of the filament profile; without it the tray would keep
the value of the spool that was there before.

A new spool of the same maker and material as the one the tray was set up for keeps what is
selected there: profile, temperatures and pressure advance. The bridge has no better value than
the one chosen for that tray. Only the colour changes then. The caller decides this and passes the
tray as `current`.

Spools from other makers have no profile of the printer, so the generic profile of the material
is used (`GFL99` for PLA and so on). The slicer sends the real settings when a print starts.

The shape of the first message follows what BamBuddy sends to the same printers (it carries `slot_id` and
`tray_sub_brands` next to the rest); both go out with QoS 1.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# material -> (profile id of the printer, type shown in the tray, nozzle temperature min, max)
GENERIC: Dict[str, Tuple[str, str, int, int]] = {
    "PLA": ("GFL99", "PLA", 190, 230),
    "PLA-CF": ("GFL98", "PLA-CF", 210, 240),
    "PETG": ("GFG99", "PETG", 220, 260),
    "PETG-CF": ("GFG98", "PETG-CF", 240, 270),
    "ABS": ("GFB99", "ABS", 240, 280),
    "ASA": ("GFB98", "ASA", 240, 280),
    "TPU": ("GFU99", "TPU", 200, 240),
    "PA": ("GFN99", "PA", 260, 300),
    "PA-CF": ("GFN98", "PA-CF", 260, 300),
    "PC": ("GFC99", "PC", 250, 290),
    "PVA": ("GFS99", "PVA", 210, 240),
    "HIPS": ("GFS98", "HIPS", 220, 250),
}
ALIASES = {"NYLON": "PA", "PA6": "PA", "PA12": "PA", "PA6-CF": "PA-CF", "PAHT-CF": "PA-CF", "PETG-HF": "PETG"}


def base_material(material: Any) -> Optional[str]:
    """The key of GENERIC for a Spoolman material ("PLA+", "PLA Silk", "petg-cf"), None if there is none."""
    token = re.sub(r"[\s_]+", "-", str(material or "").strip().upper()).replace("+", "")
    if token in GENERIC:
        return token
    if token in ALIASES:
        return ALIASES[token]
    prefix = token.split("-")[0]
    return prefix if prefix in GENERIC else ALIASES.get(prefix)


def tray_color(spool: Dict[str, Any]) -> Optional[str]:
    """RRGGBBFF of the spool's filament, None when Spoolman has no single colour for it."""
    value = str((spool.get("filament") or {}).get("color_hex") or "").strip().lstrip("#").upper()
    if len(value) == 8:
        value = value[:6]
    return value + "FF" if re.fullmatch(r"[0-9A-F]{6}", value) else None


def _number(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def filament_commands(spool: Dict[str, Any], ams_id: int, tray_id: int, nozzle_diameter: Any = None,
                      current: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """The messages for one tray of an AMS unit (0 to 3). Raises ValueError with the reason if there is no way."""
    key = base_material((spool.get("filament") or {}).get("material"))
    if key is None:
        raise ValueError("no generic profile for the material %r" % ((spool.get("filament") or {}).get("material"),))
    color = tray_color(spool)
    if color is None:
        raise ValueError("the filament has no colour in Spoolman")
    profile, kind, low, high = GENERIC[key]
    cali_idx: Optional[int] = -1
    current = current or {}
    if current.get("tray_type") == kind and current.get("tray_info_idx"):      # keep the selection of the tray
        profile = str(current["tray_info_idx"])
        low = _number(current.get("nozzle_temp_min")) or low
        high = _number(current.get("nozzle_temp_max")) or high
        cali_idx = _number(current.get("cali_idx"))       # None: not reported, then nothing is selected anew
    try:
        nozzle = "%.1f" % float(nozzle_diameter)
    except (TypeError, ValueError):
        nozzle = "0.4"
    vendor = str(((spool.get("filament") or {}).get("vendor") or {}).get("name") or "").strip()
    material = str((spool.get("filament") or {}).get("material") or "").strip()
    sub_brand = ("%s %s" % (vendor, material)).strip()[:32]      # what the printer shows next to the type
    commands = [
        {"print": {"sequence_id": "0", "command": "ams_filament_setting", "ams_id": ams_id, "tray_id": tray_id,
                   "slot_id": tray_id, "tray_info_idx": profile, "tray_type": kind, "tray_sub_brands": sub_brand,
                   "tray_color": color, "nozzle_temp_min": low, "nozzle_temp_max": high}},
    ]
    if cali_idx is not None:
        commands.append({"print": {"sequence_id": "0", "command": "extrusion_cali_sel",
                                   "tray_id": ams_id * 4 + tray_id, "ams_id": ams_id, "slot_id": tray_id,
                                   "cali_idx": cali_idx, "filament_id": profile, "nozzle_diameter": nozzle}})
    return commands
