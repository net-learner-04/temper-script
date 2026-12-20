# temper-script

Monitor the CPU, GPU, drives and other temperature sensors visible to your operating system. Linux is the primary target. The monitor works with partial readings and reports unavailable devices separately.

## Quick start

Use Python 3.9 or later. Start with a single sample as your regular user. This command leaves the CSV directory untouched.

```bash
python3 main.py --once --no-log
```

Install the recommended Python packages to get the Rich terminal display and psutil sensor discovery.

```bash
python3 -m pip install -r requirements.txt
python3 main.py
```

Press Ctrl+C to stop. Use `--no-log` for live readings without writing CSV files. Use `--once` to print one sample and return status 0 if any reading was available, or 1 if none were available. Without Rich, the program prints plain text. Continuous output redirected to a file or pipe also uses plain text.

## Do I need sudo?

The program never requests elevated privileges. Many [Linux hardware monitoring files](https://docs.kernel.org/hwmon/sysfs-interface.html) are readable by regular users. If you see CPU or GPU temperatures but a drive reports `SMART access denied`, your account lacks access to that device.

For SMART readings on Rocky Linux, install smartmontools if needed.

```bash
sudo dnf install smartmontools
```

To check the affected drive directly, replace `/dev/sda` with your device.

```bash
sudo smartctl -A --json /dev/sda
```

If you trust the checkout, you can compare the full monitor's readings under sudo without creating root-owned CSV files.

```bash
sudo python3 main.py --once --no-log
```

The system Python used by sudo may have different packages from your virtual environment. Elevated access cannot expose sensors that hardware, firmware, an adapter, a VM or a container does not provide.

## Sensor sources

| Source | What the program reads |
| --- | --- |
| psutil | Available temperature groups, including Intel `coretemp`, AMD `k10temp`, `amdgpu`, ARM and board sensors |
| Linux sysfs | Hardware monitoring files when psutil returns no readings, plus thermal zones when a known CPU group is missing |
| NVIDIA | `nvidia-smi` when available and NVIDIA readings are missing from psutil |
| smartctl | NVMe controllers or a namespace fallback, plus whole `sd*` and `hd*` drives. The monitor requests a [standby check](https://manpages.debian.org/bookworm/smartmontools/smartctl.8.en.html) for non-NVMe drives |

The monitor skips partitions, invalid readings and devices without temperature data. Each external command has a four-second timeout. Up to four SMART requests run in parallel. Probes can take longer than the configured refresh interval. USB bridges, RAID controllers and virtual disks may require device-specific tools.

### Comparing readings

Compare the same sensor at approximately the same time. On an AMD system, `Tctl` is a CPU reading and `amdgpu_edge` is a GPU reading. A row such as `sda` reports the drive's SMART temperature. The summary maximum includes all displayed devices.

To check a drive directly, run the matching command below. For SATA, compare the raw Celsius reading, not the normalized SMART health score. For NVMe, compare the composite temperature with the controller reading.

```bash
sudo smartctl -A /dev/sda | grep -Ei 'temperature|airflow'
sudo smartctl -A /dev/nvme0 | grep -i 'temperature'
```

The monitor queries SMART on each sample and does not reuse a missing reading. A constant result can come from the drive itself. Displaying one decimal place does not increase the sensor's precision.

### Platform limits

Other operating systems can use available psutil sensors or `nvidia-smi`. Linux sysfs and Linux drive discovery require Linux. If no source provides temperatures, the monitor displays a diagnostic and continues polling in live mode.

## Logging and configuration

Each device gets a daily CSV file under `logs/` beside the script, such as `logs/Tctl_2026-09-26.csv` or `logs/sda_2026-09-26.csv`.

```csv
timestamp,temperature
2026-09-26 19:30:01,28.625
2026-09-26 19:30:02,29.0
```

Files roll over at local midnight. Cleanup runs on the first logged sample of each day. If an existing log belongs to root or the directory is read-only, the monitor reports the write error and keeps displaying readings. Use `--no-log` to skip both writing and cleanup.

Edit `config.py` to customize the defaults.

| Variable | Default | Purpose |
| --- | --- | --- |
| `LOG_DIR` | `./logs` | CSV directory |
| `KEEP_DAYS` | 7 | Retain this many calendar days including today. Set to 0 to disable cleanup |
| `INTERVAL` | 1 | Seconds between the end of a sample and the next probe |
| `TEMP_NORMAL_MAX` | 60 | Rich display changes from NORMAL to WARM at this temperature in °C |
| `TEMP_WARM_MAX` | 75 | WARM to HOT |
| `TEMP_HOT_MAX` | 90 | HOT to CRITICAL |

The color thresholds are shared display settings. Check each device's specifications when choosing limits.

## Tests

The offline tests use simulated sensors and temporary logs. They require no hardware, root access or network connection.

```bash
python3 -m unittest -v
```
