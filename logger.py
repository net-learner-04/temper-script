"""Daily CSV logs. An unwritable directory must not stop monitoring."""

import csv
from datetime import datetime
import os
from pathlib import Path
import re
import stat

from config import LOG_DIR, KEEP_DAYS

HEADER = ["timestamp", "temperature"]


def _path(device, day):
    label = device[5:] if device.startswith("/dev/") else device
    name = re.sub(r"[^\w.-]", "_", label).strip(".")[:70] or "sensor"
    return Path(LOG_DIR) / f"{name}_{day}.csv"


def create_log_dir():
    directory = Path(LOG_DIR)
    if directory.is_symlink():
        raise OSError("Refusing to follow a log directory symlink")
    directory.mkdir(parents=True, exist_ok=True)


def delete_old_log():
    """Only remove dated monitor CSVs. Leave malformed or unrelated files alone."""
    today = datetime.now().date()
    warnings = []
    if KEEP_DAYS <= 0:
        return warnings
    for path in Path(LOG_DIR).glob("*.csv"):
        match = re.search(r"_(\d{4}-\d{2}-\d{2})\.csv$", path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            day = datetime.strptime(match.group(1), "%Y-%m-%d").date()
            if (today - day).days < KEEP_DAYS:
                continue
            with path.open("rb") as file:
                if file.readline(64).rstrip(b"\r\n") != b"timestamp,temperature":
                    continue
            path.unlink()
        except ValueError:
            continue
        except OSError as exc:
            warnings.append(f"Cannot clean up {path.name}: {exc}")
    return warnings


def _append(path, timestamp, temperature):
    # Do not follow a link or block on a named pipe, even when run with sudo.
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if path.is_symlink():
        raise OSError("Refusing to follow a log file symlink")
    fd = os.open(path, flags, 0o644)
    with os.fdopen(fd, "a", newline="", encoding="utf-8") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("Expected a regular log file")
        writer = csv.writer(file)
        if info.st_size == 0:
            writer.writerow(HEADER)
        writer.writerow([timestamp, temperature])


def write_log(datas):
    now = datetime.now()
    warnings = []
    for device, temp in datas.items():
        path = _path(device, now.date())
        try:
            _append(path, now.strftime("%Y-%m-%d %H:%M:%S"), temp)
        except OSError as exc:
            warnings.append(f"Cannot log {device}: {exc}")
    return warnings


def read_log(dev_name):
    """Read today's complete rows, skipping any partially written sample."""
    path = _path(dev_name, datetime.now().date())
    with path.open("r", newline="", encoding="utf-8") as file:
        rows = csv.DictReader(file)
        return [(row["timestamp"], row["temperature"]) for row in rows
                if row.get("timestamp") and row.get("temperature")]
