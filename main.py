"""Terminal monitor. No privilege escalation is performed by the program."""

import argparse
from datetime import date
import sys
import time

from collectors import all_dev_temp
from config import INTERVAL
import logger

try:
    from rich.console import Console, Group
    from rich.live import Live
    from rich.text import Text
    from display import render
except ImportError:
    Console = None


def _sample(log_enabled, last_cleanup):
    warnings = []
    readings = all_dev_temp(warnings)
    if log_enabled and readings:
        try:
            logger.create_log_dir()
            today = date.today()
            if last_cleanup != today:
                warnings.extend(logger.delete_old_log())
                last_cleanup = today
            warnings.extend(logger.write_log(readings))
        except OSError as exc:
            warnings.append(f"CSV logging unavailable: {exc}")
    return readings, warnings, last_cleanup


def _plain(readings, warnings):
    lines = [f"{device}: {temp:.1f} C" for device, temp in readings.items()]
    if not lines:
        lines.append("No temperature data available.")
    lines.extend(f"Warning: {message}" for message in warnings)
    print("\n".join(lines), flush=True)


def start(once=False, log_enabled=True):
    """Keep probing so that hot-plugged and temporarily unavailable devices recover."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    console = Console() if Console is not None else None
    live = None
    last_cleanup = None
    try:
        if not once and console is not None and console.is_terminal:
            live = Live(console=console, auto_refresh=False)
            live.start()
        while True:
            readings, warnings, last_cleanup = _sample(log_enabled, last_cleanup)
            if console is None or (not once and live is None):
                _plain(readings, warnings)
            else:
                frame = Group(render(readings), *(Text(msg, style="yellow") for msg in warnings))
                if live is None:
                    console.print(frame)
                else:
                    live.update(frame, refresh=True)
            if once:
                return 0 if readings else 1
            time.sleep(max(0.1, INTERVAL))
    except KeyboardInterrupt:
        return 0
    finally:
        if live is not None:
            live.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Monitor available temperature sensors.")
    parser.add_argument("--once", action="store_true", help="Show one sample and exit")
    parser.add_argument("--no-log", action="store_true", help="Do not write or clean up CSV files")
    args = parser.parse_args()
    sys.exit(start(once=args.once, log_enabled=not args.no_log))
