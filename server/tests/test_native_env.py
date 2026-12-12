"""Native startup configuration tests, using disposable copies and no sockets."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SERVER = Path(__file__).resolve().parents[1]
PROBE = """
import json
import app
import mcp_server
print(json.dumps({
    "public": app.MCP_PUBLIC,
    "token": app.MCP_TOKEN,
    "hosts": app.MCP_ALLOWED_HOSTS,
    "origins": app.MCP_ALLOWED_ORIGINS,
    "min_push": mcp_server.MIN_PUSH_SECONDS,
    "device": app.device_config.ip,
    "config": str(app.SceneManager.CONFIG_FILE),
}))
"""


class NativeEnvTests(unittest.TestCase):
    def probe(self, dotenv=None, **settings):
        # Keep all temporary files inside this checkout and leave local .env/config alone.
        with tempfile.TemporaryDirectory(prefix=".env-test-", dir=SERVER / "tests") as directory:
            root = Path(directory)
            shutil.copyfile(SERVER / "app.py", root / "app.py")
            if dotenv is not None:
                (root / ".env").write_text(dotenv)
            env = {
                key: value for key, value in os.environ.items()
                if not key.startswith("MCP_") and key not in ("SCENE_CONFIG", "ESP32_IP", "PYTHON_DOTENV_DISABLED")
            }
            env.update(PYTHONPATH=str(SERVER), **settings)
            result = subprocess.run(
                [sys.executable, "-c", PROBE], cwd=root, env=env,
                check=True, capture_output=True, text=True, timeout=30,
            )
            return json.loads(result.stdout)

    def test_adjacent_dotenv_loads_before_all_environment_configuration(self):
        result = self.probe(
            "MCP_PUBLIC=true\nMCP_TOKEN=test-file-token\nMCP_MIN_PUSH_SECONDS=19\n"
            "MCP_ALLOWED_HOSTS=epaper.example,192.0.2.10:8888\n"
            "MCP_ALLOWED_ORIGINS=https://epaper.example\n"
            "ESP32_IP=192.0.2.1\nSCENE_CONFIG=custom-scene-config.json\n"
        )
        self.assertTrue(result["public"])
        self.assertEqual(result["token"], "test-file-token")
        self.assertEqual(result["hosts"], ["epaper.example", "192.0.2.10:8888"])
        self.assertEqual(result["origins"], ["https://epaper.example"])
        self.assertEqual(result["min_push"], 19)
        self.assertEqual(result["device"], "192.0.2.1")
        self.assertEqual(result["config"], "custom-scene-config.json")

    def test_process_environment_wins_even_when_empty(self):
        result = self.probe(
            "MCP_PUBLIC=true\nMCP_TOKEN=test-file-token\nMCP_MIN_PUSH_SECONDS=19\n"
            "MCP_ALLOWED_HOSTS=epaper.example\nMCP_ALLOWED_ORIGINS=https://epaper.example\n",
            MCP_PUBLIC="false", MCP_TOKEN="", MCP_MIN_PUSH_SECONDS="23",
            MCP_ALLOWED_HOSTS="localhost:8888", MCP_ALLOWED_ORIGINS="",
        )
        self.assertFalse(result["public"])
        self.assertEqual(result["token"], "")
        self.assertEqual(result["hosts"], ["localhost:8888"])
        self.assertEqual(result["origins"], [])
        self.assertEqual(result["min_push"], 23)

    def test_missing_dotenv_preserves_secure_defaults_and_native_config_path(self):
        result = self.probe()
        self.assertFalse(result["public"])
        self.assertEqual(result["token"], "")
        self.assertEqual(result["min_push"], 10)
        self.assertNotIn("*", result["hosts"])
        self.assertNotIn("*", result["origins"])
        self.assertNotIn("epaper.example", result["hosts"])
        self.assertEqual(result["config"], str(SERVER / "scene_config.json"))

    def test_push_limit_cannot_be_configured_below_ten_seconds(self):
        result = self.probe(MCP_MIN_PUSH_SECONDS="0")
        self.assertEqual(result["min_push"], 10)


if __name__ == "__main__":
    unittest.main()
