from types import SimpleNamespace

import disk


def test_parse_dd_speed_output_returns_rate():
    speed = disk._parse_dd_speed_output("1073741824 bytes copied, 6.0 s, 160 MB/s\n")
    assert speed == "160 MB/s"


def test_parse_dd_speed_output_returns_no_data_for_zero_bytes():
    speed = disk._parse_dd_speed_output(
        "dd: error reading '/dev/sda': Remote I/O error\n"
        "0+0 records in\n"
        "0+0 records out\n"
        "0 bytes copied, 0.00280908 s, 0.0 kB/s\n"
    )
    assert speed == "no data"


def test_parse_sg_dd_speed_output_returns_rate():
    speed = disk._parse_sg_dd_speed_output(
        "time to transfer data: 1.119014 secs at 239.89 MB/sec\n"
        "524288+0 records in\n"
        "524288+0 records out\n"
    )
    assert speed == "239.89 MB/s"


def test_parse_sg_dd_speed_output_returns_none_for_malformed_output():
    assert disk._parse_sg_dd_speed_output("524288+0 records in\n") is None


def test_speedtest_read_uses_dd_when_available(monkeypatch):
    calls = []

    def fake_run(cmd, capture_output, text, timeout):
        calls.append(list(cmd))
        if cmd[:2] == ["blockdev", "--getsize64"]:
            return SimpleNamespace(returncode=0, stdout="1099511627776\n", stderr="")
        if cmd and cmd[0] == "dd":
            return SimpleNamespace(
                returncode=0,
                stdout="",
                stderr="1073741824 bytes copied, 6.0 s, 160 MB/s\n",
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(disk.subprocess, "run", fake_run)
    monkeypatch.setattr(disk.shutil, "which", lambda _: None)
    monkeypatch.setattr(disk, "sg_device", lambda path: "/dev/sg-test")

    result = disk.speedtest_read("/dev/sda")

    assert result == {"speed": "160 MB/s", "method": "dd", "reason": None}
    assert all(cmd[0] != "sg_dd" for cmd in calls)


def test_speedtest_read_falls_back_to_sg_dd_after_zero_byte_dd(monkeypatch):
    def fake_run(cmd, capture_output, text, timeout):
        if cmd[:2] == ["blockdev", "--getsize64"]:
            return SimpleNamespace(returncode=0, stdout="1099511627776\n", stderr="")
        if cmd and cmd[0] == "dd":
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=(
                    "dd: error reading '/dev/sda': Remote I/O error\n"
                    "0+0 records in\n"
                    "0+0 records out\n"
                    "0 bytes copied, 0.00557217 s, 0.0 kB/s\n"
                ),
            )
        if cmd and cmd[0] == "sg_dd":
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    "time to transfer data: 1.119014 secs at 239.89 MB/sec\n"
                    "524288+0 records in\n"
                    "524288+0 records out\n"
                ),
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(disk.subprocess, "run", fake_run)
    monkeypatch.setattr(disk.shutil, "which", lambda cmd: "/usr/bin/sg_dd" if cmd == "sg_dd" else None)
    monkeypatch.setattr(disk, "sg_device", lambda path: "/dev/sg-test")

    result = disk.speedtest_read("/dev/sda")

    assert result == {"speed": "239.89 MB/s", "method": "sg_dd", "reason": None}


def test_speedtest_read_reports_reason_when_dd_and_sg_dd_fail(monkeypatch):
    def fake_run(cmd, capture_output, text, timeout):
        if cmd[:2] == ["blockdev", "--getsize64"]:
            return SimpleNamespace(returncode=0, stdout="1099511627776\n", stderr="")
        if cmd and cmd[0] == "dd":
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=(
                    "dd: error reading '/dev/sda': Remote I/O error\n"
                    "0+0 records in\n"
                    "0+0 records out\n"
                    "0 bytes copied, 0.00557217 s, 0.0 kB/s\n"
                ),
            )
        if cmd and cmd[0] == "sg_dd":
            return SimpleNamespace(returncode=99, stdout="", stderr="Some error occurred\n")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(disk.subprocess, "run", fake_run)
    monkeypatch.setattr(disk.shutil, "which", lambda cmd: "/usr/bin/sg_dd" if cmd == "sg_dd" else None)
    monkeypatch.setattr(disk, "sg_device", lambda path: "/dev/sg-test")

    result = disk.speedtest_read("/dev/sda")

    assert result == {
        "speed": "no data",
        "method": "sg_dd",
        "reason": "block read failed; sg_io fallback failed",
    }


def test_speedtest_read_skips_sg_fallback_when_sg_device_missing(monkeypatch):
    def fake_run(cmd, capture_output, text, timeout):
        if cmd[:2] == ["blockdev", "--getsize64"]:
            return SimpleNamespace(returncode=0, stdout="1099511627776\n", stderr="")
        if cmd and cmd[0] == "dd":
            return SimpleNamespace(
                returncode=1,
                stdout="",
                stderr=(
                    "dd: error reading '/dev/sda': Remote I/O error\n"
                    "0+0 records in\n"
                    "0+0 records out\n"
                    "0 bytes copied, 0.00557217 s, 0.0 kB/s\n"
                ),
            )
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(disk.subprocess, "run", fake_run)
    monkeypatch.setattr(disk.shutil, "which", lambda cmd: "/usr/bin/sg_dd" if cmd == "sg_dd" else None)
    monkeypatch.setattr(disk, "sg_device", lambda path: None)

    result = disk.speedtest_read("/dev/sda")

    assert result == {
        "speed": "no data",
        "method": "dd",
        "reason": "block read failed; sg_io unsupported",
    }
