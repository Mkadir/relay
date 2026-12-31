from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import disk_alerts
import downloads


def test_disk_alert_rearms_only_below_85(monkeypatch):
    send = Mock()
    monkeypatch.setattr(disk_alerts, "notify", send)
    readings = iter([89, 90, 99, 85, 90, 84, 91])
    monkeypatch.setattr(disk_alerts, "archive_disk", lambda path: dict(
        total=100, used=next(readings), available=5))
    warned = False
    for count in [0, 1, 1, 1, 1, 1, 2]:
        warned = disk_alerts.check("token", "123", warned)
        assert send.call_count == count
    assert "91.0%" in send.call_args.args[2]


@pytest.mark.parametrize("cpu,ram", [(91, 30), (10, 93)])
def test_resource_recovery(monkeypatch, cpu, ram):
    scheduler = downloads.Scheduler()
    scheduler.capacity = 4
    scheduler.running["b"] = 4
    monkeypatch.setattr(downloads.psutil, "cpu_percent", lambda: cpu)
    monkeypatch.setattr(downloads.psutil, "virtual_memory", lambda: SimpleNamespace(percent=ram))

    def tick():
        scheduler.sampled -= 6
        scheduler.total += 6000
        scheduler.sample()
        return scheduler.capacity

    assert tick() == 2
    cpu, ram = 85, 40
    assert tick() == 2
    cpu = 20
    scheduler.policies[""].limit = 3
    assert [tick() for _ in range(6)] == [2, 2, 3, 3, 3, 3]
