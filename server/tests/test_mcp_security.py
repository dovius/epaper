"""MCP HTTP security regressions; no ESP32, paid API or remote host is used.

Run from the repository root:
    PYTHONPATH=server .venv/bin/python -m unittest discover -s server/tests -v
"""

import asyncio
import importlib.util
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

SERVER = Path(__file__).resolve().parents[1]
ACCEPT = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "security-test", "version": "1.0"},
    },
}


def load_app(**settings) -> Any:
    """Load the real mount/config afresh, ignoring any developer's local .env."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("MCP_")}
    env.update(settings)
    spec = importlib.util.spec_from_file_location("epaper_test_app", SERVER / "app.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, env, clear=True), patch("dotenv.load_dotenv"):
        spec.loader.exec_module(module)
    return module


def rpc_body(response):
    """The production transport returns a finite SSE response to an RPC POST."""
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    return json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))


async def initialize(client, headers=None):
    response = await client.post("/mcp/", json=INITIALIZE, headers=headers)
    response.raise_for_status()
    result = rpc_body(response)["result"]
    client.headers.update({
        "Mcp-Session-Id": response.headers["mcp-session-id"],
        "Mcp-Protocol-Version": result["protocolVersion"],
    })
    response = await client.post("/mcp/", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    response.raise_for_status()


async def call_tool(client, name, arguments=None, request_id=2):
    response = await client.post("/mcp/", json={
        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    response.raise_for_status()
    return rpc_body(response)["result"]


@asynccontextmanager
async def client_for(module):
    # Start only MCP's real lifecycle; never start rotation or the digest scheduler.
    async with module.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=module.app),
            base_url="http://localhost:8000", headers=ACCEPT,
        ) as client:
            yield client


class AuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfigured_endpoint_retains_503(self):
        async with client_for(load_app()) as client:
            response = await client.post("/mcp/", json=INITIALIZE)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "MCP is disabled: set MCP_TOKEN"})

    async def test_token_required_and_correct_token_initializes(self):
        async with client_for(load_app(MCP_TOKEN="test-only-token")) as client:
            for authorization in (None, "Bearer wrong", "Basic test-only-token"):
                with self.subTest(authorization=authorization):
                    headers = {} if authorization is None else {"Authorization": authorization}
                    response = await client.post("/mcp/", json=INITIALIZE, headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json(), {"error": "Missing or wrong bearer token"})
            response = await client.post(
                "/mcp/", json=INITIALIZE, headers={"Authorization": "Bearer test-only-token"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(rpc_body(response)["result"]["serverInfo"]["name"], "epaper")

    async def test_public_requires_explicit_true(self):
        for value in ("false", "", "0", "1", "yes", "tru"):
            with self.subTest(value=value):
                async with client_for(load_app(MCP_PUBLIC=value)) as client:
                    response = await client.post("/mcp/", json=INITIALIZE)
                self.assertEqual(response.status_code, 503)

    async def test_public_initializes_without_authorization_or_origin(self):
        for token in ("", "test-only-token"):
            async with client_for(load_app(MCP_PUBLIC="true", MCP_TOKEN=token)) as client:
                response = await client.post("/mcp/", json=INITIALIZE)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(rpc_body(response)["result"]["serverInfo"]["name"], "epaper")


class TransportSecurityTests(unittest.IsolatedAsyncioTestCase):
    def configured_app(self, **settings):
        return load_app(
            MCP_PUBLIC="true",
            MCP_ALLOWED_HOSTS=(
                " epaper.example,epaper.example:443,192.0.2.10:8888,"
                "localhost,localhost:*,127.0.0.1:*,[::1]:*,epaper-server:*, "
            ),
            MCP_ALLOWED_ORIGINS=(
                " https://epaper.example,http://192.0.2.10:8888,"
                "http://localhost:8000,http://epaper-server:8000, "
            ),
            **settings,
        )

    async def test_configured_hosts_and_origins_initialize(self):
        cases = (
            ("epaper.example", "https://epaper.example"),
            ("epaper.example:443", None),
            ("192.0.2.10:8888", "http://192.0.2.10:8888"),
            ("localhost", None),
            ("localhost:8000", "http://localhost:8000"),
            ("127.0.0.1:18888", None),
            ("[::1]:18888", None),
            ("epaper-server:8000", "http://epaper-server:8000"),
        )
        async with client_for(self.configured_app()) as client:
            for host, origin in cases:
                with self.subTest(host=host, origin=origin):
                    headers = {"Host": host}
                    if origin is not None:
                        headers["Origin"] = origin
                    response = await client.post("/mcp/", json=INITIALIZE, headers=headers)
                    self.assertEqual(response.status_code, 200)

    async def test_malicious_host_rejected(self):
        async with client_for(self.configured_app()) as client:
            for host in ("evil.example", "epaper.example.evil.example", "192.0.2.11:8888"):
                with self.subTest(host=host):
                    response = await client.post("/mcp/", json=INITIALIZE, headers={"Host": host})
                    self.assertEqual(response.status_code, 421)

    async def test_malicious_origin_rejected(self):
        async with client_for(self.configured_app()) as client:
            for origin in (
                "https://evil.example", "null", "https://epaper.example.evil.example",
                "http://epaper.example", "https://epaper.example:443@evil.example",
                "http://localhost:8000@evil.example",
            ):
                with self.subTest(origin=origin):
                    response = await client.post(
                        "/mcp/", json=INITIALIZE,
                        headers={"Host": "epaper.example", "Origin": origin},
                    )
                    self.assertEqual(response.status_code, 403)

    async def test_empty_or_duplicate_origin_is_rejected(self):
        async with client_for(self.configured_app()) as client:
            for headers in (
                [("Origin", "")],
                [("Origin", "http://localhost:8000"), ("Origin", "https://evil.example")],
            ):
                with self.subTest(headers=headers):
                    response = await client.post("/mcp/", json=INITIALIZE, headers=headers)
                    self.assertEqual(response.status_code, 403)

    async def test_token_mode_also_checks_host_and_origin(self):
        async with client_for(load_app(MCP_TOKEN="test-only-token")) as client:
            for header, value, status in (
                ("Host", "evil.example", 421), ("Origin", "https://evil.example", 403),
            ):
                response = await client.post(
                    "/mcp/", json=INITIALIZE,
                    headers={"Authorization": "Bearer test-only-token", header: value},
                )
                self.assertEqual(response.status_code, status)

    async def test_existing_session_checks_get_post_delete_headers(self):
        async with client_for(self.configured_app()) as client:
            await initialize(client)
            for method in ("GET", "POST", "DELETE"):
                for header, value, status in (
                    ("Host", "evil.example", 421), ("Origin", "https://evil.example", 403),
                ):
                    with self.subTest(method=method, header=header):
                        response = await client.request(
                            method, "/mcp/", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                            headers={header: value},
                        )
                        self.assertEqual(response.status_code, status)

    async def test_empty_allowlists_fail_closed(self):
        async with client_for(load_app(MCP_PUBLIC="true", MCP_ALLOWED_HOSTS=" , ")) as client:
            response = await client.post("/mcp/", json=INITIALIZE)
            self.assertEqual(response.status_code, 421)
        async with client_for(load_app(MCP_PUBLIC="true", MCP_ALLOWED_ORIGINS=" , ")) as client:
            response = await client.post("/mcp/", json=INITIALIZE, headers={"Origin": "http://localhost:8000"})
            self.assertEqual(response.status_code, 403)
            response = await client.post("/mcp/", json=INITIALIZE)
            self.assertEqual(response.status_code, 200)

    async def test_public_tunnel_blocks_non_mcp_but_lan_health_stays_accessible(self):
        async with client_for(self.configured_app()) as client:
            for cf_header in ("Cf-Ray", "Cf-Connecting-IP"):
                for path in ("/", "/api/device/config", "/api/scenes", "/docs", "/openapi.json", "/mcpish", "/mcp-other"):
                    with self.subTest(cf_header=cf_header, path=path):
                        response = await client.get(path, headers={cf_header: "test"})
                        self.assertEqual(response.status_code, 404)
                        self.assertEqual(response.json(), {"detail": "Not Found"})
                response = await client.post("/mcp/", json=INITIALIZE, headers={cf_header: "test"})
                self.assertEqual(response.status_code, 200)
            response = await client.get("/api/device/config")
            self.assertEqual(response.status_code, 200)
            response = await client.get("/mcp", headers={"Cf-Ray": "test"}, follow_redirects=False)
            self.assertEqual(response.status_code, 307)
            self.assertTrue(response.headers["location"].endswith("/mcp/"))


class ToolPolicyTests(unittest.IsolatedAsyncioTestCase):
    def digest_app(self, **settings):
        module = load_app(**settings)
        scene = SimpleNamespace(
            name="AI Digest",
            not_ready=Mock(return_value=None),
            run=AsyncMock(return_value={
                "model": "test-model", "usage": {"web_searches": 0, "input_tokens": 0, "output_tokens": 0},
            }),
            generate=AsyncMock(return_value=module.generator.create_blank()),
        )
        module.scene_manager = SimpleNamespace(scenes={"digest": scene}, update_scene_config=Mock())
        return module, scene

    async def test_public_cannot_enable_paid_digest_schedule(self):
        module, scene = self.digest_app(MCP_PUBLIC="true")
        async with client_for(module) as client:
            await initialize(client)
            result = await call_tool(client, "set_scene_enabled", {"scene_id": "digest", "enabled": True})
        self.assertTrue(result["isError"])
        self.assertIn("MCP_PUBLIC", result["content"][0]["text"])
        module.scene_manager.update_scene_config.assert_not_called()
        scene.run.assert_not_awaited()

    async def test_public_rejects_paid_digest_even_with_valid_token(self):
        module, scene = self.digest_app(MCP_PUBLIC="true", MCP_TOKEN="test-only-token")
        async with client_for(module) as client:
            client.headers["Authorization"] = "Bearer test-only-token"
            await initialize(client)
            for show_now in (False, True):
                result = await call_tool(client, "refresh_digest", {"show_now": show_now})
                self.assertTrue(result["isError"])
                self.assertIn("MCP_PUBLIC", result["content"][0]["text"])
        scene.not_ready.assert_not_called()
        scene.run.assert_not_awaited()
        scene.generate.assert_not_awaited()

    async def test_public_still_toggles_ordinary_scenes_and_can_disable_digest(self):
        module, _ = self.digest_app(MCP_PUBLIC="true")
        module.scene_manager.scenes["weather"] = SimpleNamespace(name="Weather")
        async with client_for(module) as client:
            await initialize(client)
            for scene_id, enabled in (("weather", True), ("weather", False), ("digest", False)):
                result = await call_tool(client, "set_scene_enabled", {"scene_id": scene_id, "enabled": enabled})
                self.assertFalse(result["isError"])
                module.scene_manager.update_scene_config.assert_called_with(scene_id, {"enabled": enabled, "in_rotation": enabled})

    async def test_token_mode_keeps_digest_available(self):
        module, scene = self.digest_app(MCP_TOKEN="test-only-token")
        async with client_for(module) as client:
            client.headers["Authorization"] = "Bearer test-only-token"
            await initialize(client)
            result = await call_tool(client, "refresh_digest")
        self.assertFalse(result["isError"])
        scene.run.assert_awaited_once()

    async def test_public_keeps_display_tools_and_ten_second_push_limit(self):
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = SimpleNamespace(rotation_enabled=False, hold=Mock())
        module.send_to_esp32 = AsyncMock(return_value={"ok": True})
        async with client_for(module) as client:
            await initialize(client)
            response = await client.post("/mcp/", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            tools = {tool["name"] for tool in rpc_body(response)["result"]["tools"]}
            self.assertEqual(tools, {
                "get_status", "get_display_image", "list_scenes", "preview_scene",
                "list_notifications", "show_scene", "show_message", "preview_layout",
                "show_layout", "show_image", "notify", "mark_notification_read",
                "clear_notifications", "control_rotation", "set_agent_scene",
                "clear_agent_scene", "refresh_digest", "set_scene_enabled",
            })
            with patch("mcp_server.time", SimpleNamespace(monotonic=lambda: 100)):
                result = await call_tool(client, "show_message", {"title": "Test", "text": "Hello"})
            self.assertFalse(result["isError"])
            self.assertEqual(result["content"][0]["type"], "image")
            with patch("mcp_server.time", SimpleNamespace(monotonic=lambda: 109)):
                result = await call_tool(client, "show_message", {"title": "Again", "text": "Too soon"})
            self.assertTrue(result["isError"])
            self.assertIn("Try again in 1 s", result["content"][0]["text"])
            module.send_to_esp32.assert_awaited_once()
            self.assertEqual(len(module.send_to_esp32.call_args.args[0]), 4000)
            with patch("mcp_server.time", SimpleNamespace(monotonic=lambda: 110)):
                result = await call_tool(client, "show_message", {"title": "Ready", "text": "Now allowed"})
            self.assertFalse(result["isError"])
            self.assertEqual(module.send_to_esp32.await_count, 2)

    async def test_concurrent_public_pushes_cannot_bypass_limit(self):
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = SimpleNamespace(rotation_enabled=False, hold=Mock())
        rendered_twice = asyncio.Event()
        original_render = module.generator.render_message
        renders = 0

        def render(*args):
            nonlocal renders
            renders += 1
            if renders == 2:
                rendered_twice.set()
            return original_render(*args)

        async def send(*args):
            await rendered_twice.wait()
            await asyncio.sleep(0)
            return {"ok": True}

        module.generator.render_message = render
        module.send_to_esp32 = AsyncMock(side_effect=send)
        async with client_for(module) as client:
            await initialize(client)
            results = await asyncio.wait_for(asyncio.gather(
                call_tool(client, "show_message", {"title": "First", "text": "One"}, request_id=2),
                call_tool(client, "show_message", {"title": "Second", "text": "Two"}, request_id=3),
            ), timeout=5)
        self.assertEqual(sorted(result["isError"] for result in results), [False, True])
        module.send_to_esp32.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
