"""Config-only Compose checks; never starts/builds containers or reads .env.

From a clean server source copy with Docker Compose already installed:
    PYTHONPATH=. python -B tests/check_compose.py -v
Core unittest discovery does not require Docker.
"""

import json
import os
from pathlib import Path
import subprocess
import unittest

from test_mcp_security import ACCEPT, INITIALIZE, client_for, load_app, rpc_body

SERVER = Path(__file__).resolve().parents[1]
HOSTS = "epaper.example,192.0.2.10:8000"
ORIGINS = "https://epaper.example,http://192.0.2.10:8000"


def render(*, host_mode=False, **settings):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "LANG": "C.UTF-8", "ESP32_IP": "127.0.0.1"}
    env.update(settings)
    command = ["docker", "compose", "--env-file", "/dev/null", "-p", "epaper-check", "--profile", "tunnel", "-f", str(SERVER / "docker-compose.yml")]
    if host_mode:
        command += ["-f", str(SERVER / "docker-compose.host.yml")]
    command += ["config", "--format", "json"]
    result = subprocess.run(command, cwd=SERVER, env=env, check=True, capture_output=True, text=True, timeout=30)
    return json.loads(result.stdout)


class ComposeChecks(unittest.IsolatedAsyncioTestCase):
    def test_secure_defaults_and_shared_service_network(self):
        config = render(UNRELATED_SECRET="test-only-not-forwarded")
        server, tunnel = (config["services"][name] for name in ("epaper-server", "cloudflared"))
        env = server["environment"]
        self.assertEqual(env.get("MCP_PUBLIC"), "false")
        self.assertEqual(env["MCP_TOKEN"], "")
        self.assertIn("localhost", env.get("MCP_ALLOWED_HOSTS", "").split(","))
        self.assertIn("http://localhost:8000", env.get("MCP_ALLOWED_ORIGINS", "").split(","))
        self.assertNotIn("UNRELATED_SECRET", env)

    def test_services_share_project_service_network(self):
        services = render()["services"]
        for service in (services["epaper-server"], services["cloudflared"]):
            self.assertNotIn("network_mode", service)
            self.assertEqual(set(service.get("networks", [])), {"default"})

    def test_explicit_host_override_has_no_published_ports(self):
        services = render(host_mode=True)["services"]
        for service in (services["epaper-server"], services["cloudflared"]):
            self.assertEqual(service["network_mode"], "host")
            self.assertFalse(service.get("ports"))
            self.assertFalse(service.get("networks"))

    async def test_forwarded_allowlists_authenticate_allowed_host_only(self):
        config = render(MCP_ALLOWED_HOSTS=HOSTS, MCP_ALLOWED_ORIGINS=ORIGINS, MCP_TOKEN="test-config-token", MCP_PUBLIC="false")
        env = config["services"]["epaper-server"]["environment"]
        self.assertEqual(env.get("MCP_ALLOWED_HOSTS"), HOSTS)
        self.assertEqual(env.get("MCP_ALLOWED_ORIGINS"), ORIGINS)
        module = load_app(**{key: value for key, value in env.items() if key.startswith("MCP_")})
        async with client_for(module) as client:
            allowed = {"Authorization": "Bearer test-config-token", "Host": "epaper.example", "Origin": "https://epaper.example"}
            response = await client.post("/mcp/", json=INITIALIZE, headers=allowed)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(rpc_body(response)["result"]["serverInfo"]["name"], "epaper")
            response = await client.post("/mcp/", json=INITIALIZE, headers={**allowed, "Host": "unlisted.example"})
            self.assertEqual(response.status_code, 421)
            response = await client.post("/mcp/", json=INITIALIZE, headers={**allowed, "Origin": "https://unlisted.example"})
            self.assertEqual(response.status_code, 403)
            response = await client.post("/mcp/", json=INITIALIZE, headers={"Host": "epaper.example", **ACCEPT})
            self.assertEqual(response.status_code, 401)

    async def test_explicit_empty_allowlists_still_deny(self):
        config = render(MCP_ALLOWED_HOSTS="", MCP_ALLOWED_ORIGINS="", MCP_TOKEN="test-config-token")
        env = config["services"]["epaper-server"]["environment"]
        self.assertEqual(env.get("MCP_ALLOWED_HOSTS"), "")
        self.assertEqual(env.get("MCP_ALLOWED_ORIGINS"), "")
        module = load_app(**{key: value for key, value in env.items() if key.startswith("MCP_")})
        async with client_for(module) as client:
            response = await client.post("/mcp/", json=INITIALIZE, headers={"Authorization": "Bearer test-config-token"})
            self.assertEqual(response.status_code, 421)
        public_env = render(MCP_PUBLIC="true")["services"]["epaper-server"]["environment"]
        self.assertEqual(public_env["MCP_PUBLIC"], "true")
        self.assertEqual(public_env["MCP_TOKEN"], "")


if __name__ == "__main__":
    unittest.main()
