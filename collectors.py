"""Independent sensor sources. A failed sensor must not hide other readings."""

import glob
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess as sub
from concurrent.futures import ThreadPoolExecutor

try:
    import psutil
except ImportError:
    psutil = None

CPU_CHIPS = {"coretemp", "k10temp", "k8temp", "zenpower", "cpu_thermal", "cpu-thermal"}
HWMON = Path("/sys/class/hwmon")
THERMAL = Path("/sys/class/thermal")
TIMEOUT = 4
SENSOR_ERROR = getattr(psutil, "Error", OSError)


def _temperature(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and -273.15 <= value <= 250 else None


def _add(readings, name, value):
    temp = _temperature(value)
    if temp is None:
        return
    name = " ".join(str(name).split()) or "sensor"
    key = name
    index = 2
    while key in readings:
        key = f"{name} #{index}"
        index += 1
    readings[key] = temp


def _text(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _millidegrees(path):
    try:
        return int(_text(path)) / 1000
    except (ValueError, OverflowError):
        return None


def _sysfs_sensors():
    """Fallback for Linux systems without a working psutil sensor API."""
    for folder in sorted(HWMON.glob("hwmon*")):
        chip = _text(folder / "name") or folder.name
        for path in sorted(folder.glob("temp[0-9]*_input")):
            label = _text(path.with_name(path.name.replace("_input", "_label")))
            yield chip, label or path.stem.split("_")[0], _millidegrees(path)


def _sensors(warnings, cpu_only=False):
    readings = {}
    chips = set()
    get_sensors = getattr(psutil, "sensors_temperatures", None)
    if get_sensors:
        try:
            sensors = get_sensors() or {}
        except (OSError, ValueError, RuntimeError, SENSOR_ERROR) as exc:
            warnings.append(f"Sensor API unavailable: {exc}")
            sensors = {}
        if not isinstance(sensors, dict):
            sensors = {}
        for chip, entries in sensors.items():
            if not isinstance(chip, str) or (cpu_only and chip not in CPU_CHIPS):
                continue
            if not isinstance(entries, (list, tuple)):
                continue
            for sensor in entries:
                current = _temperature(getattr(sensor, "current", None))
                if current is None:
                    continue
                label = getattr(sensor, "label", "")
                name = label if chip in CPU_CHIPS and label else f"{chip} {label or ''}"
                _add(readings, name, current)
                chips.add(chip)

    try:
        if not readings:
            for chip, label, current in _sysfs_sensors():
                if not cpu_only or chip in CPU_CHIPS:
                    _add(readings, f"{chip} {label}", current)
                    if current is not None:
                        chips.add(chip)
        if not chips.intersection(CPU_CHIPS):
            for zone in sorted(THERMAL.glob("thermal_zone*")):
                name = _text(zone / "type") or zone.name
                if (not cpu_only or "cpu" in name.lower()) and name not in chips:
                    _add(readings, name, _millidegrees(zone / "temp"))
    except OSError as exc:
        warnings.append(f"Linux sensors unavailable: {exc}")
    return readings


def cpu_temp():
    return _sensors([], cpu_only=True)


def _drive_temperature(result):
    """Prefer smartctl's decoded current value over packed ATA raw data."""
    for section, key in (("temperature", "current"),
                         ("nvme_smart_health_information_log", "temperature")):
        data = result.get(section)
        if isinstance(data, dict):
            temp = _temperature(data.get(key))
            if temp is not None:
                return temp
    ata = result.get("ata_smart_attributes")
    if not isinstance(ata, dict) or not isinstance(ata.get("table"), list):
        return None
    for name in ("Temperature_Celsius", "Airflow_Temperature_Cel", "Temperature_Internal"):
        for attr in ata["table"]:
            if not isinstance(attr, dict) or attr.get("name") != name:
                continue
            raw = attr.get("raw")
            if not isinstance(raw, dict):
                continue
            match = re.match(r"^\s*(-?\d{1,3})\b", str(raw.get("string", "")))
            temp = _temperature(match.group(1) if match else raw.get("value"))
            if temp is not None:
                return temp
    return None


def _drives():
    """Skip partitions and probe just one device per NVMe controller."""
    paths = sorted(glob.glob("/dev/nvme*") + glob.glob("/dev/sd*") + glob.glob("/dev/hd*"))
    devices = {}
    for path in paths:
        match = re.fullmatch(r"(/dev/nvme\d+)(?:n\d+)?", path)
        if match:
            devices.setdefault(match.group(1), path)
        elif re.fullmatch(r"/dev/[sh]d[a-z]+", path):
            devices[path] = path
    return list(devices.values())


def _run(args):
    return sub.run(args, capture_output=True, text=True, encoding="utf-8",
                   errors="replace", timeout=TIMEOUT, env=dict(os.environ, LC_ALL="C"))


def _smart_sample(device):
    args = ["smartctl", "-A", "--json"]
    if not device.startswith("/dev/nvme"):
        args += ["-n", "standby,3"]
    try:
        proc = _run(args + [device])
    except sub.TimeoutExpired:
        return None, "SMART query timed out"
    except FileNotFoundError:
        return None, "smartctl missing (install smartmontools)"
    except OSError as exc:
        return None, str(exc)

    if proc.returncode == 3 and "standby,3" in args:
        return None, "drive asleep"
    output = (proc.stdout + proc.stderr).lower()
    if "permission denied" in output or "operation not permitted" in output:
        return None, "SMART access denied (try sudo for this drive)"
    # A nonzero smartctl health bit can accompany a valid temperature.
    if proc.returncode < 0 or proc.returncode & 3:
        return None, f"SMART unavailable (exit {proc.returncode})"
    try:
        data = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        return None, "invalid smartctl JSON"
    if not isinstance(data, dict):
        return None, "unexpected smartctl response"
    temp = _drive_temperature(data)
    return temp, None if temp is not None else "no SMART temperature"


def ssd_temp(warnings=None):
    readings = {}
    devices = _drives()
    if not devices:
        return readings
    if not shutil.which("smartctl"):
        if warnings is not None:
            warnings.append("Drive SMART unavailable: install smartmontools or check PATH.")
        return readings
    with ThreadPoolExecutor(max_workers=min(4, len(devices))) as pool:
        for device, (temp, reason) in zip(devices, pool.map(_smart_sample, devices)):
            if reason:
                if warnings is not None:
                    warnings.append(f"{device}: {reason}")
            else:
                readings[device] = temp
    return readings


def _nvidia(readings, warnings):
    if not shutil.which("nvidia-smi"):
        return
    try:
        proc = _run(["nvidia-smi", "--query-gpu=index,temperature.gpu",
                     "--format=csv,noheader,nounits"])
    except (OSError, sub.TimeoutExpired) as exc:
        warnings.append(f"NVIDIA: {exc}")
        return
    if proc.returncode:
        warnings.append(f"nvidia-smi unavailable (exit {proc.returncode})")
        return
    for line in proc.stdout.splitlines():
        index, _, temp = line.partition(",")
        if index.strip().isdigit():
            _add(readings, f"NVIDIA GPU {index.strip()}", temp)


def all_dev_temp(warnings=None):
    """Collect usable readings and optionally return diagnostics in warnings."""
    if warnings is None:
        warnings = []
    readings = _sensors(warnings)
    if not any(name.lower().startswith(("nvidia", "nouveau")) for name in readings):
        _nvidia(readings, warnings)
    drives = ssd_temp(warnings)
    # With one NVMe device we can identify the duplicate hwmon composite safely.
    nvme = [temp for dev, temp in drives.items() if dev.startswith("/dev/nvme")]
    if nvme == [readings.get("nvme Composite")] and "nvme Composite #2" not in readings:
        del readings["nvme Composite"]
    readings.update(drives)
    if not readings and not warnings:
        warnings.append("No readable sensors. Check the hardware drivers or VM sensor access.")
    return readings
