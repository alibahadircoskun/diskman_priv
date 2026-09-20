from types import SimpleNamespace

import pytest

from web import app as web_app


@pytest.fixture(autouse=True)
def _reset_web_state():
    with web_app._progress_lock:
        web_app._progress_states.clear()
    with web_app._format_procs_lock:
        web_app._format_procs.clear()
    with web_app._format_jobs_lock:
        web_app._format_jobs.clear()
    web_app._polling_cancelled.clear()

    with web_app._health_cache_lock:
        web_app._health_cache_by_path.clear()
        web_app._health_cache_at = 0.0
    with web_app._zeroed_cache_lock:
        web_app._zeroed_cache.clear()

    yield

    with web_app._progress_lock:
        web_app._progress_states.clear()
    with web_app._format_procs_lock:
        web_app._format_procs.clear()
    with web_app._format_jobs_lock:
        web_app._format_jobs.clear()
    web_app._polling_cancelled.clear()
    with web_app._health_cache_lock:
        web_app._health_cache_by_path.clear()
        web_app._health_cache_at = 0.0
    with web_app._zeroed_cache_lock:
        web_app._zeroed_cache.clear()


@pytest.fixture(autouse=True)
def _no_external_format_probe(monkeypatch):
    # Keep the sg_requests probe for externally started formats off the host in tests;
    # tests that exercise it patch this back.
    monkeypatch.setattr(web_app, "_path_reports_format_in_progress", lambda path: False)


@pytest.fixture
def client():
    web_app.app.config["TESTING"] = True
    with web_app.app.test_client() as c:
        yield c


def _fake_device(path: str, port: str, serial: str = "SERIAL1"):
    dev = web_app._disk.Device(path, port)
    dev.serial = serial
    dev.model = "MODELX"
    dev.size = "1.8T"
    dev.fmt_status = "512"
    dev.zeroed = ""
    dev.health = "?"
    return dev


def _fake_discover(devices, calls=None):
    def _discover(*, settle=True):
        if calls is not None:
            calls.append(settle)
        return list(devices)
    return _discover


def _write_test_log(path, count):
    lines = [f"2026-03-11 00:00:00,000 INFO line-{i}" for i in range(count)]
    payload = "\n".join(lines) + ("\n" if lines else "")
    path.write_text(payload, encoding="utf-8")
    return lines


def test_api_missing_skips_zeroed_probe_and_overlays_cache(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-001")
    calls = {"zeroed": 0}

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "enrich_fmt_status", lambda devices: None)

    def _count_zeroed(devices):
        calls["zeroed"] += 1

    monkeypatch.setattr(web_app._disk, "enrich_zeroed_status", _count_zeroed)
    web_app._store_zeroed_cache(dev.path, dev.serial, "zero")

    res = client.get("/api/missing")
    assert res.status_code == 200
    data = res.get_json()
    slot_row = next(s for s in data["slots"] if s["slot"] == dev.slot)
    assert slot_row["status"] == "PRESENT"
    assert slot_row["device"]["zeroed"] == "zero"
    assert calls["zeroed"] == 0


def test_api_missing_uses_fast_discover_without_settle(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-fast-missing")
    discover_calls = []

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev], discover_calls))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "enrich_fmt_status", lambda devices: None)

    res = client.get("/api/missing")
    assert res.status_code == 200
    assert discover_calls == [False]


def test_api_missing_always_rediscovers_and_manual_refresh_settles_udev(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    first = _fake_device("/dev/sda", port, serial="S-before-refresh")
    refreshed = _fake_device("/dev/sdb", port, serial="S-after-refresh")
    discover_calls = []
    discoveries = [[first], [refreshed], [first]]

    def _discover(*, settle=True):
        discover_calls.append(settle)
        return discoveries.pop(0)

    monkeypatch.setattr(web_app._disk, "discover", _discover)
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "enrich_fmt_status", lambda devices: None)

    first_res = client.get("/api/missing")
    second_res = client.get("/api/missing")
    settled_res = client.get("/api/missing?refresh=1")

    assert first_res.status_code == second_res.status_code == settled_res.status_code == 200
    first_slot = next(s for s in first_res.get_json()["slots"] if s["slot"] == first.slot)
    second_slot = next(s for s in second_res.get_json()["slots"] if s["slot"] == first.slot)
    settled_slot = next(s for s in settled_res.get_json()["slots"] if s["slot"] == first.slot)
    assert first_slot["device"]["serial"] == "S-before-refresh"
    assert second_slot["device"]["serial"] == "S-after-refresh"
    assert settled_slot["device"]["serial"] == "S-before-refresh"
    assert discover_calls == [False, False, True]


