# diskmanager

Disk management tool for SAS/SATA shelves using fixed PHY paths.

`disk.py` provides:
- Health checks via Hard Disk Sentinel
- Interactive low-level format (`sg_format`)
- Live format progress monitor
- Quick read speed test
- Missing slot detection

## Requirements

- Ubuntu/Debian-like system
- Root access
- Python 3.8+
- `sg3-utils` (`sg_format`, `sg_requests`)
- `smartmontools` (`smartctl`)
- `util-linux` (`lsblk`, `blockdev`)
- Python web dependencies from `requirements.txt` (pinned versions)
- Hard Disk Sentinel Linux console binary at `/root/HDSentinel`
- **SAS HBA must fail I/O to pulled/missing disks** (`mpt3sas.missing_delay`,
  `scsi_mod.eh_deadline`) — otherwise a pulled disk hangs the operating process forever.
  Set this up per host boot type before use: see [docs/sas-dstate-hang.md](docs/sas-dstate-hang.md).

## Install

From the repo directory:

```bash
cd /root/diskmanager
sudo bash ./setup.sh
```

Installer script name is `setup.sh`.

Useful setup flags:

```bash
# Enable diskmanager-web at boot
sudo bash ./setup.sh --enable-web

# Replace /etc/default/diskmanager-web from repo defaults
sudo bash ./setup.sh --reset-web-env

# Install CLI + deps only (skip web service install)
sudo bash ./setup.sh --skip-web-service
```

Manual install:

```bash
cd /root/diskmanager
sudo apt-get update
sudo apt-get install -y python3 python3-pip sg3-utils smartmontools util-linux unzip wget ca-certificates
sudo python3 -m pip install -r ./requirements.txt || sudo python3 -m pip install --break-system-packages -r ./requirements.txt
```

Download HDSentinel:

```bash
cd /tmp
wget -q "https://www.hdsentinel.com/hdslin/hdsentinel-020c-x64.zip" -O hdsentinel.zip
unzip -o hdsentinel.zip -d hdsentinel_tmp
sudo mv hdsentinel_tmp/HDSentinel /root/HDSentinel
sudo chmod +x /root/HDSentinel
rm -rf hdsentinel.zip hdsentinel_tmp
```

Make command available globally:

```bash
sudo chmod +x ./disk.py ./install_web_service.sh ./run_web_service.sh
sudo ln -sf "$(pwd)/disk.py" /usr/local/bin/disk
```

## Usage

Run menu:

```bash
sudo disk
```

Or run subcommands directly:

```bash
sudo disk health
sudo disk health --dump
sudo disk health --raw
sudo disk format
sudo disk progress
sudo disk speedtest
sudo disk missing
sudo disk debug-zero /dev/sdX
```

## Web UI as a Service (survives shell exit)

`setup.sh` installs system dependencies, installs pinned Python web dependencies from
`requirements.txt`, installs/updates the `diskmanager-web` systemd service, and restarts
it (unless `--skip-web-service` is used).

Common setup flags:

```bash
# Enable diskmanager-web at boot
sudo bash ./setup.sh --enable-web

# Replace /etc/default/diskmanager-web from repo defaults
sudo bash ./setup.sh --reset-web-env

# Install CLI + dependencies only (skip service install/update)
sudo bash ./setup.sh --skip-web-service
```

Install/update only the web service with one command:

```bash
cd /root/diskmanager
sudo bash ./install_web_service.sh
```

Optional install flags:

```bash
# Enable at boot
sudo bash ./install_web_service.sh --enable

# Disable at boot
sudo bash ./install_web_service.sh --disable

# Replace /etc/default/diskmanager-web from repo defaults
sudo bash ./install_web_service.sh --reset-env

# Update files without restarting the service
sudo bash ./install_web_service.sh --no-restart
```

`install_web_service.sh` also rewrites `WorkingDirectory` and `ExecStart` in the
installed unit so the service points to the current repo location.
It runs a runner preflight (`run_web_service.sh --help`) and exits early if Flask
dependencies are missing.

Installed paths:

- Unit: `/etc/systemd/system/diskmanager-web.service`
- Service env file: `/etc/default/diskmanager-web` (copied first-time from `systemd/diskmanager-web.env`)

Start/stop/restart/status:

```bash
sudo systemctl start diskmanager-web
sudo systemctl stop diskmanager-web
sudo systemctl restart diskmanager-web
sudo systemctl status diskmanager-web
```

View live logs:

```bash
sudo journalctl -u diskmanager-web -f
```

