"""Reading, checking and writing the JSON config, and what the web interface may show of it.

Secrets (the key of the scale, the password of the web interface, Moonraker keys, the printers'
access codes) are never handed out. The interface only learns whether one is set, and a new value
replaces the old one only when it is sent.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

PRINTER_TYPES = ("u1paxx", "u1stock", "bambu", "klipper")
MOONRAKER_TYPES = ("u1paxx", "u1stock", "klipper")
# Names an older config may carry: `u1` was the U1 on the PAXX firmware before it was called `u1paxx`
LEGACY_TYPES = {"u1": "u1paxx"}
# Switches that belong to the type a printer has (a U1 on stock firmware sets the location, one on PAXX leaves it to SpoolLink)
PER_TYPE_FLAGS = ("auto", "set_location", "set_slot")
# Types whose printer keeps the slot itself (U1 on PAXX: SpoolLink), so the bridge leaves it alone by default
SLOT_OFF_TYPES = ("u1paxx",)
AMS_MODULES = ("", "ams", "n3f", "ams_lite")     # what a Bambu unit is called when the printer does not say
MAX_SLOTS = 16
SCALE_MAX_PRINTERS = 8                 # the scale's firmware lists at most eight printers
PBKDF2_ROUNDS = 60000

DEFAULT_AUTO: Dict[str, Any] = {"enabled": False, "id": 0, "name": "Auto", "window_s": 120, "settle_s": 8}

# keys a printer entry may carry, per type
COMMON_KEYS = ("id", "name", "type", "set_location", "set_slot", "auto")
TYPE_KEYS = {"u1paxx": ("url", "moonraker_key"),
             "u1stock": ("url", "moonraker_key", "assignments_file"),
             "klipper": ("url", "moonraker_key", "slots", "assignments_file", "afc"),
             "bambu": ("host", "serial", "access_code_file", "assignments_file", "ams_module", "write_filament")}


def canonical_type(kind: Any) -> Any:
    """The current name of a printer type (an older name is mapped, anything else stays as it is)."""
    return LEGACY_TYPES.get(kind, kind) if isinstance(kind, str) else kind


def normalize(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Renames old type names in the printers and in what they keep for other types (in place)."""
    for spec in cfg.get("printers") or []:
        if not isinstance(spec, dict):
            continue
        spec["type"] = canonical_type(spec.get("type"))
        saved = spec.get("saved")
        if isinstance(saved, dict):
            spec["saved"] = {canonical_type(k): v for k, v in saved.items()}
    return cfg


