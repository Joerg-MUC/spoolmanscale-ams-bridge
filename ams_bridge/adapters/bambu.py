"""Bambu Lab printers over their built-in MQTT broker (LAN mode).

The printer reports its AMS on `device/<serial>/report`. The adapter keeps the merged
report, turns it into the status of the protocol (Bambu sends numbers as strings) and
finds the Spoolman spool of each tray from the tag the AMS read: `tray_uuid` first, then
`tag_uid`. Spools without a readable chip, and the external holder, are assigned by hand;
that assignment is kept in a small JSON file and stays valid while the tray holds the same
spool (same material, colour and tags).

The adapter publishes a request for the full status (`pushall`). Only when `write_filament` is
switched on for the printer does it also send a spool's material and colour to a tray after an
assignment (see bambu_filament.py); it never does so during a print and never to a tray whose
spool the AMS has read from a Bambu chip.

The field names follow the public reverse-engineered description of the report and have
not all been checked against this printer yet.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..bambu_filament import filament_commands
from ..mqtt import MqttClient, MqttError, stamp
from ..trace import Trace, describe_report_changes
from .base import Adapter, AdapterError, empty_tray

ZERO_UUID = "0" * 32
EXTERNAL_AMS = 255
EXTERNAL_TRAY = 254
PUSHALL_EVERY_S = 120.0


def merge(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
    """Folds a partial report into the full one. Lists of objects with an `id` merge by id."""
    for key, value in src.items():
        old = dst.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            merge(old, value)
        elif isinstance(value, list) and isinstance(old, list) and _keyed(value) and _keyed(old):
            by_id = {str(item["id"]): item for item in old}
            for item in value:
                cur = by_id.get(str(item["id"]))
                if cur is None:
                    old.append(item)
                else:
                    merge(cur, item)
        else:
            dst[key] = value


def _keyed(items: list) -> bool:
    return bool(items) and all(isinstance(i, dict) and "id" in i for i in items)


def to_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _tag(value: Any) -> str:
    """A tag as part of a signature: absent and all zeros (what a spool without chip reports) are the same."""
    text = str(value or "")
    return "" if set(text) <= {"0"} else text


def tray_signature(tray: Dict[str, Any]) -> List[str]:
    """What identifies the spool in a tray, for a hand-made assignment."""
    return [str(tray.get("tray_type", "")), str(tray.get("tray_color", "")),
            _tag(tray.get("tray_uuid")), _tag(tray.get("tag_uid"))]


def norm_signature(stored: Any) -> Any:
    """A stored signature in the form tray_signature() builds, so older files keep working."""
    if isinstance(stored, list) and len(stored) == 4:
        return [str(stored[0]), str(stored[1]), _tag(stored[2]), _tag(stored[3])]
    return stored


WRITE_COMMANDS = ("ams_filament_setting", "extrusion_cali_sel")     # the printer answers these on the report topic
WRITE_SETTLE_S = 8.0        # a spool must stay loaded this long before its filament is written (a chip is read by then)
PENDING_S = 30.0            # after a write the tray may report the old values for this long; the assignment must not drop
IDLE_STATES = ("IDLE", "FINISH", "FAILED")      # the only printer states in which a tray is written


EMPTY_DEBOUNCE_S = 3.0      # a tray must stay empty this long before its assignment is dropped (a flicker is no unload)


class Assignments:
    """Hand-made assignments: "<ams>/<tray>" -> {"spool_id": int (0 = none), "sig": [...] or None}."""

    def __init__(self, path: str = ""):
        self.path = path
        self.lock = threading.Lock()
        self.data: Dict[str, Dict[str, Any]] = {}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (OSError, ValueError):
                self.data = {}

    def save(self) -> None:
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)


class BambuAdapter(Adapter):
    def __init__(self, host: str, serial: str, access_code: str,
                 tag_owners: Optional[Callable[[str], Optional[Set[int]]]] = None,
                 assignments_path: str = "", port: int = 8883, tls: bool = True,
                 client: Optional[MqttClient] = None, log: Callable[[str], None] = stamp,
                 ams_module: str = "", write_filament: bool = False):
        self.serial = serial
        self.sets_printer_filament = bool(write_filament)     # announced to the scale, see push_filament()
        self.note: Callable[[str], None] = lambda text: None  # set by the bridge: what is worth telling the user (an event)
        self._loaded_since: Dict[str, float] = {}             # "unit/tray" -> when a tray with a note to write was seen loaded
        self.ams_module = ams_module               # module_type for units that do not report one: "", ams, n3f, ams_lite
        self.tag_owners = tag_owners
        self.assign_store = Assignments(assignments_path)
        self._emptied: Dict[str, float] = {}       # "unit/tray" -> when the printer reported it empty (guarded by assign_store.lock)
        self.lock = threading.Lock()
        self.report: Dict[str, Any] = {}
        self.have_report = False
        self._last_pushall = 0.0
        self.report_topic = "device/%s/report" % serial
        self.request_topic = "device/%s/request" % serial
        self.client = client or MqttClient(
            host, port, "bblp", access_code, "ams-bridge-%s-%04x" % (serial[-4:], os.getpid() & 0xFFFF), [self.report_topic],
            self._on_message, self._on_connect, tls=tls, log=log)
        self.log = log
        self.trace: Optional[Trace] = None          # set by the bridge: records the tray fields of every report
        self.trace_name = "mqtt"

    def start(self) -> None:
        self.client.start()

    # -- MQTT side

    def _on_connect(self) -> None:
        self._pushall()

    def _pushall(self) -> None:
        try:
            self.client.publish(self.request_topic, json.dumps(
                {"pushing": {"sequence_id": "1", "command": "pushall"}}).encode())
            self._last_pushall = time.time()
        except (MqttError, OSError):
            pass

    def _on_message(self, topic: str, payload: bytes) -> None:
        try:
            doc = json.loads(payload.decode("utf-8"))
        except ValueError:
            return
        printed = doc.get("print") if isinstance(doc, dict) else None
        if not isinstance(printed, dict):
            return
        if printed.get("command") in WRITE_COMMANDS:             # the printer's answer to a write of ours
            extra = {k: v for k, v in printed.items() if k not in ("command", "result", "sequence_id")}
            self.note("printer answers %s: %s%s" % (
                printed["command"], printed.get("result", "no result field"),
                " %s" % json.dumps(extra, separators=(",", ":"))[:300] if extra else ""))
        with self.lock:
            if self.trace is not None and self.trace.enabled:
                for line in describe_report_changes(self.report, printed):
                    self.trace.add(self.trace_name, line)
            before = self._exist_bits(self.report)
            merge(self.report, printed)
            after = self._exist_bits(self.report)
            self.have_report = True
        if before is not None and after is not None and before != after:
            self._trays_changed(before, after)

    @staticmethod
    def _exist_bits(report: Dict[str, Any]) -> Optional[Tuple[int, int]]:
        """(tray_exist_bits, ams_exist_bits) of a report, None while the printer has not said."""
        ams = report.get("ams") if isinstance(report.get("ams"), dict) else {}
        trays = _hex_bits(ams.get("tray_exist_bits"))
        units = _hex_bits(ams.get("ams_exist_bits"))
        return None if trays is None else (trays, 0xF if units is None else units)

    def _trays_changed(self, before: Tuple[int, int], after: Tuple[int, int]) -> None:
        """A tray that went empty is remembered. When it is loaded again after more than EMPTY_DEBOUNCE_S the
        spool of the old assignment is gone: the printer cannot tell a spool without chip from the next one
        (it keeps the tray's material and colour), so the assignment must not carry over."""
        now = time.time()
        with self.assign_store.lock:
            for bit in range(16):
                unit, tray = divmod(bit, 4)
                if not after[1] >> unit & 1:
                    continue                                 # the unit itself went away: no unload
                key = "%d/%d" % (unit, tray)
                was, now_loaded = before[0] >> bit & 1, after[0] >> bit & 1
                if was and not now_loaded:
                    self._emptied[key] = now
                elif now_loaded and not was:
                    self._drop_if_unloaded(key, now)

    def _drop_if_unloaded(self, key: str, now: float) -> None:
        """Forgets the assignment of a tray that stayed empty long enough. Caller holds assign_store.lock."""
        since = self._emptied.pop(key, None)
        if since is not None and now - since >= EMPTY_DEBOUNCE_S and key in self.assign_store.data:
            del self.assign_store.data[key]
            self.assign_store.save()

    # -- reading

    def _snapshot(self, need_link: bool = True) -> Dict[str, Any]:
        """The merged report. Reading the status needs the live link; an assignment only
        needs the last report, because it is not sent to the printer."""
        if need_link and not self.client.connected.is_set():
            raise AdapterError(503, "printer not connected")
        if self.client.connected.is_set() and time.time() - self._last_pushall > PUSHALL_EVERY_S:
            self._pushall()
        with self.lock:
            if not self.have_report:
                raise AdapterError(503, "no report from the printer yet")
            return json.loads(json.dumps(self.report))

    def _resolve(self, tray: Dict[str, Any]) -> Optional[int]:
        """The spool whose tag this tray's chip carries, when exactly one does."""
        if self.tag_owners is None:
            return None
        for key in ("tray_uuid", "tag_uid"):
            uid = str(tray.get(key, "") or "")
            if uid and set(uid) != {"0"}:
                owners = self.tag_owners(uid)
                if owners and len(owners) == 1:
                    return next(iter(owners))
        return None

    def _normalize(self, raw: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[Tuple[int, int], Dict[str, Any]]]:
        ams_raw = raw.get("ams") if isinstance(raw.get("ams"), dict) else {}
        trays_by_key: Dict[Tuple[int, int], Dict[str, Any]] = {}
        exist_bits = _hex_bits(ams_raw.get("tray_exist_bits"))
        units = []
        for u in ams_raw.get("ams", []) or []:
            uid = to_int(u.get("id"), 0)
            trays = []
            for t in u.get("tray", []) or []:
                tray_id = to_int(t.get("id"), len(trays))
                present = None if exist_bits is None or uid >= 4 else bool(exist_bits & (1 << (uid * 4 + tray_id)))
                tray = self._tray(t, tray_id, present)
                trays.append(tray)
                trays_by_key[(uid, tray["id"])] = tray
            module = str(u.get("module_type", "") or "")
            if not module and uid < 128 and self.ams_module:       # the AMS HT (id from 128) is always recognised by its id
                module = self.ams_module
            sensor = module != "ams_lite"                           # the AMS Lite has neither humidity nor temperature sensor
            units.append({"id": uid, "module_type": module, "is_ams_ht": uid >= 128 or module == "n3s",
                          "humidity": _humidity(u.get("humidity_raw")) if sensor else None,
                          "temp": _temp(u.get("temp")) if sensor else None, "dry_status": to_int(u.get("dry_status"), 0),
                          "dry_time": to_int(u.get("dry_time"), 0), "dry_target_temp": None,
                          "tray": trays})
        vt = []
        if isinstance(raw.get("vt_tray"), dict):
            tray = self._tray(raw["vt_tray"], to_int(raw["vt_tray"].get("id"), EXTERNAL_TRAY))
            vt.append(tray)
            trays_by_key[(EXTERNAL_AMS, tray["id"])] = tray
        status = {"ams_exists": bool(units), "tray_now": to_int(ams_raw.get("tray_now"), 255),
                  "gcode_state": str(raw.get("gcode_state", "") or ""),
                  "mc_percent": to_int(raw.get("mc_percent"), 0), "ams": units, "vt_tray": vt}
        return status, trays_by_key

    @staticmethod
    def _tray(t: Dict[str, Any], tray_id: int, present: Optional[bool] = None) -> Dict[str, Any]:
        """`present` is the printer's own answer (tray_exist_bits); None falls back to the material."""
        tray = empty_tray(tray_id)
        ttype = str(t.get("tray_type", "") or "")
        if present is None:
            present = bool(ttype)
        if present:
            uuid = str(t.get("tray_uuid", "") or "")
            # Spools without a Bambu chip report remain 0, which is "unknown", not "empty".
            remain = to_int(t.get("remain"), -1) if uuid and set(uuid) != {"0"} else -1
            tray.update({"tray_type": ttype,
                         "tray_sub_brands": str(t.get("tray_sub_brands", "") or "")[:19],
                         "tray_color": str(t.get("tray_color", "") or "00000000"),
                         "remain": remain, "exists": True,
                         "tray_uuid": str(t.get("tray_uuid", "") or ""),
                         "tag_uid": str(t.get("tag_uid", "") or "")})
        return tray

    def status(self, need_link: bool = True) -> Dict[str, Any]:
        status, trays = self._normalize(self._snapshot(need_link))
        with self.assign_store.lock:
            changed = False
            for (ams_id, tray_id), tray in trays.items():
                key = "%d/%d" % (ams_id, tray_id)
                if not tray["exists"] and key in self._emptied and time.time() - self._emptied[key] >= EMPTY_DEBOUNCE_S:
                    self._drop_if_unloaded(key, time.time())
                entry = self.assign_store.data.get(key)
                if entry is not None and entry.get("until") and tray["exists"]:
                    # The bridge has just written this tray: until it reports the new values the spool stays.
                    if tray_signature(tray) == norm_signature(entry.get("sig")):
                        del entry["until"]
                        changed = True
                    elif time.time() >= entry["until"]:
                        self.note("tray %s did not take the written values, it shows %s #%s" % (
                            key, tray.get("tray_type") or "no material", str(tray.get("tray_color", ""))[:6]))
                        entry["sig"] = tray_signature(tray)          # settled on whatever the printer shows now
                        del entry["until"]
                        changed = True
                    else:
                        tray["spool_id"] = entry["spool_id"] or None
                        continue
                if entry is not None and entry.get("sig") is None and tray["exists"]:
                    entry["sig"] = tray_signature(tray)      # assigned before loading: adopts the spool
                    changed = True
                elif entry is not None and tray["exists"] and _material_filled_in(entry.get("sig"), tray):
                    entry["sig"] = tray_signature(tray)      # the printer only now got to know the material
                    changed = True
                if entry is not None and norm_signature(entry.get("sig")) == tray_signature(tray):
                    tray["spool_id"] = entry["spool_id"] or None
                elif tray["exists"]:
                    tray["spool_id"] = self._resolve(tray)
            if changed:
                self.assign_store.save()
        return status

    # -- writing (the assignment only, never the printer)

    def _find(self, ams_id: int, tray_id: int) -> Tuple[Dict[str, Any], Dict[Tuple[int, int], Dict[str, Any]]]:
        status, trays = self._normalize(self._snapshot(False))
        if (ams_id, tray_id) not in trays:
            raise AdapterError(404, "tray %d/%d not found" % (ams_id, tray_id))
        return status, trays

    def assign(self, spool_id: int, ams_id: int, tray_id: int) -> None:
        shown = self.status(False)
        _status, trays = self._find(ams_id, tray_id)
        spools = {}
        for u in shown["ams"]:
            for t in u["tray"]:
                spools[(u["id"], t["id"])] = t.get("spool_id")
        for t in shown["vt_tray"]:
            spools[(EXTERNAL_AMS, t["id"])] = t.get("spool_id")
        with self.assign_store.lock:
            self._emptied.pop("%d/%d" % (ams_id, tray_id), None)       # a new assignment is not the old spool's
            for (a, t), held in spools.items():
                if held == spool_id and (a, t) != (ams_id, tray_id):    # one tray per spool
                    tray = trays[(a, t)]
                    self.assign_store.data["%d/%d" % (a, t)] = {"spool_id": 0, "sig": tray_signature(tray)}
            tray = trays[(ams_id, tray_id)]
            self.assign_store.data["%d/%d" % (ams_id, tray_id)] = {
                "spool_id": spool_id, "sig": tray_signature(tray) if tray["exists"] else None}
            self.assign_store.save()

    def push_filament(self, spool: Dict[str, Any], ams_id: int, tray_id: int) -> Tuple[bool, str]:
        """Sends the spool's material and colour to the tray. Returns (sent, what to tell the user).

        Only for the trays of an AMS unit 0 to 3, only while the printer is idle, only to a tray that
        holds a spool and has no Bambu chip (the printer keeps the data of such a spool itself).
        """
        if not 0 <= ams_id < 4:
            return False, "filament not sent: only the trays of an AMS unit are written, not the external spool or an AMS HT"
        if not self.client.connected.is_set():
            return False, "filament not sent: the printer is not connected"
        report = self._snapshot(False)
        state = str(report.get("gcode_state", "") or "").upper()
        if state not in IDLE_STATES:
            return False, "filament not sent: the printer is %s" % (state.lower() or "in an unknown state")
        _status, trays = self._normalize(report)
        tray = trays.get((ams_id, tray_id))
        if tray is None:
            return False, "filament not sent: tray %d/%d not found" % (ams_id, tray_id)
        if not tray["exists"]:
            with self.assign_store.lock:                  # the writer fulfils it once the spool is loaded
                entry = self.assign_store.data.get("%d/%d" % (ams_id, tray_id))
                if entry is not None and entry.get("spool_id"):
                    entry["write"] = True
                    self.assign_store.save()
            return False, "the tray is empty: the filament is sent when the spool is loaded"
        if _tag(tray.get("tray_uuid")) or _tag(tray.get("tag_uid")):
            return False, "filament not sent: the spool has a Bambu chip, the printer keeps its own data"
        # The printer does not keep the name, so the bridge remembers per tray whose filament the tray was set
        # up for. That memory counts while the tray still shows the same type and colour.
        key = "filament:%d/%d" % (ams_id, tray_id)
        filament, shown = _filament_of(spool), tray_signature(tray)[:2]
        with self.assign_store.lock:
            known = self.assign_store.data.get(key)
        trusted = bool(known) and known.get("tray") == shown
        same = trusted and known.get("filament") == filament
        other = trusted and not same
        try:
            commands = filament_commands(spool, ams_id, tray_id, report.get("nozzle_diameter"),
                                         current=_raw_tray(report, ams_id, tray_id) if same else None)
        except ValueError as e:
            return False, "filament not sent: %s" % e
        setting = commands[0]["print"]
        expected = [setting["tray_type"], setting["tray_color"], "", ""]
        if shown == expected[:2] and not other:
            self._remember(key, filament, shown)
            return True, "the tray already shows %s #%s, nothing sent" % (setting["tray_type"], setting["tray_color"][:6])
        try:
            for command in commands:
                self.client.publish(self.request_topic, json.dumps(command).encode(), qos=1)
        except (MqttError, OSError) as e:
            return False, "filament not sent: %s" % e
        self._remember(key, filament, expected[:2])
        with self.assign_store.lock:
            entry = self.assign_store.data.get("%d/%d" % (ams_id, tray_id))
            if entry is not None:
                entry["sig"], entry["until"] = expected, time.time() + PENDING_S
                self.assign_store.save()
        return True, "filament sent: %s #%s, profile %s" % (setting["tray_type"], setting["tray_color"][:6],
                                                            setting["tray_info_idx"])

    def _remember(self, key: str, filament: List[str], shown: List[str]) -> None:
        with self.assign_store.lock:
            self.assign_store.data[key] = {"filament": filament, "tray": list(shown)}
            self.assign_store.save()

    def due_writes(self) -> List[Tuple[int, int, int]]:
        """(spool_id, ams_id, tray_id) of the trays whose spool was assigned while the tray was empty and
        has been loaded for WRITE_SETTLE_S since."""
        try:
            report = self._snapshot(False)
        except AdapterError:
            return []
        _status, trays = self._normalize(report)
        now, due = time.time(), []
        with self.assign_store.lock:
            for key, entry in self.assign_store.data.items():
                if not entry.get("write"):
                    self._loaded_since.pop(key, None)
                    continue
                unit, tray_id = (int(x) for x in key.split("/"))
                tray = trays.get((unit, tray_id))
                if tray is None or not tray["exists"]:
                    self._loaded_since.pop(key, None)
                    continue
                if now - self._loaded_since.setdefault(key, now) >= WRITE_SETTLE_S:
                    due.append((entry["spool_id"], unit, tray_id))
        return due

    def clear_write(self, ams_id: int, tray_id: int) -> None:
        key = "%d/%d" % (ams_id, tray_id)
        with self.assign_store.lock:
            entry = self.assign_store.data.get(key)
            if entry is not None and entry.pop("write", None):
                self.assign_store.save()
            self._loaded_since.pop(key, None)

    def unassign(self, ams_id: int, tray_id: int) -> Optional[int]:
        shown = self.status(False)
        _status, trays = self._find(ams_id, tray_id)
        held = None
        for u in shown["ams"]:
            for t in u["tray"]:
                if (u["id"], t["id"]) == (ams_id, tray_id):
                    held = t.get("spool_id")
        for t in shown["vt_tray"]:
            if (EXTERNAL_AMS, t["id"]) == (ams_id, tray_id):
                held = t.get("spool_id")
        with self.assign_store.lock:
            self._emptied.pop("%d/%d" % (ams_id, tray_id), None)
            tray = trays[(ams_id, tray_id)]
            self.assign_store.data["%d/%d" % (ams_id, tray_id)] = {
                "spool_id": 0, "sig": tray_signature(tray) if tray["exists"] else None}
            self.assign_store.save()
        return held


def _filament_of(spool: Dict[str, Any]) -> List[str]:
    """Maker and material of a Spoolman spool, what a pressure advance value belongs to."""
    filament = spool.get("filament") or {}
    return [str((filament.get("vendor") or {}).get("name") or "").strip().lower(),
            str(filament.get("material") or "").strip().lower()]


def _raw_tray(report: Dict[str, Any], ams_id: int, tray_id: int) -> Dict[str, Any]:
    """The tray as the printer reports it, with the fields the status does not carry."""
    ams = report.get("ams") if isinstance(report.get("ams"), dict) else {}
    for unit in ams.get("ams", []) or []:
        if to_int(unit.get("id"), -1) == ams_id:
            for tray in unit.get("tray", []) or []:
                if to_int(tray.get("id"), -1) == tray_id:
                    return tray
    return {}


def _material_filled_in(stored: Any, tray: Dict[str, Any]) -> bool:
    """True when a stored signature had no material yet and only the material and colour were added since.

    A spool without a chip is reported as loaded (`tray_exist_bits`) before anyone told the printer what it
    is. The assignment made in that moment has to survive that entry, tags unchanged: the tray never emptied.
    """
    stored = norm_signature(stored)
    if not isinstance(stored, list) or len(stored) != 4 or stored[0]:
        return False
    return stored[2:] == tray_signature(tray)[2:] and bool(tray.get("tray_type"))


def _hex_bits(value: Any) -> Optional[int]:
    """The printer sends tray_exist_bits as a hex string, one bit per tray: unit * 4 + tray."""
    try:
        return int(str(value), 16)
    except (TypeError, ValueError):
        return None


def _humidity(raw: Any) -> Optional[int]:
    """Humidity in percent from `humidity_raw`. The 1 to 5 `humidity` index of the report runs the
    other way round (high means dry), so it is never passed on in its place."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return int(round(value)) if 0.0 <= value <= 100.0 else None


def _temp(value: Any) -> Optional[float]:
    """The AMS temperature; None when there is no sensor (the X1C reports -47 then)."""
    try:
        t = float(value)
    except (TypeError, ValueError):
        return None
    return t if -20.0 < t < 120.0 else None