def test_zeroed_cache_does_not_leak_to_hot_swapped_disk_on_same_path():
    port = web_app._disk.PORTS[0]
    old_disk = _fake_device("/dev/sda", port, serial="S-old")
    new_disk = _fake_device("/dev/sda", port, serial="S-new")

    web_app._store_zeroed_cache(old_disk.path, old_disk.serial, "zero")
    web_app._apply_zeroed_cache([new_disk])

    assert new_disk.zeroed == ""


def test_zeroed_cache_requires_same_path_and_serial():
    old_disk = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-same")
    moved_disk = _fake_device("/dev/sdb", web_app._disk.PORTS[1], serial="S-same")

    web_app._store_zeroed_cache(old_disk.path, old_disk.serial, "zero")
    web_app._apply_zeroed_cache([moved_disk])

    assert moved_disk.zeroed == ""


def test_api_discover_uses_fast_discover_without_settle(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-fast-discover")
    discover_calls = []

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev], discover_calls))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "enrich_fmt_status", lambda devices: None)

    res = client.get("/api/discover")
    assert res.status_code == 200
    assert discover_calls == [False]


def test_api_health_returns_409_when_every_requested_path_is_formatting(monkeypatch, client):
    dev = _fake_device("/dev/sdu", web_app._disk.PORTS[0], serial="S-900")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    # A live/ongoing format: re-poll leaves the state non-terminal, so it blocks.
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)
    with web_app._progress_lock:
        web_app._progress_states[dev.path] = SimpleNamespace(status="formatting")

    res = client.post("/api/health", json={"devices": [dev.path]})
    assert res.status_code == 409
    payload = res.get_json()
    assert payload["code"] == "format_active"
    assert dev.path in payload["active_paths"]


def _stub_hdsentinel(monkeypatch, calls):
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.Path, "exists", lambda self: True)

    def _run(cmd, *a, **k):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(web_app.subprocess, "run", _run)
    monkeypatch.setattr(web_app._disk, "_parse_hdsentinel_health", lambda out, devices: None)


