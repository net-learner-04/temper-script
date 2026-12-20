"""Run with python3 -m unittest. No live hardware or root access required."""

from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import collectors
import logger
import main


def sensor(label, current):
    return SimpleNamespace(label=label, current=current)


def response(data, code=0):
    return SimpleNamespace(stdout=json.dumps(data), stderr="", returncode=code)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.enter = stack.enter_context
        self.root = Path(self.enter(tempfile.TemporaryDirectory()))
        self.enter(patch.object(collectors, "HWMON", self.root))
        self.enter(patch.object(collectors, "THERMAL", self.root))
        self.enter(patch.object(collectors, "psutil", None))
        self.enter(patch.object(collectors.shutil, "which", return_value=None))
        self.enter(patch.object(collectors.glob, "glob", return_value=[]))

    def test_amd_and_firebat(self):
        collectors.psutil = SimpleNamespace(sensors_temperatures=lambda: {
            "k10temp": [sensor("Tctl", 28.625)],
            "amdgpu": [sensor("edge", 31.0)],
        })
        collectors.shutil.which.side_effect = lambda tool: tool == "smartctl"
        collectors.glob.glob.side_effect = [[], ["/dev/sda", "/dev/sda1"], []]
        ata = {"ata_smart_attributes": {"table": [
            {"name": "Temperature_Celsius", "raw": {"value": 40}},
        ]}}
        with patch.object(collectors, "_run", return_value=response(ata)) as run:
            self.assertEqual(collectors.all_dev_temp(), {
                "Tctl": 28.625, "amdgpu edge": 31.0, "/dev/sda": 40.0})
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], "/dev/sda")

    def test_intel_duplicate_labels_and_bad_readings(self):
        collectors.psutil = SimpleNamespace(sensors_temperatures=lambda: {
            "coretemp": [sensor("Core 0", 43), sensor("Core 0", 44),
                         sensor("", None), sensor("", float("nan")), sensor("", 0)]
        })
        self.assertEqual(sorted(collectors.cpu_temp().values()), [0, 43, 44])

    def test_nvme_namespace_selection(self):
        collectors.glob.glob.side_effect = [
            ["/dev/nvme0n1", "/dev/nvme0", "/dev/nvme0n1p1", "/dev/nvme2n1"],
            ["/dev/sdaa1", "/dev/sdaa"], []]
        self.assertEqual(collectors._drives(), ["/dev/nvme0", "/dev/nvme2n1", "/dev/sdaa"])

    def test_each_sample_refreshes_drive_temperature(self):
        collectors.shutil.which.return_value = "smartctl"
        for device in ("/dev/sda", "/dev/nvme0"):
            with self.subTest(device=device), patch.object(collectors, "_drives", return_value=[device]):
                def reading(temp):
                    if device == "/dev/nvme0":
                        return response({"nvme_smart_health_information_log": {"temperature": temp}})
                    return response({"ata_smart_attributes": {"table": [
                        {"id": 194, "name": "Temperature_Celsius", "raw": {"value": temp}}
                    ]}})

                samples = [reading(40), reading(41), response({}), reading(39)]
                with patch.object(collectors, "_run", side_effect=samples) as run:
                    actual = [collectors.ssd_temp().get(device) for _ in samples]
                self.assertEqual(actual, [40, 41, None, 39])
                self.assertEqual(run.call_count, len(samples))

    def test_drives_fail_independently(self):
        devices = ["/dev/nvme0", "/dev/sda", "/dev/sdb", "/dev/sdc", "/dev/sdd"]
        collectors.shutil.which.side_effect = lambda tool: tool == "smartctl"
        collectors.glob.glob.side_effect = [[devices[0]], devices[1:], []]

        def smart(args):
            if args[-1] == "/dev/sda":
                raise subprocess.TimeoutExpired(args, 4)
            return {
                "/dev/nvme0": response({"nvme_smart_health_information_log": {"temperature": 38}}, 8),
                "/dev/sdb": response({"messages": ["Permission denied"]}, 2),
                "/dev/sdc": SimpleNamespace(stdout="?", stderr="", returncode=0),
                "/dev/sdd": response({}, 3),
            }[args[-1]]

        warnings = []
        with patch.object(collectors, "_run", side_effect=smart):
            self.assertEqual(collectors.all_dev_temp(warnings), {"/dev/nvme0": 38})
        for text in ("timed out", "access denied", "invalid smartctl", "asleep"):
            self.assertIn(text, " ".join(warnings))

    def test_prefer_decoded_ata_temperature(self):
        data = {"ata_smart_attributes": {"table": [None, {
            "name": "Temperature_Celsius",
            "raw": {"string": "35 (Min/Max 20/47)", "value": 1234567}}]}}
        self.assertEqual(collectors._drive_temperature(data), 35)
        data["temperature"] = {"current": 36}
        self.assertEqual(collectors._drive_temperature(data), 36)
        self.assertIsNone(collectors._drive_temperature({"ata_smart_attributes": None}))

    def test_sysfs_without_psutil(self):
        hw = self.root / "hwmon0"
        hw.mkdir()
        (hw / "name").write_text("cpu_thermal")
        (hw / "temp1_input").write_text("41250")
        (hw / "temp2_input").write_text("invalid")
        self.assertEqual(collectors.all_dev_temp(), {"cpu_thermal temp1": 41.25})

    def test_thermal_zone_after_api_error(self):
        def failed():
            raise PermissionError("blocked")
        collectors.psutil = SimpleNamespace(sensors_temperatures=failed)
        zone = self.root / "thermal_zone0"
        zone.mkdir()
        (zone / "type").write_text("soc_thermal")
        (zone / "temp").write_text("28000")
        self.assertEqual(collectors.all_dev_temp(), {"soc_thermal": 28})

    def test_gpu_and_missing_smartctl(self):
        collectors.shutil.which.side_effect = lambda tool: tool == "nvidia-smi"
        collectors.glob.glob.side_effect = [[], ["/dev/sda"], []]
        sample = SimpleNamespace(stdout="0, 49\n1, N/A", returncode=0)
        warnings = []
        with patch.object(collectors, "_run", return_value=sample):
            self.assertEqual(collectors.all_dev_temp(warnings), {"NVIDIA GPU 0": 49})
        self.assertIn("smartmontools", warnings[0])