Run the web app directly (without systemd):

```bash
cd /root/diskmanager
sudo bash ./run_web_service.sh
```

Override bind address/port (either env vars or args):

```bash
sudo env HOST=127.0.0.1 PORT=8890 bash ./run_web_service.sh
sudo bash ./run_web_service.sh --host 127.0.0.1 --port 8890
```

Runner supports `PYTHON_BIN` override:

```bash
sudo env PYTHON_BIN=/usr/bin/python3 bash ./run_web_service.sh --host 0.0.0.0 --port 8880
```

Optional boot autostart (disabled by default):

```bash
sudo systemctl enable diskmanager-web
```

Verify it survives shell close:

```bash
sudo systemctl start diskmanager-web
exit
# reconnect later
sudo systemctl status diskmanager-web
```

## Web UI Slot Command Center

- Bays support multi-select.
- Click a bay to toggle it in/out of selection.
- Right-click a bay or slots table row to open a quick actions menu (`Health`, `Zeroed`, `Speed`, `Format`, `Monitor`) for the current multi-selection.
- Slots table rows also support multi-select via click/checkbox, and each row has direct `Health`, `Speed`, `Format`, and `Monitor` action buttons.
- Quick selection shortcuts are available: `Select Present`, `Invert`, and `Clear Selection`.
- Keyboard shortcuts: `R` refresh, `H` show health, `P` select present, `I` invert, `C` clear selection, `A` toggle table select-all.
- Table checkbox selection supports Shift-click range select.
- The most recently selected bay is used as the primary detail slot.
- Selection summary always shows selected vs actionable counts.
- `Health`, `Speed Test`, `Format`, and `Monitor` actions only run on selected `PRESENT` disks.
- If no disks are present, the status line shows slot-missing state and actions stay disabled with concise reason text.
- Monitor polling is batched through one `POST /api/format/poll` request per tick for active paths.
- Monitor auto-stops when all monitored selected paths reach terminal states (`done`/`failed`/`missing`).

## Web UI Logs Tab

- Top navigation includes `Slots` and `Logs`.
- `Logs` loads on first tab open and refreshes only when `Refresh Logs` is clicked.
- The viewer loads the latest 500 lines first (oldest-to-newest within that window).
- Use `Load Older Logs` to page backward in additional 500-line chunks.
- Repeated burst events (same event+level+second) are grouped into one expandable row.
- The source path is runtime-resolved from `disk.LOGFILE`, and the UI shows the absolute source path plus last refresh timestamp.

## Command Notes

- `health`
  - Uses PHY symlink paths (`/dev/disk/by-path/...-phy...`) for detection.
  - Shows live scan progress with elapsed time and scanned device count.
  - Prints slot-aligned health table for detected disks.
- `health --dump`
  - Includes full HDSentinel dump after the table.
  - Annotates dump device lines with slot numbers where possible.
- `health --raw`
  - Prints raw HDSentinel output directly (legacy behavior).
- `missing`
  - Shows all expected slots (sorted from slot `0` upward) and marks `PRESENT` or `MISSING`.
  - Includes `Device`, `Serial`, and `Model` columns.
- `format`
  - Interactive destructive format flow using `sg_format`.
  - Requires typing `YES` to confirm.
- `progress`
  - Live monitor for `sg_format` state across selected disks.
- `speedtest`
  - Runs direct read test (`dd iflag=direct`) and prints per-disk read speed.

## Known Issue: stuck `D`-state processes

If a SAS disk is pulled or dies while an operation is running and the HBA is not configured
to fail I/O to missing disks, the operating process gets stuck in uninterruptible (`D`) sleep
**forever** — it cannot be killed, load average climbs while CPU stays idle, and instances
accumulate until reboot. This is a host/driver prerequisite, not an app bug.

Fix: set `mpt3sas.missing_delay=10,10` and `scsi_mod.eh_deadline=10` system-wide. The correct
method differs between a live-USB boot and a normal install — full runbook, diagnosis, and
verification in [docs/sas-dstate-hang.md](docs/sas-dstate-hang.md).

## Safety

- Run as `root`.
- `format` permanently erases disk data.
- Verify selected devices and slots before confirming.

## Log

Operations are logged next to `disk.py` in the install directory:

```text
<install-dir>/diskops.log
```

Check the active runtime log path:

```bash
cd <install-dir>
python3 -c 'from pathlib import Path; import disk; print(Path(disk.LOGFILE).resolve())'
```

Legacy hardcoded locations like `/var/log/diskops.log` are no longer used.