def test_api_health_scans_idle_disks_when_another_disk_is_formatting(monkeypatch, client):
    idle = _fake_device("/dev/sde", web_app._disk.PORTS[0], serial="S-101")
    formatting = _fake_device("/dev/sdf", web_app._disk.PORTS[1], serial="S-102")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([idle, formatting]))
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)
    calls = []
    _stub_hdsentinel(monkeypatch, calls)

    with web_app._progress_lock:
        web_app._progress_states[formatting.path] = SimpleNamespace(status="formatting")

    res = client.post("/api/health", json={"devices": [idle.path, formatting.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert [d["path"] for d in payload["devices"]] == [idle.path]
    assert payload["code"] == "format_active"
    assert payload["blocked_paths"] == [formatting.path]
    assert payload["errors"] == [
        {"path": formatting.path, "error": "format active", "code": "format_active"}
    ]

    # HDSentinel must never be pointed at the disk being formatted.
    devlists = [cmd[cmd.index("-onlydevs") + 1] for cmd in calls if "-onlydevs" in cmd]
    assert devlists == [idle.port]


def test_api_health_without_requested_devices_skips_only_formatting_disk(monkeypatch, client):
    idle = _fake_device("/dev/sde", web_app._disk.PORTS[0], serial="S-201")
    formatting = _fake_device("/dev/sdf", web_app._disk.PORTS[1], serial="S-202")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([idle, formatting]))
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)
    calls = []
    _stub_hdsentinel(monkeypatch, calls)

    with web_app._progress_lock:
        web_app._progress_states[formatting.path] = SimpleNamespace(status="formatting")

    res = client.post("/api/health", json={})
    assert res.status_code == 200
    payload = res.get_json()
    assert [d["path"] for d in payload["devices"]] == [idle.path]
    assert payload["blocked_paths"] == [formatting.path]


def test_api_health_skips_externally_started_format(monkeypatch, client):
    idle = _fake_device("/dev/sde", web_app._disk.PORTS[0], serial="S-301")
    external = _fake_device("/dev/sdf", web_app._disk.PORTS[1], serial="S-302")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([idle, external]))
    calls = []
    _stub_hdsentinel(monkeypatch, calls)
    monkeypatch.setattr(
        web_app, "_path_reports_format_in_progress", lambda path: path == external.path
    )

    res = client.post("/api/health", json={"devices": [idle.path, external.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert [d["path"] for d in payload["devices"]] == [idle.path]
    assert payload["blocked_paths"] == [external.path]


def test_api_health_not_blocked_when_stale_state_resolves(monkeypatch, client):
    # A lingering non-terminal state from an interrupted format (no live proc).
    # A new disk now occupies the same path; re-polling resolves it to terminal,
    # so health must NOT be blocked.
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-new-disk")
    dev.health = "?"

    stale_state = web_app._disk.DevState(dev)
    stale_state.status = "waiting"
    with web_app._progress_lock:
        web_app._progress_states[dev.path] = stale_state

    def _resolve_terminal(state):
        state.status = "done"

    monkeypatch.setattr(web_app._disk, "_poll", _resolve_terminal)
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.Path, "exists", lambda self: True)
    monkeypatch.setattr(
        web_app.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
    )
    monkeypatch.setattr(web_app._disk, "_parse_hdsentinel_health", lambda out, devices: None)

    res = client.post("/api/health", json={"devices": [dev.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert "code" not in payload
    assert payload["devices"][0]["path"] == dev.path


def test_health_cache_hit_when_path_and_serial_match():
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-100")
    cached.health = "96"
    web_app._store_health_cache([cached])

    current = _fake_device("/dev/sda", port, serial="s-100")
    current.health = "?"

    hits, age = web_app._apply_health_cache([current])
    assert hits == 1
    assert age >= 0
    assert current.health == "96"


def test_health_cache_miss_when_serial_changed_for_same_path():
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-100")
    cached.health = "96"
    web_app._store_health_cache([cached])

    swapped = _fake_device("/dev/sda", port, serial="S-200")
    swapped.health = "?"

    hits, _age = web_app._apply_health_cache([swapped])
    assert hits == 0
    assert swapped.health == "?"


def test_health_cache_miss_when_current_serial_blank():
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-100")
    cached.health = "96"
    web_app._store_health_cache([cached])

    unknown = _fake_device("/dev/sda", port, serial="")
    unknown.health = "?"

    hits, _age = web_app._apply_health_cache([unknown])
    assert hits == 0
    assert unknown.health == "?"


def test_health_cache_require_output_reuses_output_when_path_and_serial_match():
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-100")
    cached.health = "96"
    cached.hdsentinel_output = "HDD Device slot 0: /dev/sda\nHealth       : 96 %"
    cached.smartctl_output = "=== START OF SMART DATA SECTION ==="
    web_app._store_health_cache([cached])

    current = _fake_device("/dev/sda", port, serial="s-100")
    current.health = "?"

    hits, _age = web_app._apply_health_cache([current], require_output=True)
    assert hits == 1
    assert current.health == "96"
    assert "HDD Device slot 0" in current.hdsentinel_output
    assert "SMART DATA" in current.smartctl_output


def test_health_cache_require_output_misses_when_serial_changed():
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-100")
    cached.health = "96"
    cached.hdsentinel_output = "cached output"
    cached.smartctl_output = "cached smartctl"
    web_app._store_health_cache([cached])

    swapped = _fake_device("/dev/sda", port, serial="S-200")
    swapped.health = "?"

    hits, _age = web_app._apply_health_cache([swapped], require_output=True)
    assert hits == 0
    assert swapped.health == "?"
    assert swapped.hdsentinel_output == ""
    assert swapped.smartctl_output == ""


def test_api_health_include_output_returns_per_device_output(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-HDS")
    calls = []
    hds_output = (
        f"HDD Device 0: {dev.port}\n"
        "HDD Model ID : MODELX\n"
        "Health       : 97 %\n"
        "Performance  : 100 %\n"
        "  The status of the hard disk is perfect.\n"
    )
    smartctl_output = "=== START OF SMART DATA SECTION ===\nSMART overall-health self-assessment test result: PASSED\n"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.Path, "exists", lambda self: True)
    monkeypatch.setattr(web_app._disk.shutil, "which", lambda cmd: "/usr/bin/smartctl" if cmd == "smartctl" else None)

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == web_app._disk.HDSENTINEL:
            return SimpleNamespace(returncode=0, stdout=hds_output.encode("utf-8"))
        if cmd[0] == "/usr/bin/smartctl":
            return SimpleNamespace(returncode=0, stdout=smartctl_output, stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(web_app.subprocess, "run", fake_run)

    res = client.post("/api/health", json={"devices": [dev.path], "include_output": True})

    assert res.status_code == 200
    payload = res.get_json()
    assert payload["rc"] == 0
    assert len(payload["devices"]) == 1
    assert payload["devices"][0]["health"] == "97"
    assert payload["devices"][0]["hdsentinel_output"].startswith(f"HDD Device slot {dev.slot}: {dev.path}")
    assert "SMART DATA SECTION" in payload["devices"][0]["smartctl_output"]
    assert calls == [
        [web_app._disk.HDSENTINEL, "-onlydevs", dev.port],
        ["/usr/bin/smartctl", "-a", "-d", "scsi", dev.path],
    ]


def test_api_health_include_output_uses_cached_output(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-cache")
    cached.health = "95"
    cached.hdsentinel_output = f"HDD Device slot {cached.slot}: {cached.path}\nHealth       : 95 %"
    cached.smartctl_output = "=== START OF SMART DATA SECTION ==="
    web_app._store_health_cache([cached])

    current = _fake_device("/dev/sda", port, serial="s-cache")
    current.health = "?"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([current]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("subprocess.run should not be called")))

    res = client.post("/api/health", json={"devices": [current.path], "include_output": True})

    assert res.status_code == 200
    payload = res.get_json()
    assert payload["cached"] is True
    assert payload["devices"][0]["health"] == "95"
    assert "HDD Device slot" in payload["devices"][0]["hdsentinel_output"]
    assert "SMART DATA" in payload["devices"][0]["smartctl_output"]


def test_api_health_force_refresh_bypasses_cached_output(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-refresh")
    cached.health = "95"
    cached.hdsentinel_output = f"HDD Device slot {cached.slot}: {cached.path}\nHealth       : 95 %"
    cached.smartctl_output = "cached smartctl"
    web_app._store_health_cache([cached])

    current = _fake_device("/dev/sda", port, serial="S-refresh")
    hds_output = (
        f"HDD Device 0: {current.port}\n"
        "Health       : 91 %\n"
        "Performance  : 100 %\n"
    )
    smartctl_output = "smartctl refreshed output"
    calls = []

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([current]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.Path, "exists", lambda self: True)
    monkeypatch.setattr(web_app._disk.shutil, "which", lambda cmd: "/usr/bin/smartctl" if cmd == "smartctl" else None)

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == web_app._disk.HDSENTINEL:
            return SimpleNamespace(returncode=0, stdout=hds_output.encode("utf-8"))
        if cmd[0] == "/usr/bin/smartctl":
            return SimpleNamespace(returncode=0, stdout=smartctl_output, stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(web_app.subprocess, "run", fake_run)

    res = client.post("/api/health", json={
        "devices": [current.path],
        "include_output": True,
        "force_refresh": True,
    })

    assert res.status_code == 200
    payload = res.get_json()
    assert "cached" not in payload
    assert payload["devices"][0]["health"] == "91"
    assert payload["devices"][0]["smartctl_output"] == smartctl_output.strip()
    assert calls == [
        [web_app._disk.HDSENTINEL, "-onlydevs", current.port],
        ["/usr/bin/smartctl", "-a", "-d", "scsi", current.path],
    ]


def test_api_health_include_output_timeout_returns_partial_data(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    dev = _fake_device("/dev/sda", port, serial="S-timeout")
    partial = (
        f"HDD Device 0: {dev.port}\n"
        "Health       : 88 %\n"
        "Performance  : 100 %\n"
    )

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app.Path, "exists", lambda self: True)
    monkeypatch.setattr(web_app._disk.shutil, "which", lambda cmd: "/usr/bin/smartctl" if cmd == "smartctl" else None)

    def fake_run(cmd, **kwargs):
        if cmd[0] == web_app._disk.HDSENTINEL:
            exc = web_app.subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 0), output=partial.encode("utf-8"))
            exc.stdout = partial.encode("utf-8")
            raise exc
        if cmd[0] == "/usr/bin/smartctl":
            return SimpleNamespace(returncode=0, stdout="smartctl partial companion\n", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(web_app.subprocess, "run", fake_run)

    res = client.post("/api/health", json={"devices": [dev.path], "include_output": True})

    assert res.status_code == 200
    payload = res.get_json()
    assert payload["timeout"] is True
    assert payload["rc"] == 124
    assert payload["devices"][0]["health"] == "88"
    assert f"HDD Device slot {dev.slot}: {dev.path}" in payload["devices"][0]["hdsentinel_output"]
    assert payload["devices"][0]["smartctl_output"] == "smartctl partial companion"


def test_api_health_busy_does_not_return_cached_data_for_serial_mismatch(monkeypatch, client):
    port = web_app._disk.PORTS[0]
    cached = _fake_device("/dev/sda", port, serial="S-old")
    cached.health = "93"
    web_app._store_health_cache([cached])

    current = _fake_device("/dev/sda", port, serial="S-new")
    current.health = "?"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([current]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    locked = web_app._health_scan_lock.acquire(blocking=False)
    assert locked is True
    try:
        res = client.post("/api/health", json={"devices": [current.path]})
    finally:
        web_app._health_scan_lock.release()

    assert res.status_code == 409
    payload = res.get_json()
    assert "already running" in payload["error"].lower()


def test_api_speedtest_returns_409_for_requested_active_path(monkeypatch, client):
    active_path = "/dev/sdu"
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)
    with web_app._progress_lock:
        web_app._progress_states[active_path] = SimpleNamespace(status="waiting")

    res = client.post("/api/speedtest", json={"devices": [active_path]})
    assert res.status_code == 409
    payload = res.get_json()
    assert payload["code"] == "format_active"
    assert active_path in payload["active_paths"]


def test_api_speedtest_returns_model_and_logs_incremental_rows(monkeypatch, client):
    dev_a = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-A")
    dev_b = _fake_device("/dev/sdb", web_app._disk.PORTS[1], serial="S-B")
    dev_a.model = "MODEL-A"
    dev_b.model = "MODEL-B"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev_a, dev_b]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    logs = []
    monkeypatch.setattr(web_app._disk, "log", lambda msg: logs.append(msg))
    monkeypatch.setattr(
        web_app._disk,
        "speedtest_read",
        lambda path: {
            "speed": "160 MB/s" if path == dev_a.path else "172 MB/s",
            "method": "dd",
            "reason": None,
        },
    )

    res = client.post(
        "/api/speedtest",
        json={"devices": [dev_a.path, dev_b.path], "run_id": "run-123"},
    )
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["run_id"] == "run-123"
    assert [r["device"] for r in payload["results"]] == [dev_a.path, dev_b.path]
    assert [r["serial"] for r in payload["results"]] == [dev_a.serial, dev_b.serial]
    assert [r["model"] for r in payload["results"]] == [dev_a.model, dev_b.model]
    assert [r["speed"] for r in payload["results"]] == ["160 MB/s", "172 MB/s"]
    assert len(logs) == 2
    assert all("SPEEDTEST run=run-123 " in line for line in logs)
    assert all("method=dd" in line for line in logs)
    assert any(f"dev={dev_a.path}" in line for line in logs)
    assert any(f"dev={dev_b.path}" in line for line in logs)


def test_api_speedtest_returns_sg_fallback_speed(monkeypatch, client):
    dev = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-SG")
    dev.model = "MODEL-SG"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    logs = []
    monkeypatch.setattr(web_app._disk, "log", lambda msg: logs.append(msg))
    monkeypatch.setattr(
        web_app._disk,
        "speedtest_read",
        lambda path: {"speed": "239.89 MB/s", "method": "sg_dd", "reason": None},
    )

    res = client.post("/api/speedtest", json={"devices": [dev.path], "run_id": "run-sg"})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["results"] == [{
        "device": dev.path,
        "slot": dev.slot,
        "serial": dev.serial,
        "model": dev.model,
        "speed": "239.89 MB/s",
    }]
    assert len(logs) == 1
    assert "method=sg_dd" in logs[0]
    assert "read=239.89 MB/s" in logs[0]


def test_api_speedtest_returns_reason_when_dd_and_sg_fail(monkeypatch, client):
    dev = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-FAIL")

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    logs = []
    monkeypatch.setattr(web_app._disk, "log", lambda msg: logs.append(msg))
    monkeypatch.setattr(
        web_app._disk,
        "speedtest_read",
        lambda path: {
            "speed": "no data",
            "method": "sg_dd",
            "reason": "block read failed; sg_io fallback failed",
        },
    )

    res = client.post("/api/speedtest", json={"devices": [dev.path], "run_id": "run-fail"})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["results"][0]["speed"] == "no data"
    assert payload["results"][0]["reason"] == "block read failed; sg_io fallback failed"
    assert len(logs) == 1
    assert "method=sg_dd" in logs[0]
    assert "reason=block read failed; sg_io fallback failed" in logs[0]


def test_api_speedtest_returns_reason_when_sg_device_missing(monkeypatch, client):
    dev = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-NOSG")

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    logs = []
    monkeypatch.setattr(web_app._disk, "log", lambda msg: logs.append(msg))
    monkeypatch.setattr(
        web_app._disk,
        "speedtest_read",
        lambda path: {
            "speed": "no data",
            "method": "dd",
            "reason": "block read failed; sg_io unsupported",
        },
    )

    res = client.post("/api/speedtest", json={"devices": [dev.path], "run_id": "run-nosg"})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["results"][0]["speed"] == "no data"
    assert payload["results"][0]["reason"] == "block read failed; sg_io unsupported"
    assert len(logs) == 1
    assert "method=dd" in logs[0]
    assert "reason=block read failed; sg_io unsupported" in logs[0]


def test_api_zeroed_scan_updates_cache_and_discover_overlay(monkeypatch, client):
    port = web_app._disk.PORTS[1]
    dev = _fake_device("/dev/sdb", port, serial="S-002")

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "enrich_fmt_status", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "_is_disk_zeroed", lambda path: "data")

    scan = client.post("/api/zeroed/scan", json={"devices": [dev.path]})
    assert scan.status_code == 200
    scan_payload = scan.get_json()
    assert scan_payload["errors"] == []
    assert scan_payload["results"][0]["device"] == dev.path
    assert scan_payload["results"][0]["zeroed"] == "data"

    discover = client.get("/api/discover")
    assert discover.status_code == 200
    listed = discover.get_json()
    assert listed[0]["path"] == dev.path
    assert listed[0]["zeroed"] == "data"


def test_api_zeroed_scan_skips_when_requested_path_formatting(monkeypatch, client):
    port = web_app._disk.PORTS[2]
    dev = _fake_device("/dev/sdc", port, serial="S-003")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)

    with web_app._progress_lock:
        web_app._progress_states[dev.path] = SimpleNamespace(status="formatting")

    res = client.post("/api/zeroed/scan", json={"devices": [dev.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["code"] == "format_active"
    assert payload["results"] == []
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["code"] == "format_active"
    assert payload["errors"][0]["path"] == dev.path
    assert dev.path in payload["blocked_paths"]


def test_api_zeroed_scan_returns_partial_for_mixed_formatting(monkeypatch, client):
    dev_a = _fake_device("/dev/sde", web_app._disk.PORTS[0], serial="S-101")
    dev_b = _fake_device("/dev/sdf", web_app._disk.PORTS[1], serial="S-102")
    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev_a, dev_b]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)

    def fake_zeroed(path):
        return "zero" if path == dev_a.path else "data"

    monkeypatch.setattr(web_app._disk, "_is_disk_zeroed", fake_zeroed)
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: None)

    with web_app._progress_lock:
        web_app._progress_states[dev_b.path] = SimpleNamespace(status="formatting")

    res = client.post("/api/zeroed/scan", json={"devices": [dev_a.path, dev_b.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["code"] == "format_active"
    assert dev_b.path in payload["blocked_paths"]
    assert len(payload["results"]) == 1
    assert payload["results"][0]["device"] == dev_a.path
    assert payload["results"][0]["zeroed"] == "zero"
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["path"] == dev_b.path
    assert payload["errors"][0]["code"] == "format_active"


def test_format_start_invalidates_zeroed_cache(monkeypatch, client):
    port = web_app._disk.PORTS[3]
    dev = _fake_device("/dev/sdd", port, serial="S-004")

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev]))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "prep_for_format", lambda path: None)
    monkeypatch.setattr(web_app._disk, "sg_device", lambda path: "/dev/sg-test")
    monkeypatch.setattr(web_app._disk, "log", lambda msg: None)
    monkeypatch.setattr(web_app.Path, "is_block_device", lambda self: True)

    class _FakeProc:
        def poll(self):
            return None

    monkeypatch.setattr(web_app.subprocess, "Popen", lambda *args, **kwargs: _FakeProc())
    monkeypatch.setattr(web_app.time, "sleep", lambda *_: None)

    web_app._store_zeroed_cache(dev.path, dev.serial, "zero")
    with web_app._zeroed_cache_lock:
        assert len(web_app._zeroed_cache) == 1

    res = client.post("/api/format/start", json={"devices": [dev.path]})
    assert res.status_code == 200
    payload = res.get_json()
    assert dev.path in payload["started"]

    with web_app._zeroed_cache_lock:
        assert len(web_app._zeroed_cache) == 0


def test_api_format_poll_skips_discover_when_states_already_tracked(monkeypatch, client):
    dev = _fake_device("/dev/sda", web_app._disk.PORTS[0], serial="S-poll-existing")
    discover_calls = []

    with web_app._progress_lock:
        web_app._progress_states[dev.path] = web_app._disk.DevState(dev)

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev], discover_calls))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: setattr(state, "status", "waiting"))

    res = client.post("/api/format/poll", json={"devices": [dev.path]})
    assert res.status_code == 200
    assert discover_calls == []


