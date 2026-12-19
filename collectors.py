import glob
import json
import re
import subprocess as sub
from pathlib import Path

import psutil


def cpu_temp():
    """Collect Intel and AMD CPU readings without including GPU sensors."""
    sensors = psutil.sensors_temperatures()
    readings = {}
    for chip in ("coretemp", "k10temp", "cpu_thermal"):
        for index, sensor in enumerate(sensors.get(chip, [])):
            if sensor.current is None:
                continue
            name = sensor.label or chip
            if name in readings:
                name = f"{chip} {name} {index}"
            readings[name] = sensor.current
    return readings


def _drive_temperature(result):
    """Prefer smartctl's decoded temperature over a vendor-specific raw value."""
    current = result.get("temperature", {}).get("current")
    if current is not None:
        return current
    nvme = result.get("nvme_smart_health_information_log", {})
    if nvme.get("temperature") is not None:
        return nvme["temperature"]

    attributes = result.get("ata_smart_attributes", {}).get("table", [])
    for name in ("Temperature_Celsius", "Airflow_Temperature_Cel"):
        for attribute in attributes:
            if attribute.get("name") != name:
                continue
            raw = attribute.get("raw", {})
            # A raw integer can pack min/max readings alongside the current one.
            match = re.match(r"^(-?\d{1,3})\b", str(raw.get("string", raw.get("value"))))
            if match:
                return int(match.group(1))
    return None


def ssd_temp():
    """Query one NVMe controller per drive and whole non-rotating sd devices."""
    dev_files = glob.glob("/dev/nvme*") + glob.glob("/dev/sd*")
    return_datas = dict()

    for dev in sorted(dev_files):
        if not re.fullmatch(r"/dev/(nvme\d+|sd[a-z]+)", dev):
            continue
        if dev.startswith("/dev/sd"):
            rotational = Path("/sys/block") / Path(dev).name / "queue/rotational"
            try:
                if rotational.read_text().strip() == "1":
                    continue
            except OSError:
                # Some environments expose the device without its sysfs entry.
                pass

        try:
            json_data = sub.run(
                ["smartctl", "-A", "--json", dev], capture_output=True, text=True
            )
            # SMART health warnings can accompany valid temperature data.
            if json_data.returncode < 0 or json_data.returncode & 3:
                continue
            temp = _drive_temperature(json.loads(json_data.stdout))
            if isinstance(temp, (int, float)):
                return_datas[dev] = temp
        except FileNotFoundError:
            print("The smartctl package is not installed.")
            break
        except PermissionError as e:
            print(f"You do not have permission: {e}")
        except json.JSONDecodeError as e:
            print(f"JSON parsing failure: {e}")
    
    return return_datas


def all_dev_temp():
    '''Combines the results of `cpu_temp()` 
    and `ssd_temp()` into a single dictionary and returns it.'''
    result = {}
    result.update(cpu_temp())
    result.update(ssd_temp())
    return result
