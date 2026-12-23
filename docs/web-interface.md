# Web interface

The interface shows the printers with their trays, the note of Auto, the last events and the trace, and it edits
the whole config. Screenshots and an overview of the pages are in the [README](../README.md#the-web-interface).

## Switching it on

Set `ui_password` in the config and open `http://<host>:<port>/` (any user name, the password). Without
`ui_password` every route of the interface answers 403.

To set the password without typing it into a file, run
`python3 -m ams_bridge --config config.json --set-ui-password` (asks twice, not echoed, stores a hash, at least
8 characters) and restart the bridge.

## Editing the config

- Each field is described in [`configuration.md`](configuration.md) (the whole bridge) and
  [`printers.md`](printers.md) (one printer). Resting the pointer on a field name or a table heading shows a
  short description.
- Each printer shows what it reports ("Found: AMS 0: 4 trays, 2 loaded; external spool"), so nothing about the units
  has to be configured.
- Changes are written to the config file (the old one stays as `config.json.bak`, mode 600) and apply after a
  restart. **Save and restart** does it: the process replaces itself with a fresh one, under systemd and in Docker alike.
- Adding a printer and changing its type: [Add another printer](printers.md#add-another-printer) and
  [Change the type](printers.md#change-the-type).
- **Test** on a Bambu card checks the port and then logs in to the printer's broker with the access code (the one
  typed in the card, else the stored one), reads the answer and disconnects. It subscribes to nothing and sends
  nothing, and the code is never shown. It uses a client id of its own, so the connection of the running bridge is
  not affected, but the printer allows only a few MQTT clients at the same time, so do not click it in a loop. It
  says "accepts the access code" or "refuses the access code". It does not tell whether the printer accepts commands.

## Security

- The interface never shows a secret. A key or an access code that is left empty stays as it was. Access codes
  go into their file (mode 600) and nowhere else, and only into the folder of the config.
- Changes need Basic auth plus the header `X-Requested-With: ams-bridge-ui`.
- The interface speaks plain HTTP: use it in a network you trust, or behind a reverse proxy.