def test_api_format_poll_seeds_missing_state_with_fast_discover(monkeypatch, client):
    dev = _fake_device("/dev/sdb", web_app._disk.PORTS[1], serial="S-poll-seed")
    discover_calls = []

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([dev], discover_calls))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "_poll", lambda state: setattr(state, "status", "waiting"))

    res = client.post("/api/format/poll", json={"devices": [dev.path]})
    assert res.status_code == 200
    assert discover_calls == [False]
    payload = res.get_json()
    assert payload["devices"][0]["path"] == dev.path


def test_api_format_poll_refreshes_tracked_terminal_state(monkeypatch, client):
    stale_dev = _fake_device("/dev/sdg", web_app._disk.PORTS[2], serial="S-poll-stale")
    fresh_dev = _fake_device("/dev/sdg", web_app._disk.PORTS[0], serial="S-poll-fresh")
    discover_calls = []

    with web_app._progress_lock:
        stale_state = web_app._disk.DevState(stale_dev)
        stale_state.status = "done_nostart"
        stale_state.ever_started = True
        stale_state.progress = 100.0
        web_app._progress_states[stale_dev.path] = stale_state

    polled_states = []

    def _mark_waiting(state):
        polled_states.append(state)
        state.status = "waiting"

    monkeypatch.setattr(web_app._disk, "discover", _fake_discover([fresh_dev], discover_calls))
    monkeypatch.setattr(web_app._disk, "enrich_lsblk", lambda devices: None)
    monkeypatch.setattr(web_app._disk, "_poll", _mark_waiting)

    res = client.post("/api/format/poll", json={"devices": [stale_dev.path]})
    assert res.status_code == 200
    assert discover_calls == [False]

    payload = res.get_json()
    assert payload["devices"][0]["path"] == stale_dev.path
    assert payload["devices"][0]["status"] == "waiting"

    refreshed_state = web_app._progress_states[stale_dev.path]
    assert refreshed_state is polled_states[0]
    assert refreshed_state is not stale_state


