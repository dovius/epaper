"""Loopback-only smoke: real uvicorn, app lifecycle and MCP SDK client."""

import asyncio
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import httpx
from mcp import Client
import uvicorn

from test_mcp_security import load_app

SERVER = Path(__file__).resolve().parents[1]


class NativeHttpSmokeTests(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_streamable_http_and_lan_dashboard(self):
        module = load_app(MCP_PUBLIC="true")
        with tempfile.TemporaryDirectory(prefix=".smoke-", dir=SERVER / "tests") as directory:
            config = Path(directory) / "scene_config.json"
            config.write_text(json.dumps({"rotation_enabled": False, "scenes": {}}))
            with patch.object(module.SceneManager, "CONFIG_FILE", config), socket.socket() as sock:
                # The real lifespan runs, but neither rotation nor a paid schedule is enabled.
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                server = uvicorn.Server(uvicorn.Config(module.app, log_level="error", lifespan="on"))
                serving = asyncio.create_task(server.serve(sockets=[sock]))
                try:
                    async with asyncio.timeout(10):
                        while not server.started:
                            if serving.done():
                                await serving
                                self.fail("uvicorn exited before startup")
                            await asyncio.sleep(0.01)
                    base = f"http://127.0.0.1:{port}"
                    async with httpx.AsyncClient(base_url=base, trust_env=False) as http:
                        response = await http.get("/")
                        self.assertEqual(response.status_code, 200)
                        self.assertIn("text/html", response.headers["content-type"])
                        response = await http.get("/api/device/config")
                        self.assertEqual(response.status_code, 200)
                        response = await http.get("/api/scenes", headers={"Cf-Ray": "smoke"})
                        self.assertEqual(response.status_code, 404)
                    with patch.dict("os.environ", {"NO_PROXY": "127.0.0.1,localhost"}):
                        # Legacy is the initialize/session Streamable HTTP flow;
                        # auto additionally exercises the SDK's current negotiation.
                        for mode in ("legacy", "auto"):
                            async with Client(f"{base}/mcp/", mode=mode, read_timeout_seconds=5) as client:
                                tools = await client.list_tools()
                                self.assertIn("show_message", {tool.name for tool in tools.tools})
                                preview = await client.call_tool("preview_layout", {
                                    "blocks": [{"type": "text", "text": "Local MCP smoke"}],
                                })
                                self.assertFalse(preview.is_error)
                                self.assertEqual(preview.content[0].type, "image")
                                digest = await client.call_tool("refresh_digest", {})
                                self.assertTrue(digest.is_error)
                                content = digest.content[0]
                                assert content.type == "text"
                                self.assertIn("MCP_PUBLIC", content.text)
                finally:
                    server.should_exit = True
                    await asyncio.wait_for(serving, timeout=10)


if __name__ == "__main__":
    unittest.main()
