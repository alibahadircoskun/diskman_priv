# Rebuilding this box from scratch

Procedure for reinstalling the disk-management host (Dell PowerEdge R510, hostname
`diskmakinesi`) onto a USB stick and restoring both applications.

Written after the host spent 210 days wedged by the `mpt3sas` D-state bug documented in
[`sas-dstate-hang.md`](./sas-dstate-hang.md). **Step 2 is the whole reason this document
exists — do not skip it.**

---

## 0. Before you wipe anything

Two things are needed, and **only one of them is on GitHub**.

| What | Where it lives | Contains |
|---|---|---|
| Source code | GitHub (see step 5) | both applications |
| `state-backup*.tar.gz` | **the USB you are about to erase** | everything gitignored |

The backup holds files that are deliberately **not** in git and cannot be regenerated:

- `inventory-mail-generator/.env` — `AI_API_URL`, `AI_API_KEY`, `AI_API_KEYS`, `AI_MODEL`
- `inventory-mail-generator/certs/` — TLS `key.pem` + `cert.pem`
- `inventory-mail-generator/db/` — the SQLite database
- `inventory-mail-generator/backups/`
- `/etc/ssh/` host keys and `/var/lib/tailscale/` node identity

Copy it off the machine **first**:

```bash
scp -r root@212.68.54.234:/cdrom/{state-backup*.tar.gz,apt-manual.txt,restore-kit} .
```

Cloning from GitHub without this tarball gives you code that will not start.

---

## 1. Install Ubuntu Server to the USB

Use the **Server** ISO, not Desktop — this host is headless and SSH-managed.
Enable **"Install OpenSSH server"** in the installer so it is reachable on first boot.

> **Pick the target disk by size and model, not by letter.** Device names shuffle between
> boots. The install target is the ~14.6 GB `Cruzer Blade`. Everything that is 900 GB is a
> SAS data disk — landing the installer on one of those destroys array members.

```bash
lsblk -o NAME,SIZE,MODEL,TRAN        # confirm before selecting
```

A cheap flash drive is a poor root filesystem (no wear levelling, no TRIM). Reduce writes:

```
# /etc/fstab      -> add noatime to the root mount
# /etc/systemd/journald.conf
Storage=volatile
```

Do not create a swap partition on the stick.

---

## 2. Apply the D-state fix — BEFORE touching any SAS disk

This is **Case B** from [`sas-dstate-hang.md`](./sas-dstate-hang.md). The old live-USB boot
used Case A; those `/cdrom/...` edits are inert on a real install and must not be reused.

```bash
# 1. module parameter
echo 'options mpt3sas missing_delay=10,10' | sudo tee /etc/modprobe.d/mpt3sas.conf

# 2. kernel cmdline: append to GRUB_CMDLINE_LINUX_DEFAULT
sudo sed -i 's/\(GRUB_CMDLINE_LINUX_DEFAULT="[^"]*\)"/\1 scsi_mod.eh_deadline=10"/' \
  /etc/default/grub

sudo update-grub
sudo update-initramfs -u
sudo reboot
```

### Verify after the reboot — do not proceed until all four are correct

```bash
grep -o 'scsi_mod.eh_deadline=[^ ]*' /proc/cmdline    # -> scsi_mod.eh_deadline=10
cat /sys/module/mpt3sas/parameters/missing_delay      # -> 10,10   (NOT -1,-1)
cat /sys/class/scsi_host/host0/eh_deadline            # -> 10
ps -eo stat | grep -c '^D'                            # -> 0
```

`missing_delay` showing `-1,-1` means the fix did **not** take. Stop and fix it before
running diskmanager, or you will rebuild the same 210-day wedge.

---

## 3. Base packages

```bash
sudo apt-get update
sudo apt-get install -y \
  git python3 python3-pip python3-venv \
  smartmontools sg3-utils hdparm nvme-cli \
  ipmitool \
  build-essential   # node-gyp needs this for better-sqlite3
```

Keep `ipmitool` installed permanently — local BMC access via `/dev/ipmi0` keeps working
even when the block layer is wedged, and it is the only way to force the hard reset that
clears a D-state pileup.

Node.js 18+ is required (`better-sqlite3` ^11):

```bash
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt-get install -y nodejs
node -v      # must be >= 18
```

---

## 4. Restore SSH / Tailscale identity (optional but recommended)

Restoring these means the box returns as the *same* host — no changed SSH fingerprint and
no Tailscale re-authentication.

