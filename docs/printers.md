# Configuring printers

Printers are the `printers` list of `config.json`. Each entry is one printer the scale shows. You can edit the
file, or use the web interface ("Add printer", see the README), which writes the same file.
The keys that belong to the whole bridge (`listen`, `spoolman`, `auto`, ...) are in the README under Config.

## Keys every printer has

| Key | Meaning |
|---|---|
| `id` | unique number from 1. The scale knows the printer by it, so do not reuse or renumber it later. The virtual Auto printer (`auto.id`) needs an id that no printer uses |
| `name` | what the scale shows, cut to 23 bytes |
| `type` | `u1paxx` (shown as **U1 PAXX**), `u1stock` (**U1 Stock**), `bambu` (**Bambu Lab**) or `klipper` (**Klipper**), see below. The web interface shows the names in brackets. An older config with `u1` is still read as `u1paxx` |
| `auto` | optional, `true`: the printer may receive the spool noted by the Auto printer |
| `set_location` | optional, `true`: after an assignment the bridge sets the spool's `location` in Spoolman to the printer's name |

A relative file name (`access_code_file`, `assignments_file`) is relative to the folder of `config.json`.
Keep the **total number of slots at 8 or fewer** per printer, the scale shows 10 to 12 slots at best.

## U1 PAXX: Snapmaker U1 with the PAXX extended firmware, type `u1paxx`

```json
{"id": 1, "name": "U1", "type": "u1paxx", "url": "http://u1.local:7125", "auto": true}
```

| Key | |
|---|---|
| `url` | required, the Moonraker address with `http://` and the port (usually `7125`) |

Pick this type when the U1 runs the PAXX extended firmware, and `u1stock` (below) when it runs the official one.
The tags in the four channels are read by the printer itself, the spool ids come from Spoolman through the
firmware's SpoolLink. Assigning on the scale runs the firmware's `SET_SPOOL_ID` macro. Nothing is kept by the bridge.
`set_location` is normally left off here, SpoolLink sets the location.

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
| `write_filament` | optional, `true` writes material and colour of the assigned spool into the tray. Off by default, read the Bambu adapter section of the README first |

The printer must be in LAN mode. It allows only a few MQTT clients at the same time, the bridge is one.
Do not connect BamBuddy to the same printer (README, Bambu adapter). The number of AMS units and trays is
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

**Change the type of a printer** (for example a U1 from Stock to PAXX after a firmware change): pick the new type in the
card of the web interface and "Save and restart". The settings of the old type are kept until the printer is removed, so
changing back restores them. In the file, change `type` and the keys that belong to the new type.

## Add another printer

1. Give the printer a new `id` and a `name`, and pick the `type`.
2. Copy the entry of its type from above into `printers`. For a Bambu printer create the file named in
   `access_code_file` (`chmod 600`). Every printer that keeps assignments gets an `assignments_file` of its own.
3. Restart the bridge (web interface: Save and restart, or restart the service or the container).
4. Check: `curl http://<bridge>:8001/api/v1/ams-source/printers` lists the printer with `"connected": true`
   (add `-H "X-API-Key: <key>"` if `api_key` is set). For a Bambu printer,
   `python3 -m ams_bridge.probe --host <ip> --serial <serial> --access-code-file <file>` shows what it reports.
5. On the scale the printer appears in the AMS view the next time it asks the bridge (when the view is opened, or within 5 minutes).

Several printers of the same type are fine, each with its own `id` and its own `assignments_file`.
To remove a printer delete its entry (or "Remove" in the web interface). Its assignments file can stay.
