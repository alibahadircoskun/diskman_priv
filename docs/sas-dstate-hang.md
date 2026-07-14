# SAS disks: permanent `D`-state hangs (and the host prerequisite that prevents them)

This is a **host-level prerequisite** for running diskmanager, not an app bug. If it is not
set, pulling or losing a SAS disk (e.g. mid `sg_format`) leaves the operating process stuck
forever and slowly wedges the machine. Read this before setting diskmanager up on a new box.

## Symptom

- Load average climbs into the **tens or hundreds** while CPU is almost idle and RAM is free.
- Many processes stuck in uninterruptible sleep (`D` state) for **hours or days**, e.g.
  `sg_format`, `hdparm`, `badblocks`, `dmraid`, `lvm`, `systemd-udevd`.
- They **cannot be killed** — not even `kill -9` — and their count only grows over time.
- `uptime` load ≈ number of stuck processes (each `D` task counts toward load average even
  though it uses no CPU).

Quick confirmation:

```bash
ps -eo stat | grep -c '^D'                       # how many are stuck
ps -eo pid,stat,etime,wchan:24,comm | awk '$2 ~ /D/'   # what/where they're stuck
uptime                                            # high load, but...
top -bn1 | head -12                               # ...CPU is idle
```

## Root cause

The disks sit behind an LSI HBA driven by the `mpt3sas` module (the host may report
`mpt2sas` in `proc_name` — same driver). Two knobs decide what happens when a command is
issued to a disk that gets pulled or stops responding:

| Setting | Bad (default here) | Effect |
|---|---|---|
| `mpt3sas` module param `missing_delay` | `-1,-1` | The controller holds I/O to a missing/pulled disk **indefinitely** |
| SCSI host `eh_deadline` | `off` | The SCSI error handler has **no deadline** and can loop forever |

With both open, an in-flight command to a disappeared disk is **never failed**, so the
process that issued it sleeps in `D` permanently. Every subsequent probe (udev, dmraid,
another format) that touches the bad disk adds another permanent `D` process. Nothing in
userspace — and nothing in diskmanager — can clear or prevent this; it is driver behavior
and must be set **system-wide**.

Confirm the current values:

```bash
cat /sys/module/mpt3sas/parameters/missing_delay      # bad: -1,-1
cat /sys/class/scsi_host/host*/eh_deadline            # bad: off
```

> Note: diskmanager already sets a tight per-disk `timeout` (see `disk.py`, `prep_for_format`)
> during a format. That is a useful finer bound, but it only covers the disk being formatted
> during a format. It does **not** replace the host-wide `missing_delay` / `eh_deadline`
> settings, which cover every disk and every code path (udev probes, health scans, etc.).

## The fix

Set both knobs system-wide:

- `mpt3sas.missing_delay=10,10` — fail I/O to a missing/pulled disk after ~10s
  (format: `<device_missing_delay>,<io_missing_delay>` in seconds).
- `scsi_mod.eh_deadline=10` — host-wide error-handler deadline (safety net for a
  present-but-sick disk that never returns).

**How you apply them depends on how the box boots.** Get this right — the wrong method
silently does nothing.

### Case A — Live-USB / casper boot (this deployment)

`/` is a RAM overlay that is **wiped on every reboot**, so `/etc/modprobe.d/…`,
`/etc/default/grub` + `update-grub`, and `/etc/udev/rules.d/…` **do not survive** and must
**not** be used here. The real, persistent boot parameters live in files on the USB stick.

1. Make the USB writable (it is normally mounted read-only at `/cdrom`):
   ```bash
   sudo mount -o remount,rw /cdrom
   ```
2. Back up, then edit both boot paths, inserting the params **before** the `---` separator:

   `/cdrom/boot/grub/grub.cfg` (EFI) — the `Ubuntu` menuentry:
   ```
   # before
   linux /casper/vmlinuz file=/cdrom/preseed/ubuntu.seed maybe-ubiquity quiet splash ---
   # after
   linux /casper/vmlinuz file=/cdrom/preseed/ubuntu.seed maybe-ubiquity quiet splash mpt3sas.missing_delay=10,10 scsi_mod.eh_deadline=10 ---
   ```

   `/cdrom/isolinux/txt.cfg` (BIOS) — the `live` label:
   ```
   # before
   append file=/cdrom/preseed/ubuntu.seed initrd=/casper/initrd quiet splash ---
   # after
   append file=/cdrom/preseed/ubuntu.seed initrd=/casper/initrd quiet splash mpt3sas.missing_delay=10,10 scsi_mod.eh_deadline=10 ---
   ```
3. `sync` and reboot. The reboot is also the **only** way to clear any already-stuck `D`
   processes (nothing in userspace can). `missing_delay` cannot be applied live — its sysfs
   file is read-only and it only takes effect at module load.

`eh_deadline` alone *can* be tested live before you reboot (does not clear existing stuck
tasks, but proves the mechanism on future pulls):

```bash
echo 10 | sudo tee /sys/class/scsi_host/host0/eh_deadline
```

### Case B — Normal install to a real disk (non-live host)

Here `/etc` is persistent, so use the conventional locations:

```bash
# /etc/modprobe.d/mpt3sas.conf
options mpt3sas missing_delay=10,10
```
```bash
# add to GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub, then:
sudo update-grub
# GRUB_CMDLINE_LINUX_DEFAULT="... scsi_mod.eh_deadline=10"
```
Rebuild initramfs if needed (`sudo update-initramfs -u`) and reboot.

> Do not mix the two cases. On a live-USB, Case B edits are wiped/inert; on an installed
> host, editing files under `/cdrom` is meaningless.

## Verification (after reboot)

```bash
grep -o 'mpt3sas.missing_delay=[^ ]*' /proc/cmdline   # param present on the cmdline
cat /sys/module/mpt3sas/parameters/missing_delay      # -> 10,10
cat /sys/class/scsi_host/host0/eh_deadline            # -> 10
ps -eo stat | grep -c '^D'                            # -> ~0 (was high)
uptime                                                # load falls toward normal
```

Behavioral test (on a **spare/scratch** slot only): start an operation, pull the disk, and
confirm the process exits with an I/O error within ~10s instead of going permanent-`D`.

## Notes

- The fix prevents **future** hangs; it does not retroactively unstick existing `D`
  processes — only a reboot clears those.
- The SAS data disks are **not boot-critical** (the OS boots from USB). If a disk ever fails
  so hard it hangs the HBA itself and blocks boot, you can unplug the SAS disks, boot, then
  hot-plug them back and let diskmanager probe them at runtime.
- Possible future enhancement: have `setup.sh` detect a casper live boot and patch the USB
  boot files automatically, so this prerequisite is enforced rather than documented.
