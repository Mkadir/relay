"""On-demand host telemetry for the authenticated overview."""
import platform
import time
from collections import deque
from functools import lru_cache
from pathlib import Path
from threading import Lock

import psutil
from fastapi import APIRouter, HTTPException, Request, Response

from file_archive import archive_root

router = APIRouter()


@lru_cache(maxsize=1)
def host_details():
    system = platform.system()
    os_name = f"{system} {platform.release()}"
    model = platform.processor() or platform.machine()
    if system == "Linux":
        try:
            os_name = platform.freedesktop_os_release().get("PRETTY_NAME", os_name)
        except OSError:
            pass
        try:
            with Path("/proc/cpuinfo").open() as info:
                for line in info:
                    key, _, value = line.partition(":")
                    if key.strip() in ("model name", "Hardware") and value.strip():
                        model = value.strip()
                        break
        except OSError:
            pass
    return {"os": os_name, "architecture": platform.machine(), "cpu_model": model,
            "logical_cpus": psutil.cpu_count()}


def archive_disk(path):
    # An installation with no incoming files may not have created the directory yet.
    path = path.absolute()
    for candidate in (path, *path.parents):
        try:
            usage = psutil.disk_usage(candidate)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        return {"total": usage.total, "used": usage.used, "available": usage.free,
                "reserved": max(0, usage.total - usage.used - usage.free)}
    return None


class ServerMonitor:
    def __init__(self):
        self.lock = Lock()
        self.cached = None
        self.sampled_at = 0.0
        self.network = None
        self.history = deque(maxlen=24)

    def snapshot(self):
        with self.lock:
            if self.cached and time.monotonic() - self.sampled_at < 3:
                return self.cached

            # A timed CPU sample also works when FastAPI dispatches successive
            # requests on different threads. Only the first reader pays this cost.
            cpu = psutil.cpu_percent(interval=0.15)
            memory = psutil.virtual_memory()
            disk = archive_disk(archive_root())
            counters = psutil.net_io_counters()
            now = time.monotonic()
            timestamp = time.time()
            elapsed = now - self.sampled_at
            rx = tx = None
            if counters and self.network and 0 < elapsed <= 20:
                if counters.bytes_recv >= self.network.bytes_recv and counters.bytes_sent >= self.network.bytes_sent:
                    rx = round((counters.bytes_recv - self.network.bytes_recv) / elapsed)
                    tx = round((counters.bytes_sent - self.network.bytes_sent) / elapsed)
            self.history.append((now, round(timestamp * 1000), cpu))
            self.cached = {
                "host": host_details(), "measured_at": round(timestamp * 1000),
                "uptime_seconds": max(0, int(timestamp - psutil.boot_time())),
                "cpu_percent": cpu,
                "cpu_history": [{"at": stamp, "age": round(now - t, 2), "percent": p}
                                for t, stamp, p in self.history if now - t < 60],
                "memory": {"total": memory.total, "available": memory.available,
                           "used": memory.total - memory.available},
                "disk": disk, "network": {"rx_bytes_per_second": rx, "tx_bytes_per_second": tx},
            }
            self.sampled_at, self.network = now, counters
            return self.cached


@router.get("/server/metrics")
def server_metrics(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return request.app.state.server_monitor.snapshot()
    except (OSError, psutil.Error):
        raise HTTPException(503, "Server ko‘rsatkichlarini o‘qib bo‘lmadi") from None