class MonitorTests(unittest.TestCase):
    @unittest.skipIf(main.Console is None, "Rich is optional")
    def test_display_keeps_update_time_without_title(self):
        output = StringIO()
        console = main.Console(file=output, width=80)
        console.print(main.render({"Tctl": 26.75, "amdgpu edge": 27, "/dev/sda": 40}))
        text = output.getvalue()
        self.assertIn("Last update:", text)
        self.assertNotIn("DEVICE TEMPERATURE", text)
        self.assertIn("40.0", next(line for line in text.splitlines() if "sda" in line))

    def test_read_only_logs_do_not_hide_readings(self):
        with patch.object(main, "all_dev_temp", return_value={"Tctl": 29}), \
             patch.object(logger, "create_log_dir", side_effect=PermissionError("read-only")), \
             redirect_stdout(StringIO()) as output:
            self.assertEqual(main.start(once=True), 0)
        self.assertIn("Tctl", output.getvalue())
        self.assertIn("read-only", output.getvalue())

    def test_empty_one_shot_without_logs_or_rich(self):
        with patch.object(main, "all_dev_temp", return_value={}), \
             patch.object(main, "Console", None), \
             patch.object(logger, "create_log_dir") as create, redirect_stdout(StringIO()):
            self.assertEqual(main.start(once=True, log_enabled=False), 1)
        create.assert_not_called()

    def test_midnight_and_retention(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(logger, "LOG_DIR", tmp):
            with patch.object(logger, "datetime") as clock:
                for year in (2020, 2021):
                    clock.now.return_value = datetime(year, 1, 1)
                    self.assertFalse(logger.write_log({"/dev/sda": 40}))
                    self.assertEqual(logger.read_log("sda")[0][1], "40")
            root = Path(tmp)
            self.assertEqual(len(list(root.glob("sda*.csv"))), 2)
            unrelated = root / "other_2020-01-01.csv"
            unrelated.write_text("unrelated data")
            (root / "bad_2020-99-99.csv").touch()
            logger.delete_old_log()
            self.assertTrue(unrelated.exists())
            self.assertFalse(list(root.glob("sda*.csv")))


if __name__ == "__main__":
    unittest.main()
