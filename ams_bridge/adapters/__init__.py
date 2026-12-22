"""Adapter registry: the `type` of a printer in the config picks the class."""
from __future__ import annotations

from typing import Any, Dict

from .bambu import BambuAdapter
from .base import Adapter, AdapterError
from .klipper import KlipperAdapter
from .moonraker import MoonrakerClient
from .u1 import U1Adapter
from .u1stock import U1StockAdapter
from ..config import canonical_type


def build_adapter(spec: Dict[str, Any], tag_owners=None, spool_lookup=None) -> Adapter:
    kind = canonical_type(spec.get("type"))
    if kind == "u1paxx":
        return U1Adapter(MoonrakerClient(spec["url"], api_key=spec.get("moonraker_key", "")),
                         tag_owners=tag_owners)
    if kind == "u1stock":
        adapter = U1StockAdapter(MoonrakerClient(spec["url"], api_key=spec.get("moonraker_key", "")),
                                 spec.get("assignments_file", ""))
        adapter.start()
        return adapter
    if kind == "klipper":
        return KlipperAdapter(MoonrakerClient(spec["url"], api_key=spec.get("moonraker_key", "")),
                              int(spec.get("slots", 0)), spec.get("assignments_file", ""), spool_lookup=spool_lookup,
                              use_afc=spec.get("afc", True) is not False)
    if kind == "bambu":
        with open(spec["access_code_file"], encoding="utf-8") as f:
            code = f.read().strip()
        adapter = BambuAdapter(spec["host"], spec["serial"], code, tag_owners=tag_owners,
                               assignments_path=spec.get("assignments_file", ""),
                               ams_module=spec.get("ams_module", ""), write_filament=spec.get("write_filament") is True)
        adapter.start()
        return adapter
    raise ValueError("unknown printer type %r" % (kind,))


__all__ = ["Adapter", "AdapterError", "build_adapter"]