def test_api_logs_default_limit_returns_pagination_metadata(monkeypatch, tmp_path, client):
    log_path = tmp_path / "diskops.log"
    all_lines = _write_test_log(log_path, 620)
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    res = client.get("/api/logs")
    assert res.status_code == 200
    payload = res.get_json()

    assert payload["ok"] is True
    assert payload["source"] == str(log_path)
    assert payload["limit"] == 500
    assert payload["offset"] == 0
    assert payload["returned_count"] == 500
    assert payload["line_count"] == 500
    assert payload["has_more"] is True
    assert payload["next_offset"] == 500
    assert payload["lines"] == all_lines[-500:]


def test_api_logs_limit_offset_pagination_windows_do_not_overlap(monkeypatch, tmp_path, client):
    log_path = tmp_path / "diskops.log"
    all_lines = _write_test_log(log_path, 620)
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    page1 = client.get("/api/logs?limit=200&offset=0").get_json()
    page2 = client.get("/api/logs?limit=200&offset=200").get_json()
    page3 = client.get("/api/logs?limit=200&offset=400").get_json()
    page4 = client.get("/api/logs?limit=200&offset=600").get_json()

    assert page1["lines"] == all_lines[420:620]
    assert page2["lines"] == all_lines[220:420]
    assert page3["lines"] == all_lines[20:220]
    assert page4["lines"] == all_lines[0:20]

    assert page1["has_more"] is True and page1["next_offset"] == 200
    assert page2["has_more"] is True and page2["next_offset"] == 400
    assert page3["has_more"] is True and page3["next_offset"] == 600
    assert page4["has_more"] is False and page4["next_offset"] is None

    assert set(page1["lines"]).isdisjoint(set(page2["lines"]))
    assert set(page2["lines"]).isdisjoint(set(page3["lines"]))
    assert set(page3["lines"]).isdisjoint(set(page4["lines"]))


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=5001",
        "limit=notanint",
        "offset=-1",
        "offset=notanint",
    ],
)
def test_api_logs_rejects_invalid_limit_offset(monkeypatch, tmp_path, client, query):
    log_path = tmp_path / "diskops.log"
    _write_test_log(log_path, 10)
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    res = client.get(f"/api/logs?{query}")
    assert res.status_code == 400
    payload = res.get_json()
    assert payload["ok"] is False
    assert "Invalid" in payload["error"]
    assert payload["source"] == str(log_path)