```bash
sudo tar xzf state-backup-2.tar.gz -C / etc/ssh
sudo systemctl restart ssh

sudo tar xzf state-backup.tar.gz -C / root/.ssh
sudo chmod 700 /root/.ssh && sudo chmod 600 /root/.ssh/*

curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo systemctl stop tailscaled
sudo tar xzf state-backup-2.tar.gz -C / var/lib/tailscale
sudo systemctl start tailscaled
sudo tailscale up --hostname=diskmakinesi     # -> 100.64.177.22
```

Static network config, if the installer did not carry it over:

```
address  212.68.54.234/29
gateway  212.68.54.233
```

Note DNS: once Tailscale is up it serves MagicDNS on `100.100.100.100`. That is circular
during a rebuild — use `1.1.1.1` until Tailscale is running.

---

## 5. Clone both repositories

> **The latest work is not on `main`.** A default `git clone` gives you stale code.
> Use the branches below.

```bash
cd /root

git clone -b docs/sas-dstate-hang git@github.com:alibahadircoskun/diskmanager.git
git clone -b dev git@github.com:alibahadircoskun/inventory-mail-generator.git
```

| Repo | Branch to use |
|---|---|
| `diskmanager` | `docs/sas-dstate-hang` |
| `inventory-mail-generator` | `dev` |

Requires the restored `/root/.ssh/id_ed25519` (step 4), or use HTTPS URLs instead.

---

## 6. diskmanager

`setup.sh` installs CLI and web dependencies, installs HDSentinel if missing, links `disk`
into `/usr/local/bin`, installs the pinned Python deps from `requirements.txt`
(Flask 3.0.3, Flask-Limiter 3.8.0), and optionally installs the systemd web service.

```bash
cd /root/diskmanager
sudo ./setup.sh --enable-web
```

Other flags: `--reset-web-env` (rewrite `/etc/default/diskmanager-web` from repo defaults),
`--skip-web-service`, `--help`.

Verify:

```bash
systemctl status diskmanager-web
disk --help
pytest -q            # test suite
```

Service config lives at `/etc/default/diskmanager-web`; repo defaults are in
`systemd/diskmanager-web.env` (`HOST`, `PORT` only — no secrets).

---

## 7. inventory-mail-generator

Code comes from git; **everything it needs to actually run comes from the backup.**

```bash
cd /root/inventory-mail-generator
npm install                      # needs Node >= 18 and build-essential

# restore the gitignored state - NOT in the repo
tar xzf ~/state-backup-2.tar.gz -C / \
  root/inventory-mail-generator/.env \
  root/inventory-mail-generator/certs \
  root/inventory-mail-generator/db \
  root/inventory-mail-generator/backups
```

If `.env` is genuinely lost, rebuild it from `.env.example` — but `AI_API_KEY` must be
reissued from the provider, it exists nowhere else.

If `certs/` is lost, regenerate a self-signed pair (`server.js` reads
`certs/key.pem` and `certs/cert.pem`; it will not start without them):

```bash
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout certs/key.pem -out certs/cert.pem -subj "/CN=diskmakinesi"
```

Run it:

```bash
npm start        # HTTPS on PORT, plain HTTP on HTTP_PORT
```

`HTTP_PORT` defaults to `PORT + 1`; set `HTTP_PORT=0` to disable the plain-HTTP listener
entirely. A **lost `db/`** means losing inventory history — there is no other copy.

---

## 8. iDRAC (do this while you are physically at the machine)

The BMC is already configured and waiting:

```
IP       10.50.1.7
Netmask  255.255.252.0
Gateway  10.50.1.1
NIC mode dedicated
IPMI-over-LAN  enabled (was disabled - this was a real blocker)
```

It has never been reachable because **the dedicated iDRAC port is not cabled.** Plug it in
while you have hands on the box. `eno2` is also free (`carrier=0`).

Once reachable, this replaces every future trip to the server room:

```bash
ipmitool -I lanplus -H 10.50.1.7 -U root -P <password> chassis status
ipmitool -I lanplus -H 10.50.1.7 -U root -P <password> chassis power cycle
```

That power-cycle is the documented escape from a D-state wedge — `reboot` and `shutdown`
cannot work once the host is in that state.

---

## 9. Worth doing on the new install

`sas-dstate-hang.md` closes by suggesting `setup.sh` should *enforce* the `missing_delay` /
`eh_deadline` prerequisite rather than document it — detect the boot type, check the two
sysfs values, and refuse to run (or loudly warn) when they are wrong. On a persistent
install that is straightforward, and it would have prevented the outage that produced this
document.