def load(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return normalize(json.load(f))


def save(path: str, cfg: Dict[str, Any]) -> None:
    """Writes the config atomically, keeps the previous file as `<path>.bak`, mode 600."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    if os.path.exists(path):
        try:
            os.replace(path, path + ".bak")
        except OSError:
            pass
    os.replace(tmp, path)


# -- passwords ----------------------------------------------------------------

def hash_password(plain: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return "pbkdf2$%d$%s$%s" % (PBKDF2_ROUNDS, salt.hex(), digest.hex())


def check_password(stored: str, given: str) -> bool:
    """`stored` is a hash from hash_password or, for a hand-written config, the plain password."""
    if not stored:
        return False
    if stored.startswith("pbkdf2$"):
        try:
            _tag, rounds, salt, digest = stored.split("$")
            calc = hashlib.pbkdf2_hmac("sha256", given.encode("utf-8"), bytes.fromhex(salt), int(rounds))
            return hmac.compare_digest(calc.hex(), digest)
        except ValueError:
            return False
    return hmac.compare_digest(stored.encode("utf-8"), given.encode("utf-8"))


def wants_slot(spec: Dict[str, Any]) -> bool:
    """Whether the bridge keeps the slot for this printer: what the entry says, else the default of its type."""
    value = spec.get("set_slot")
    if value is not None:
        return bool(value)
    kind = str(spec.get("type", ""))
    return LEGACY_TYPES.get(kind, kind) not in SLOT_OFF_TYPES


# -- what the interface may see -------------------------------------------------

def public_view(cfg: Dict[str, Any], base_dir: str = ".") -> Dict[str, Any]:
    """The config without secrets. A secret appears as `<name>_set: true/false`."""
    listen = cfg.get("listen") or {}
    auto = dict(DEFAULT_AUTO)
    auto.update(cfg.get("auto") or {})
    printers = []
    for spec in cfg.get("printers", []):
        kind = spec.get("type", "")
        out = {k: spec[k] for k in COMMON_KEYS + TYPE_KEYS.get(kind, ()) if k in spec and k != "moonraker_key"}
        out["set_location"] = bool(spec.get("set_location", False))
        out["set_slot"] = wants_slot(spec)
        out["auto"] = bool(spec.get("auto", False))
        saved = _saved_settings(spec.get("saved"), kind)
        if saved:
            out["saved"] = saved
        out["moonraker_key_set"] = bool(spec.get("moonraker_key"))      # kept even while another type is active
        code_file = str(spec.get("access_code_file", "") if kind == "bambu" else (saved.get("bambu") or {}).get("access_code_file", ""))
        if kind == "bambu" or code_file:
            out["access_code_set"] = bool(code_file) and os.path.exists(_inside(base_dir, code_file) or "")
        printers.append(out)
    return {"listen": {"host": str(listen.get("host", "0.0.0.0")), "port": int(listen.get("port", 8001))},
            "spoolman": str(cfg.get("spoolman", "")),
            "api_key_set": bool(cfg.get("api_key")),
            "ui_password_set": bool(cfg.get("ui_password")),
            "trace": bool(cfg.get("trace", False)),
            "default_location": str(cfg.get("default_location", "")),
            "printers": printers, "auto": auto}


def _saved_settings(raw: Any, kind: str) -> Dict[str, Dict[str, Any]]:
    """The settings a printer keeps for the types it is not (any more): type -> {key: value}.

    They stay in the entry until the printer is removed, so a printer can change its type and back.
    That includes the switches `auto` and `set_location`.
    Secrets are not part of it (the Moonraker key stays as `moonraker_key`, access codes in their file).
    """
    out: Dict[str, Dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for other, values in raw.items():
        if other not in PRINTER_TYPES or other == kind or not isinstance(values, dict):
            continue
        clean = {k: v for k, v in values.items()
                 if k in TYPE_KEYS[other] + PER_TYPE_FLAGS and k != "moonraker_key" and isinstance(v, (str, int, bool))}
        if clean:
            out[other] = clean
    return out


def _inside(base_dir: str, path: str) -> Optional[str]:
    """The absolute path when it lies inside base_dir, else None."""
    base = os.path.realpath(base_dir)
    full = os.path.realpath(os.path.join(base, path))
    return full if full == base or full.startswith(base + os.sep) else None


# -- changes from the interface -------------------------------------------------

def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError("%s must be text" % field)
    return value.strip()


def _int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("%s must be a number" % field)
    try:
        return int(value)
    except ValueError:
        raise ValueError("%s must be a number" % field)


def apply_payload(old: Dict[str, Any], payload: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[int, str]]:
    """The new config from what the interface sent, and the access codes to store (printer id -> code).

    Secrets: a missing or null value keeps the old one. `api_key` set to "" removes the key.
    Raises ValueError for values of the wrong kind.
    """
    new = normalize(copy.deepcopy(old))
    payload = normalize(copy.deepcopy(payload))
    listen = payload.get("listen") or {}
    new["listen"] = {"host": _text(listen.get("host", "0.0.0.0"), "listen host") or "0.0.0.0",
                     "port": _int(listen.get("port", 8001), "listen port")}
    new["spoolman"] = _text(payload.get("spoolman", ""), "Spoolman address")

    if payload.get("api_key") is not None:
        new["api_key"] = _text(payload["api_key"], "API key")
    if payload.get("ui_password"):
        new["ui_password"] = hash_password(_text(payload["ui_password"], "password"))

    default_location = _text(payload.get("default_location", ""), "default location")
    if default_location:
        new["default_location"] = default_location
    else:
        new.pop("default_location", None)

    if payload.get("trace"):
        new["trace"] = True
    else:
        new.pop("trace", None)

    old_by_id = {p.get("id"): p for p in old.get("printers", [])}
    codes: Dict[int, str] = {}
    printers = []
    for raw in payload.get("printers") or []:
        if not isinstance(raw, dict):
            raise ValueError("a printer entry is not an object")
        pid = _int(raw.get("id"), "printer id")
        kind = _text(raw.get("type", ""), "printer type")
        spec: Dict[str, Any] = {"id": pid, "name": _text(raw.get("name", ""), "printer name"), "type": kind}
        for flag in ("set_location", "auto"):          # written only when on, as a hand-made config has it
            if raw.get(flag):
                spec[flag] = True
        for key in TYPE_KEYS.get(kind, ()):
            if key == "moonraker_key":
                value = raw.get(key)
                if value is None:
                    value = (old_by_id.get(pid) or {}).get(key, "")
                value = _text(value, key)
            elif key == "slots":
                spec[key] = _int(raw.get(key, 0), "slots")
                continue
            elif key == "write_filament":
                if raw.get(key) is True:                # off by default, written only when switched on
                    spec[key] = True
                continue
            elif key == "afc":
                if raw.get(key) is False:               # on by default, written only when switched off
                    spec[key] = False
                continue
            else:
                value = _text(raw.get(key, ""), key)
            if value or key in ("url", "host", "serial", "access_code_file"):
                spec[key] = value
        if raw.get("set_slot") is not None and bool(raw["set_slot"]) != wants_slot({"type": kind}):
            spec["set_slot"] = bool(raw["set_slot"])      # written only when it differs from the type's default
        # What the printer keeps for its other types: from the interface, else from the entry as it was.
        old_spec = old_by_id.get(pid) or {}
        saved = _saved_settings(raw["saved"] if "saved" in raw else old_spec.get("saved"), kind)
        old_kind = old_spec.get("type")
        if old_kind in PRINTER_TYPES and old_kind != kind and old_kind not in saved:   # the type was changed
            kept = {k: old_spec[k] for k in TYPE_KEYS[old_kind] + PER_TYPE_FLAGS if k in old_spec and k != "moonraker_key"}
            if kept:
                saved[old_kind] = kept
        if saved:
            spec["saved"] = saved
        if kind not in MOONRAKER_TYPES and old_spec.get("moonraker_key"):
            spec["moonraker_key"] = old_spec["moonraker_key"]
        code = raw.get("access_code")
        if kind == "bambu" and isinstance(code, str) and code.strip():
            codes[pid] = code.strip()
        printers.append(spec)
    new["printers"] = printers

    auto = payload.get("auto") or {}
    new["auto"] = {"enabled": bool(auto.get("enabled", False)),
                   "id": _int(auto.get("id", 0), "Auto id"),
                   "name": _text(auto.get("name", "Auto"), "Auto name") or "Auto",
                   "window_s": _int(auto.get("window_s", 120), "Auto time window"),
                   "settle_s": _int(auto.get("settle_s", 8), "Auto settle time")}
    return new, codes


def validate(cfg: Dict[str, Any], base_dir: str = ".", codes: Optional[Dict[int, str]] = None,
             strict_paths: bool = True) -> Tuple[List[str], List[str]]:
    """(errors, warnings). Errors keep the config from being saved.

    `strict_paths` holds the files of a printer inside the folder of the config. The web interface
    needs it, because it writes there; the start of the bridge does not (older configs may point elsewhere).
    """
    errors: List[str] = []
    warnings: List[str] = []
    codes = codes or {}
    listen = cfg.get("listen") or {}
    port = listen.get("port", 8001)
    if not isinstance(port, int) or not 1 <= port <= 65535:
        errors.append("The port must be a number from 1 to 65535.")
    spoolman = str(cfg.get("spoolman", ""))
    if spoolman and not re.match(r"^https?://[^\s/]+", spoolman):
        errors.append("The Spoolman address must start with http:// or https://.")
    if not spoolman:
        warnings.append("No Spoolman address: spool ids cannot be checked and no grams are shown.")

    printers = cfg.get("printers", [])
    if cfg.get("default_location") and not any(p.get("set_location") for p in printers):
        warnings.append("A default location is set, but no printer has \"set the spool's location\": nothing is reset.")
    ids: List[int] = []
    for spec in printers:
        label = "Printer %s" % (spec.get("name") or spec.get("id"))
        pid = spec.get("id")
        if not isinstance(pid, int) or pid < 1:
            errors.append("%s: the id must be a number from 1." % label)
        else:
            ids.append(pid)
        if not spec.get("name"):
            errors.append("%s: a name is needed." % label)
        kind = spec.get("type")
        if kind not in PRINTER_TYPES:
            errors.append("%s: the type must be one of %s." % (label, ", ".join(PRINTER_TYPES)))
        if kind in MOONRAKER_TYPES and not re.match(r"^https?://[^\s/]+", str(spec.get("url", ""))):
            errors.append("%s: the Moonraker address must start with http:// or https://." % label)
        if kind == "u1stock":
            if not spec.get("assignments_file"):
                errors.append("%s: an assignments file is needed." % label)
            elif strict_paths and _inside(base_dir, str(spec["assignments_file"])) is None:
                errors.append("%s: the assignments file must lie in the folder of the config." % label)
        if kind == "klipper":
            slots = spec.get("slots", 0)
            if not isinstance(slots, int) or isinstance(slots, bool) or not 0 <= slots <= MAX_SLOTS:
                errors.append("%s: the number of slots must be 0 (from the printer) or 1 to %d." % (label, MAX_SLOTS))
            else:
                if slots > 1 and not spec.get("assignments_file"):
                    errors.append("%s: with more than one slot an assignments file is needed." % label)
                if slots > 8:
                    warnings.append("%s: SpoolmanScale v0.9.0 and older shows 10 to 12 slots at best while a spool is assigned (changed in v0.9.1)." % label)
            if spec.get("auto"):
                warnings.append("%s: a Klipper printer cannot see a loaded slot, it does not take part in Auto." % label)
            if strict_paths and spec.get("assignments_file") and _inside(base_dir, str(spec["assignments_file"])) is None:
                errors.append("%s: the assignments file must lie in the folder of the config." % label)
        if kind == "bambu" and spec.get("ams_module", "") not in AMS_MODULES:
            errors.append("%s: the AMS type must be one of: %s." % (label, ", ".join(m or "(from the printer)" for m in AMS_MODULES)))
        if kind == "bambu":
            for key, text in (("host", "the host"), ("serial", "the serial number"),
                              ("access_code_file", "the access code file")):
                if not spec.get(key):
                    errors.append("%s: %s is needed." % (label, text))
            code_file = str(spec.get("access_code_file", ""))
            if code_file:
                if _inside(base_dir, code_file) is None:
                    if strict_paths:
                        errors.append("%s: the access code file must lie in the folder of the config." % label)
                elif not os.path.exists(_inside(base_dir, code_file) or "") and pid not in codes:
                    warnings.append("%s: the access code file does not exist yet, enter the access code." % label)
            if strict_paths and spec.get("assignments_file") and _inside(base_dir, str(spec["assignments_file"])) is None:
                errors.append("%s: the assignments file must lie in the folder of the config." % label)
    if len(ids) != len(set(ids)):
        errors.append("Printer ids must be unique.")
    if not printers:
        errors.append("At least one printer is needed.")

    auto = cfg.get("auto") or {}
    if auto.get("enabled"):
        aid = auto.get("id")
        if not isinstance(aid, int) or aid < 1:
            errors.append("Auto: the id must be a number from 1.")
        elif aid in ids:
            errors.append("Auto: the id %d belongs to a printer already." % aid)
        if not auto.get("name"):
            errors.append("Auto: a name is needed.")
        if not isinstance(auto.get("window_s"), int) or not 10 <= auto["window_s"] <= 600:
            errors.append("Auto: the time window must be 10 to 600 seconds.")
        if not isinstance(auto.get("settle_s"), int) or not 0 <= auto["settle_s"] <= 60:
            errors.append("Auto: the settle time must be 0 to 60 seconds.")
        if not any(p.get("auto") for p in printers):
            warnings.append("Auto is on, but no printer takes part: tick 'Takes part in Auto' on a printer.")
        if len(printers) + 1 > SCALE_MAX_PRINTERS:
            warnings.append("The scale lists at most %d printers, Auto counts as one." % SCALE_MAX_PRINTERS)
    elif len(printers) > SCALE_MAX_PRINTERS:
        warnings.append("The scale lists at most %d printers." % SCALE_MAX_PRINTERS)
    if not cfg.get("ui_password"):
        warnings.append("No password is set: the web interface stays off.")
    return errors, warnings


def read_access_code(base_dir: str, name: str) -> Optional[str]:
    """The access code stored in the file `name` inside base_dir, None if there is none."""
    path = _inside(base_dir, name) if name else None
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def write_access_codes(cfg: Dict[str, Any], codes: Dict[int, str], base_dir: str) -> None:
    """Stores access codes in the printers' code files, mode 600, never anywhere else."""
    for spec in cfg.get("printers", []):
        code = codes.get(spec.get("id"))
        if not code:
            continue
        path = _inside(base_dir, str(spec.get("access_code_file", "")))
        if path is None:
            raise ValueError("access code file outside of the config folder")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(code + "\n")
        os.chmod(path, 0o600)
