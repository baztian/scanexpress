import json
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "deploy/scanbd/scanbd-action-bridge.sh"
ADAPTER = ROOT / "scripts/scanbd_event_adapter.py"


class ScanbdBridgeTests(unittest.TestCase):
    def test_canon_dr_rules_use_rsync_safe_bridge_path(self):
        rules = (ROOT / "deploy/scanbd/canon-dr.conf.example").read_text()
        self.assertEqual(
            rules.count('script = "/usr/local/lib/scanexpress/scanbd-action-bridge.sh"'),
            2,
        )

    def test_forwards_explicit_target_or_falls_back_to_action(self):
        cases = (
            ("scanexpress_start", "", "scanexpress_start"),
            ("scanexpress_stop", "", "scanexpress_stop"),
            ("scan-color", "5", "5"),
            ("scan-color", "  ", "scan-color"),
            ("", "6", "6"),
        )
        for action, target, expected_target in cases:
            with self.subTest(action=action, target=target), tempfile.TemporaryDirectory() as temp_dir:
                directory = Path(temp_dir)
                wrapper = directory / WRAPPER.name
                shutil.copyfile(WRAPPER, wrapper)
                shutil.copyfile(ADAPTER, directory / ADAPTER.name)
                socket_path = directory / "events.sock"
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                    listener.bind(str(socket_path))
                    listener.listen(1)
                    listener.settimeout(3)
                    environment = {
                        **os.environ,
                        "SCANBD_ACTION": action,
                        "SCANBD_TARGET": target,
                        "SCANBD_DEVICE": "canon_dr:test",
                        "SCANEXPRESS_HARDWARE_SOCKET": str(socket_path),
                    }
                    process = subprocess.Popen(
                        ["sh", str(wrapper)], env=environment,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    )
                    try:
                        connection, _ = listener.accept()
                        with connection:
                            payload = json.loads(connection.recv(4096))
                            connection.sendall(b'{"status":"accepted"}\n')
                        stdout, stderr = process.communicate(timeout=3)
                    finally:
                        if process.poll() is None:
                            process.kill()
                            process.wait()
                self.assertEqual(process.returncode, 0, stdout + stderr)
                self.assertEqual(payload, {
                    "source": "scanbd", "target": expected_target, "device": "canon_dr:test"
                })

    def test_missing_action_and_target_fail_closed(self):
        environment = {**os.environ, "SCANBD_ACTION": "", "SCANBD_TARGET": ""}
        with tempfile.TemporaryDirectory() as temp_dir:
            wrapper = Path(temp_dir) / WRAPPER.name
            shutil.copyfile(WRAPPER, wrapper)
            shutil.copyfile(ADAPTER, Path(temp_dir) / ADAPTER.name)
            result = subprocess.run(
                ["sh", str(wrapper)], env=environment,
                capture_output=True, text=True, timeout=3,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SCANBD_TARGET is missing", result.stderr)


if __name__ == "__main__":
    unittest.main()
