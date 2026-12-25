# Configuring printers

Printers are the `printers` list of `config.json`. Each entry is one printer the scale shows. You can edit the
file, or use the web interface ("Add printer", see [`web-interface.md`](web-interface.md)), which writes the same file.
The keys that belong to the whole bridge (`listen`, `spoolman`, `auto`, ...) are in
[`configuration.md`](configuration.md). What each type reads and writes is in [`adapters.md`](adapters.md).

## Keys every printer has

| Key | Meaning |
|---|---|
| `id` | unique number from 1. The scale knows the printer by it, so do not reuse or renumber it later. The virtual Auto printer (`auto.id`) needs an id that no printer uses |
| `name` | what the scale shows, cut to 23 bytes |
| `type` | `u1paxx` (shown as **U1 PAXX**), `u1stock` (**U1 Stock**), `bambu` (**Bambu Lab**) or `klipper` (**Klipper**), see below. The web interface shows the names in brackets. An older config with `u1` is still read as `u1paxx` and written as `u1paxx` the next time the config is saved |
| `auto` | optional, `true`: the printer may receive the spool noted by the Auto printer, see [Auto](technical.md#auto-weigh-take-the-spool-off-load-it). No effect on `klipper`. On `u1paxx` see the note there |
| `set_location` | optional, `true`: after an assignment the bridge sets the spool's `location` in Spoolman to the printer's name, nothing else is written. Useful when the scale's own location writing (`Printer name + unit`, e.g. `X1C AMS 1`) is switched off. See [Location of the spools](technical.md#location-of-the-spools) |
| `set_slot` | optional, keeps the tray of the spool in the extra field `slot`, see [Slot of the spools](technical.md#slot-of-the-spools). Without the key it is on, except for `u1paxx` |
| `saved` | written by the web interface when the type is changed, see [Change the type](#change-the-type). Never needs to be written by hand |

A relative file name (`access_code_file`, `assignments_file`) is relative to the folder of `config.json`.
How many slots a printer may have depends on the firmware of the scale, see
[Slots per printer on the scale](technical.md#slots-per-printer-on-the-scale).

## U1 PAXX: Snapmaker U1 with the PAXX extended firmware, type `u1paxx`

```json
{"id": 1, "name": "U1", "type": "u1paxx", "url": "http://u1.local:7125"}
```

| Key | |
|---|---|
| `url` | required, the Moonraker address with `http://` and the port (usually `7125`) |

Pick this type when the U1 runs the PAXX extended firmware, and `u1stock` (below) when it runs the official one.
`set_location` is normally left off here, SpoolLink sets the location. `set_slot` is off by default for the same reason. How assigning works:
[U1 PAXX adapter](adapters.md#u1-paxx-adapter-type-u1paxx).

Whether `auto` works on this type depends on how PAXX is configured. Where SpoolLink on the printer assigns the
spools and keeps their location itself, it and the Auto assignment of the bridge get in each other's way, leave
`auto` off then.

## U1 Stock: Snapmaker U1 with the official firmware, type `u1stock`

```json
{"id": 2, "name": "U1 Stock", "type": "u1stock", "url": "http://u1.local:7125",
 "assignments_file": "u1stock.assignments.json", "set_location": true, "auto": true}
```

| Key | |
|---|---|
| `url` | required, Moonraker address |
| `assignments_file` | required, a small JSON file the bridge creates and keeps. The assignment lives only there, nothing is written to the printer |
| `moonraker_key` | optional, API key of Moonraker if it asks for one |

## Bambu Lab (X1, P1, A1 series), type `bambu`

```json
{"id": 3, "name": "X1C", "type": "bambu", "host": "x1c.local", "serial": "<printer serial>",
 "access_code_file": "x1c.code", "assignments_file": "x1c.assignments.json",
 "set_location": true, "auto": true}
```

| Key | |
|---|---|
| `host` | required, IP address or name of the printer |
| `serial` | required, the serial number of the printer (part of the MQTT topic) |
| `access_code_file` | required, a file that holds the LAN access code of the printer and nothing else. Mode 600 |
| `assignments_file` | the assignments of spools to trays, kept by the bridge |
| `ams_module` | optional, only for a printer that reports no `module_type` for its unit: `ams`, `n3f`, `ams_lite` |
| `write_filament` | optional, `true` writes material and colour of the assigned spool into the tray. Off by default, read [Writing material and colour](adapters.md#writing-material-and-colour-to-the-printer) first |

The printer must be in LAN mode. Do not connect BamBuddy to the same printer, see
[BamBuddy](adapters.md#bambuddy). The number of AMS units and trays is
taken from the printer, nothing has to be set for them.

## Klipper printer with Moonraker, type `klipper`

```json
{"id": 4, "name": "Toolchanger", "type": "klipper", "url": "http://toolchanger.local:7125",
 "slots": 0, "assignments_file": "toolchanger.assignments.json"}
```

| Key | |
|---|---|
| `url` | required, Moonraker address |
| `slots` | `0` takes the slots from the printer (AFC lanes if it has them, else one slot), `1` to `16` sets the number |
| `afc` | `false` ignores the AFC lanes |
| `assignments_file` | needed from two slots on without AFC |
| `moonraker_key` | optional |

## Change the type

Change the type of a printer, for example a U1 from Stock to PAXX after a firmware change: pick the new type in the
card of the web interface and "Save and restart". In the file, change `type` and the keys that belong to the new type.

The settings of the type left behind (address, assignments file, host, serial, ..., and the switches "Takes part in Auto"
"Set the spool's location" and "Set the spool's slot", which belong to the type: a U1 Stock sets location and slot, one
on PAXX leaves them to SpoolLink) stay in the entry under `saved` until the printer is removed, so changing back restores them. The
Moonraker key stays as well and is never shown, access codes stay in their file. A type that was never used starts
with its defaults ("Takes part in Auto" and location off, slot on except for U1 PAXX); the Moonraker address is taken over between Moonraker types.

## Add another printer

1. Give the printer a new `id` and a `name`, and pick the `type`. In the web interface: **Add printer** adds a card,
   the type is picked in the card.
2. Copy the entry of its type from above into `printers`. For a Bambu printer create the file named in
   `access_code_file` (`chmod 600`). Every printer that keeps assignments gets an `assignments_file` of its own.
3. Restart the bridge (web interface: Save and restart, or restart the service or the container).
4. Check: `curl http://<bridge>:8001/api/v1/ams-source/printers` lists the printer with `"connected": true`
   (add `-H "X-API-Key: <key>"` if `api_key` is set). For a Bambu printer,
   `python3 -m ams_bridge.probe --host <ip> --serial <serial> --access-code-file <file>` shows what it reports.
5. On the scale the printer appears in the AMS view the next time it asks the bridge (when the view is opened, or within 5 minutes).

Several printers of the same type are fine, each with its own `id` and its own `assignments_file`.
To remove a printer delete its entry (or "Remove" in the web interface). Its assignments file can stay.