def test_api_logs_has_more_next_offset_boundary(monkeypatch, tmp_path, client):
    log_path = tmp_path / "diskops.log"
    all_lines = _write_test_log(log_path, 3)
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    first = client.get("/api/logs?limit=2&offset=0").get_json()
    second = client.get("/api/logs?limit=2&offset=2").get_json()
    third = client.get("/api/logs?limit=2&offset=3").get_json()

    assert first["lines"] == all_lines[1:3]
    assert first["returned_count"] == 2
    assert first["has_more"] is True
    assert first["next_offset"] == 2

    assert second["lines"] == all_lines[0:1]
    assert second["returned_count"] == 1
    assert second["has_more"] is False
    assert second["next_offset"] is None

    assert third["lines"] == []
    assert third["returned_count"] == 0
    assert third["has_more"] is False
    assert third["next_offset"] is None


def test_api_logs_delete_selected_lines_from_tail_occurrences(monkeypatch, tmp_path, client):
    log_path = tmp_path / "diskops.log"
    lines = [
        "2026-03-11 00:00:00,000 INFO alpha",
        "2026-03-11 00:00:01,000 INFO beta",
        "2026-03-11 00:00:02,000 INFO alpha",
        "2026-03-11 00:00:03,000 INFO gamma",
    ]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    res = client.post("/api/logs/delete", json={"lines": [lines[2], lines[3]]})
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["ok"] is True
    assert payload["removed_count"] == 2
    assert payload["remaining_count"] == 2
    assert payload["source"] == str(log_path)

    remaining = log_path.read_text(encoding="utf-8").splitlines()
    assert remaining == [lines[0], lines[1]]


def test_api_logs_delete_rejects_invalid_payload(monkeypatch, tmp_path, client):
    log_path = tmp_path / "diskops.log"
    _write_test_log(log_path, 5)
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    res = client.post("/api/logs/delete", json={"lines": []})
    assert res.status_code == 400
    payload = res.get_json()
    assert payload["ok"] is False
    assert "Missing 'lines' list." in payload["error"]


def test_api_logs_delete_returns_404_when_log_missing(monkeypatch, tmp_path, client):
    log_path = tmp_path / "missing.log"
    monkeypatch.setattr(web_app, "disk_logfile_path", lambda: str(log_path))

    res = client.post("/api/logs/delete", json={"lines": ["line"]})
    assert res.status_code == 404
    payload = res.get_json()
    assert payload["ok"] is False
    assert payload["source"] == str(log_path)
    assert payload["error"] == "Log file not found."
