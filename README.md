# AMS source bridge for the SpoolmanScale

The SpoolmanScale can show a printer's filament slots and assign the spool on the
scale to a slot, if a server answers its **AMS source** protocol (Part 2 of the
[SpoolmanScale integration spec](https://github.com/Niko11111/SpoolmanScale-Integration),
a draft). This bridge is such a server. It talks HTTP to the scale and uses an adapter
per printer type to talk to the printer. The scale firmware stays unchanged.

> **Status: in testing.** Expect rough edges, and do not rely on it yet, writing to a printer included.
> What was tried against real hardware and what was not is listed under [Test status](#test-status).
>
> **Unofficial.** This is an independent project. It is not part of SpoolmanScale or SpoolmanScale Pro and
> not affiliated with their authors.

```
printer ──(Moonraker or MQTT)──► bridge ──(HTTP, /api/v1/ams-source)──► SpoolmanScale
                           └────► Spoolman (same inventory as the scale; written only for the spool's location and slot)
```

## What it does

- **Shows the printers on the scale.** The scale lists each printer with its units and trays: material, colour and the spool in each tray. The bridge reads them from the printers and answers the scale's AMS source protocol.
- **Assigns a spool to a tray.** Tap a tray on the scale after weighing a spool. What the bridge then does depends on the printer type: it runs `SET_SPOOL_ID` on a Snapmaker U1 with the PAXX firmware, and it keeps the assignment itself for a U1 with the stock firmware and for Bambu Lab printers. On a Bambu printer it can also write the spool's material and colour to the tray (off by default).
- **Auto.** A virtual printer for the workflow weigh a spool, take it off the scale, load it into any printer: one tap on the scale per spool, the bridge gives the spool to the next tray that gets loaded. See [Auto](docs/technical.md#auto-weigh-take-the-spool-off-load-it).
- **Location in Spoolman.** Optionally the bridge keeps the `location` of the spools in line with the trays and resets it when a spool has left every printer. See [Location of the spools](docs/technical.md#location-of-the-spools).
- **Slot in Spoolman.** The tray that holds a spool is kept in the extra field `slot` (`T1`, `A2`, `Ext`), on by default except for a U1 on PAXX. See [Slot of the spools](docs/technical.md#slot-of-the-spools).
- **Slots from the printer.** Units and trays are taken from what the printer reports (Bambu report, AFC lanes, U1 channels), so nothing about them has to be configured.
- **Four printer types.** Snapmaker U1 with the PAXX extended firmware, Snapmaker U1 with the stock firmware, Bambu Lab printers in LAN mode, and Klipper printers with Moonraker. Several printers of any type can run side by side.
- **Web interface.** Status and the whole configuration in the browser, see below.
- **Trace.** A switchable recording of what the printers report, for finding out how a load looks on the wire. See [Trace](docs/technical.md#trace).

## The web interface

Set a password (`ui_password`) and open `http://<host>:8001/`, see [`docs/web-interface.md`](docs/web-interface.md).

### Status page

<img src="docs/images/web-status.png" alt="Status page of the web interface: printers with state and trays, the note of Auto, recent events and the trace switch" width="720">

From top to bottom:

- **Printers:** each printer with its type, what it reports (here "AMS 0: 4 trays, 4 loaded; external spool"), its state, whether it takes part in Auto, and one dot per tray in the colour of the loaded filament. A green dot means the printer is reachable.
- **Auto:** the spool that is noted and how long the note still waits for a tray to be loaded. **Withdraw** removes the note.
- **Recent events:** the latest assignments, locations and writes to printers.
- **Trace:** **Switch on** starts the recording, **Clear** empties it, **Download all** saves it.

### Settings page

<img src="docs/images/web-settings.png" alt="Settings page of the web interface: general settings, trace, Auto and one card for each printer" width="720">

Changes are written to `config.json` and apply after a restart, **Save and restart** does both. The page has four parts:

- **General:** where the bridge listens, the Spoolman address (**Test Spoolman** checks it), the location for spools that have left every printer, the key of the scale and the password of the page. Each field and its key in `config.json`: [`docs/configuration.md`](docs/configuration.md).
- **Trace:** whether the trace is on at start.
- **Auto:** switches the virtual Auto printer on, with its id, its name on the scale, the time window and the settle time. See [`docs/configuration.md`](docs/configuration.md).
- **Printers:** one card for each printer with id, name, type and the fields of that type (address, serial number, access code, assignments file, **Write material and colour to the printer**, **Takes part in Auto**, **Set the spool's location**, **Set the spool's slot**). **Test** checks the address, **Remove** deletes the entry, **Add printer** adds a card. Under each card the interface shows what the printer reports ("Found: AMS 0: 4 trays, 4 loaded; external spool"). Each field and its key: [`docs/printers.md`](docs/printers.md).

## Test status

| Printer | Adapter | Tested |
|---|---|---|
| Snapmaker U1, PAXX extended firmware | `u1paxx` | against a U1: status and assigning the spool that already sat in the channel |
| Snapmaker U1, stock firmware | `u1stock` | read against a U1, assigning against a simulated Moonraker |
| Klipper in general | `klipper` | against a simulated Moonraker, read-only against a U1 |
| Bambu Lab in LAN mode | `bambu` | against an X1C, writing to AMS trays included |

What was tried and what was not, for each printer type and each way to run the bridge: [`docs/tested.md`](docs/tested.md).

## Quick start

Python 3.9 or newer, standard library only.

```
cp config.example.json config.json      # edit printers, Spoolman address, key
python3 -m ams_bridge --config config.json
```

Running it as a service, with Docker or on a Snapmaker U1, and connecting the scale: [`docs/installation.md`](docs/installation.md).

## Documentation

| Document | Content |
|---|---|
| [`docs/installation.md`](docs/installation.md) | Ways to run the bridge (by hand, systemd, Docker, on a Snapmaker U1) and connecting the scale |
| [`docs/configuration.md`](docs/configuration.md) | The keys of `config.json` for the whole bridge |
| [`docs/printers.md`](docs/printers.md) | Entries for each printer type, changing the type, adding a printer |
| [`docs/web-interface.md`](docs/web-interface.md) | Password, editing the config, test button, security |
| [`docs/technical.md`](docs/technical.md) | How Auto, tag matching, locations and the trace work, slots on the scale |
| [`docs/adapters.md`](docs/adapters.md) | What each printer type reads, writes and assumes |
| [`docs/tested.md`](docs/tested.md) | What was tried against real hardware |

## Tests

```
python3 -m unittest discover -s tests -t .
```

The tests use a simulated Moonraker built from a real U1 query and a simulated MQTT broker, and need no network.

## License

GNU General Public License v3.0, see [`LICENSE`](LICENSE).

## AI assistance

This project is developed with the help of an AI coding agent (Claude Code). The author reviews the changes. What is tested against real hardware is stated in [`docs/tested.md`](docs/tested.md). Rules for agents: [`AGENTS.md`](AGENTS.md).
