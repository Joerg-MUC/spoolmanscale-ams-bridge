# Test status

What was tried against real hardware and what was not. The bridge has run since 2026-12-19 on one small home
setup: one Bambu Lab X1C, one Snapmaker U1 with the PAXX extended firmware and one scale. Everything below
comes from that setup and from the tests in `tests/`, which use a simulated Moonraker and a simulated MQTT broker.

## Printer types

| Printer | Adapter | Tested |
|---|---|---|
| U1 PAXX: Snapmaker U1 with the PAXX extended firmware (SpoolLink) | `u1paxx` | Status and assign, tested against a U1: read-only run with the Part 2 checker (0 MUST failed) and one assign of the spool that already sat in the channel (macro ran, nothing changed). Assigning a different spool during a paused print was tested by sending the macro to the printer directly (PLA, a channel without a read tag): the print stayed paused, resumed normally and Spoolman booked onto the new spool. Through the bridge during a paused print: assign a different spool and back, empty a channel (the firmware reset the pressure advance, the bridge put it back), assign into a channel that had just been reloaded, resume. **Not tested:** a runout detected by the sensor, a different material, a channel with a read tag. Auto was not tried on this type |
| U1 Stock: Snapmaker U1 with the official (stock) firmware | `u1stock` | Status and assignment kept by the bridge (like Bambu), nothing is written to the printer. Read against a U1 on stock 2.2.0. The assignment path is covered by tests with a simulated Moonraker |
| Klipper in general | `klipper` | Against a simulated Moonraker, and read-only against a Snapmaker U1 with the PAXX extended firmware (four AFC lanes). **Not tested:** writing to a real AFC printer (unassigning included, the U1 firmware accepts the empty id), Happy Hare |
| Bambu Lab (X1, P1, A1 series) in LAN mode, built-in MQTT broker | `bambu` | Against an X1C and a simulated broker. Read-only run and write run of the Part 2 checker against the X1C: 0 MUST failed. `write_filament`: against the X1C (X1Plus 3.1, base firmware 01.08.02.00, AMS 00.01.06.62) the printer answered both messages with `success` and the report showed the new values. Four writes to AMS trays were sent, and changes made on the printer's screen up to 18 minutes after the first write were accepted too (no `"result":"fail"`). Keeping the tray's selection: a non-default calibration was selected on a tray, then another spool of the same maker and material in another colour was assigned and the first one again, the calibration stayed both times. Auto with three AMS trays taken out and loaded again: all three got their spool. **Not tested:** spool detection by tag against a Bambu spool with chip, a print running while the bridge writes, an AMS HT |

## Ways to run it

| Way | Tested |
|---|---|
| By hand, `python3 -m ams_bridge` | On a Mac |
| systemd service | On a Pi running SpoolmanScale Pro |
| Docker, `compose.yaml` | Build, start with one printer that cannot be reached, answer on the published port, health check `healthy`. Run on an Unraid host (Docker 29, x86_64) against an X1C and a Snapmaker U1 with the PAXX extended firmware: the scale read the AMS view from it, and one spool assigned on the scale was written to an AMS tray (the printer answered `success`, the tray showed the change, the assignment stayed) |
| On a Snapmaker U1 with the PAXX extended firmware | Partly. `install.sh`, `ctl.sh start\|stop\|restart\|status` and that a second start changes nothing, in a Debian container that imitates the paths, and on a real U1 (PAXX, BusyBox): install, start, restart, stop and three spool assignments written to an X1C. The printer's answer to the first one never showed up in the log, the tray changed later and the bridge dropped the assignment. The two after it and one after a restart worked, the cause is unknown. **Not tested:** the hook run by a real Moonraker start, a reboot of the U1 |

## Scale side

Tried with the scale, an X1C and a U1 PAXX:

- The Auto tray showed the spool that was waiting, and it was gone after the window had passed.
- A spool assigned on the X1C was assigned on the U1: the X1C tray was released, nothing was sent to the X1C.
  **Not tested:** the other direction, where releasing it empties a U1 channel, and the refusal while the other
  printer is printing (tests with simulated printers only).

The slot view of the scale was tried with a dummy printer of up to 108 slots, see
[Slots per printer on the scale](technical.md#slots-per-printer-on-the-scale).

## Slot of the spools

Tested with simulated printers only: the unit tests, and one run of the bridge as a process against two simulated
U1 (stock and PAXX) and an empty Spoolman 0.27.1 in Docker (assign, move to another channel, unload, restart, the field
created on the first write, other extra fields kept). **Not tested:** against a real printer, a U1 on stock firmware
included, and the Bambu slot names against a printer.

