from types import SimpleNamespace

import server_metrics


def test_metrics_auth_cache_and_rates(client, monkeypatch, tmp_path):
    assert client.get("/api/server/metrics").status_code == 401
    auth = {"Authorization": "Bearer k"}
    tick = [200.0]
    monkeypatch.setattr(server_metrics, "time", SimpleNamespace(monotonic=lambda: tick[0], time=lambda: 2000 + tick[0]))
    monkeypatch.setattr(server_metrics.psutil, "boot_time", lambda: 1000)
    cpu = iter([12, 45, 3])
    monkeypatch.setattr(server_metrics.psutil, "cpu_percent", lambda interval: next(cpu))
    monkeypatch.setattr(server_metrics.psutil, "net_io_counters", lambda: SimpleNamespace(
        bytes_recv=tick[0] * 25, bytes_sent=tick[0] * 4))
    monkeypatch.setattr(server_metrics.psutil, "virtual_memory", lambda: SimpleNamespace(total=1000, available=750))
    monkeypatch.setenv("RELAY_MEDIA_DIR", str(tmp_path / "uncreated" / "media"))

    def usage(path):
        if not path.is_dir():
            raise FileNotFoundError()
        assert path == tmp_path
        return SimpleNamespace(total=4000, used=1000, free=2800)

    monkeypatch.setattr(server_metrics.psutil, "disk_usage", usage)
    first = client.get("/api/server/metrics", headers=auth)
    assert first.headers["cache-control"] == "no-store"
    data = first.json()
    assert data["cpu_percent"] == 12 and data["uptime_seconds"] == 1200
    assert data["disk"] == dict(total=4000, used=1000, available=2800, reserved=200)
    assert data["memory"]["used"] == 250 and data["host"]["os"]
    assert data["network"]["rx_bytes_per_second"] is None
    assert not (tmp_path / "uncreated").exists()
    tick[0] += 1
    assert client.get("/api/server/metrics", headers=auth).json() == data
    tick[0] += 4
    next_sample = client.get("/api/server/metrics", headers=auth).json()
    assert next_sample["network"] == dict(rx_bytes_per_second=25, tx_bytes_per_second=4)
    assert [p["percent"] for p in next_sample["cpu_history"]] == [12, 45]
    tick[0] += 75
    after_pause = client.get("/api/server/metrics", headers=auth).json()
    assert len(after_pause["cpu_history"]) == 1 and after_pause["network"]["tx_bytes_per_second"] is None


def test_unreadable_archive_disk_does_not_report_zero(monkeypatch, tmp_path):
    def denied(path):
        raise PermissionError()
    monkeypatch.setattr(server_metrics.psutil, "disk_usage", denied)
    assert server_metrics.archive_disk(tmp_path) is None
