# Installation

How to run the bridge and how to connect the scale to it. The keys of `config.json` are in [`configuration.md`](configuration.md), the entries for each printer in
[`printers.md`](printers.md). What was tried on which setup is in [`tested.md`](tested.md).

## Ways to run it

| Way | Fits | Section |
|---|---|---|
| By hand, `python3 -m ams_bridge` | a first look | [Run by hand](#run-by-hand) |
| systemd service | any Linux host, for example the Raspberry Pi of SpoolmanScale Pro | [As a service](#as-a-service-systemd) |
| Docker, `compose.yaml` | any host with Docker, for example next to Spoolman on a NAS | [With Docker](#with-docker) |
| On the printer, Snapmaker U1 with the PAXX extended firmware | no extra host | [On a Snapmaker U1](#on-a-snapmaker-u1-paxx-extended-firmware) |

[SpoolmanScale Pro](https://github.com/Niko11111/SpoolmanScalePro-Pi) ([documentation](https://niko11111.github.io/SpoolmanScale-Docs/pro/))
turns a Raspberry Pi into the server for the scale, with Spoolman, FilaMan or BamBuddy. The bridge is not part of
it and Pro does not install it. It was run on a Pi with Pro as a separate systemd service, with `spoolman` set to
the Spoolman of Pro. With Spoolman on another host, the bridge can run anywhere that reaches the printers, Spoolman
and the scale.

## Run by hand

```
cp config.example.json config.json      # edit printers, Spoolman address, key
python3 -m ams_bridge --config config.json
```

## As a service (systemd)

```
# /etc/systemd/system/ams-bridge.service
[Unit]
Description=SpoolmanScale AMS source bridge
After=network-online.target
Wants=network-online.target

[Service]
User=<user>
WorkingDirectory=<folder with ams_bridge/ and config.json>
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m ams_bridge --config config.json
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

`sudo systemctl enable --now ams-bridge`. The log goes to the journal (`journalctl -u ams-bridge`).

## With Docker

The image is built from this repository and holds only the package. Config, access code files and
assignments files live in a folder that is mounted at `/data`.

```
mkdir data
docker build -t spoolmanscale-ams-bridge .
docker run --rm spoolmanscale-ams-bridge cat /app/config.example.json > data/config.json   # edit it
chmod 600 data/config.json                                                                  # and the *.code files
sudo chown -R 10001 data && docker compose up -d      # or: docker run -d -p 8001:8001 -v "$PWD/data:/data" spoolmanscale-ams-bridge
```

The container runs as an unprivileged user (uid 10001), so the folder must be readable and writable
for that uid. Paths in the config (`access_code_file`, `assignments_file`) are relative to `/data`.
`compose.yaml` publishes port 8001 on the host, the scale uses the address of the host. The bridge
only opens connections to the printers and to Spoolman, so no host networking is needed, but the
printers see the address of the host, and Spoolman has to be reachable from the container by the
address in `spoolman`. The health check is a TCP connect to port 8001, adjust it when `listen.port` differs.

## On a Snapmaker U1 (PAXX extended firmware)

The U1 has Python 3.11, BusyBox init and no Docker. The bridge needs only the standard library, so it
runs there as a plain process next to Moonraker. A hook in `/etc/hooks/moonraker.d/` starts it with
Moonraker and does nothing when it already runs.

```
deploy/u1/pack.sh                        # builds ams-bridge-u1.tar.gz
scp ams-bridge-u1.tar.gz root@<u1>:/tmp/   # unpack it there: tar xzf /tmp/ams-bridge-u1.tar.gz -C /tmp
sh /tmp/ams-bridge-u1/install.sh /tmp/ams-bridge-u1     # as root, does not start the bridge
```

`install.sh` copies the package to `/home/lava/printer_data/ams-bridge/`, creates `config.json` from the
example when there is none (an existing one is kept) and installs the hook. Edit `config.json` there
(for this U1 use `"url": "http://localhost:7125"`), put the access code files next to it, then:

```
/home/lava/printer_data/ams-bridge/ctl.sh start     # stop, restart, status work the same
```

The log is `bridge.log` in that folder (one old file `bridge.log.1` is kept, size limit 1 MB at start).
Things to know:

- Code, config and assignments lie under `printer_data`, which survives a firmware flash. The hook lies in
  the overlay: without `/etc` persistence (`/oem/.debug`) it is lost at the next boot, and after a firmware
  flash or a change of the system slot `install.sh` has to be run again (it keeps `config.json`).
- The scale and the printers on the same network reach the bridge at the address of the U1, port 8001.

## Connect the scale

On the scale (Spoolman mode) enter `<host>:<port>` under "AMS source" on the Backend page of its web
interface, without `http://`. Check the server with the checker of the spec repository:

```
python3 check/check_ams_source.py http://<host>:<port>                                  # read-only
python3 check/check_ams_source.py http://<host>:<port> --write --printer 1 --spool A --spool-b B
```

`--write` assigns spools to a real printer. Read the notes on the U1 PAXX adapter in
[`adapters.md`](adapters.md) first.
