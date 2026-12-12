"""Hold, countdown, membership and display-target regressions."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from test_mcp_security import call_tool, client_for, initialize, load_app
from test_notification_rotation import Clock, DisplayFixture, QueuedLock, StepTimer
from scenes import NotificationsScene


class HoldTests(DisplayFixture):
    async def pin_notification(self):
        notice = self.add("Pinned", "high", 1)
        await self.app.push_image(await self.scene.generate(self.gen), self.app.scene_content(self.scene), 10)
        await self.settled()
        return notice

    async def release_and_wait(self):
        while not self.changed.waits.empty():
            self.changed.waits.get_nowait()
        self.manager.release_hold()
        # Observe the real release wakeup, without setting the event in the test.
        await asyncio.wait_for(self.changed.waits.get(), 2)

    async def test_pinned_notification_expiry_waits_until_hold_ends(self):
        await self.pin_notification()
        before = self.app.last_image
        await self.tick(60)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_image, before)
        self.assertEqual(self.manager.hold_until, datetime(2030, 1, 2, 12, 10))
        await self.tick(540)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)

    async def test_read_pinned_notification_waits_and_release_reselects(self):
        notice = await self.pin_notification()
        NotificationsScene.mark_read(notice["id"])
        await self.tick(10)
        self.assertEqual(len(self.sent), 1)
        newest = self.add("Waiting urgent", "high")
        await self.settled()
        self.assertEqual(len(self.sent), 1)
        await self.release_and_wait()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual([n["id"] for n in self.scene._last_data["notifications"]], [newest["id"]])

    async def test_clear_pinned_notification_waits_for_explicit_release(self):
        await self.pin_notification()
        NotificationsScene.clear_notifications()
        await self.tick(10)
        self.assertEqual(len(self.sent), 1)
        await self.release_and_wait()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_stale_timeout_cannot_clear_a_newer_manual_hold(self):
        import scene_manager
        timer = StepTimer()
        self.manager._timer_reset = timer
        self.manager.rotation_order = ["system"]
        self.manager.rotation_enabled = True
        original_wait = asyncio.wait_for
        boundary = SimpleNamespace(**vars(asyncio))
        inserted = False

        async def wait(awaitable, timeout):
            nonlocal inserted
            is_countdown = getattr(awaitable, "cr_code", None) is StepTimer.wait.__code__
            try:
                return await original_wait(awaitable, timeout)
            except asyncio.TimeoutError:
                if is_countdown and not inserted:
                    inserted = True
                    # The countdown has timed out, but its caller has not resumed.
                    await self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "New pin"}, 10)
                raise

        boundary.wait_for = wait
        with patch.object(scene_manager, "asyncio", boundary):
            self.manager.start_rotation()
            await original_wait(timer.waits.get(), 2)
            Clock.value += timedelta(seconds=60)
            timer.expire()
            await original_wait(timer.waits.get(), 2)
            self.assertTrue(inserted)
            self.assertEqual(self.manager.hold_until, datetime(2030, 1, 2, 12, 11))
            self.assertEqual(self.manager._next_rotation, datetime(2030, 1, 2, 12, 11))
            self.assertEqual(len(self.sent), 1)
            # A real natural hold deadline still permits the next rotation.
            Clock.value += timedelta(minutes=10)
            timer.expire()
            await original_wait(timer.waits.get(), 2)
            self.assertIsNone(self.manager.hold_until)
            self.assertEqual(len(self.sent), 2)
            self.assertEqual(self.app.last_content["source"], "rotation")


class MembershipTests(DisplayFixture):
    async def test_explicit_rest_membership_and_reorder_preserve_subset(self):
        self.manager.rotation_order = ["system"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app.app), base_url="http://localhost:8000") as client:
            response = await client.patch("/api/scenes/agent", json={"enabled": True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.manager.rotation_order, ["system"])
            response = await client.patch("/api/scenes/agent", json={"in_rotation": True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.manager.rotation_order, ["system", "agent"])
            self.assertEqual(self.manager.get_enabled_scenes(), ["system", "agent"])
            response = await client.put("/api/rotation/order", json=["agent", "system"])
            self.assertEqual(response.status_code, 200)
            reloaded = self.app.SceneManager(self.gen)
            self.assertEqual(reloaded.rotation_order, ["agent", "system"])
            self.assertNotIn("notifications", reloaded.rotation_order)
            response = await client.patch("/api/scenes/agent", json={"in_rotation": False})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.manager.rotation_order, ["system"])
            self.assertTrue(self.manager.scenes["agent"].config.enabled)
        self.assertEqual(self.sent, [])

    async def test_mcp_membership_action_is_explicit_and_paid_digest_stays_denied(self):
        self.manager.rotation_order = ["system"]
        self.add("Excluded urgent", "high")
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        async with client_for(module) as client:
            await initialize(client)
            result = await call_tool(client, "set_scene_enabled", {"scene_id": "agent", "enabled": True})
            self.assertFalse(result["isError"])
            self.assertEqual(self.manager.rotation_order, ["system", "agent"])
            self.assertTrue(self.manager.scenes["agent"].config.enabled)
            result = await call_tool(client, "set_scene_enabled", {"scene_id": "digest", "enabled": True})
            self.assertTrue(result["isError"])
            self.assertFalse(self.manager.scenes["digest"].config.enabled)
            self.assertEqual(self.manager.rotation_order, ["system", "agent"])
            listed = await call_tool(client, "list_scenes")
            self.assertFalse(listed["isError"])
            rows = {row["id"]: row for row in listed["structuredContent"]["result"]}
            self.assertTrue(rows["notifications"]["enabled"])
            self.assertFalse(rows["notifications"]["in_rotation"])
            result = await call_tool(client, "set_scene_enabled", {"scene_id": "agent", "enabled": False})
            self.assertFalse(result["isError"])
            self.assertEqual(self.manager.rotation_order, ["system"])
        self.assertEqual(self.manager.get_current_scene().id, "system")
        self.assertEqual(self.sent, [])

    async def test_agent_board_warns_when_enabled_but_excluded(self):
        self.manager.rotation_order = ["system"]
        self.manager.scenes["agent"].config.enabled = True
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        async with client_for(module) as client:
            await initialize(client)
            result = await call_tool(client, "set_agent_scene", {"title": "Board", "blocks": [{"type": "text", "text": "Waiting"}]})
            self.assertFalse(result["isError"])
            text = " ".join(item.get("text", "") for item in result["content"])
            self.assertIn("Warning:", text)
            self.assertIn("rotation", text)
        self.assertEqual(self.manager.rotation_order, ["system"])
        self.assertEqual(self.sent, [])


class TargetTests(DisplayFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.a = self.app.DeviceConfig(ip="127.0.0.1", port=8001)
        self.b = self.app.DeviceConfig(ip="127.0.0.2", port=8002)
        self.destinations = []
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.block_first = False
        self.app.send_lock = QueuedLock()
        original = self.app.httpx.AsyncClient

        async def receive(request):
            self.assertIn(str(request.url), ("http://127.0.0.1:8001/api/display/raw", "http://127.0.0.2:8002/api/display/raw"))
            self.assertEqual(len(request.content), 4000)
            self.destinations.append(str(request.url))
            self.sent.append(request.content)
            if self.block_first and len(self.destinations) == 1:
                self.entered.set()
                await self.release.wait()
            return httpx.Response(200, json={"ok": True})

        def client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(receive)
            return original(*args, **kwargs)

        for context in (
            patch.object(self.app, "device_config", self.a),
            patch.object(self.app, "last_refresh_ms", None),
            patch.object(self.app.httpx, "AsyncClient", client),
        ):
            context.start()
            self.addCleanup(context.stop)

    async def test_real_target_change_retires_evidence_pin_and_expiry_owner(self):
        self.add("Pinned", "high", 1)
        await self.app.push_image(await self.scene.generate(self.gen), self.app.scene_content(self.scene), 10)
        await self.settled()
        response = await self.app.api_device_config(self.b)
        self.assertEqual(response["config"], {"ip": "127.0.0.2", "port": 8002})
        self.assertTrue(self.app.last_image is None, "old frame must not be attributed to the new device")
        self.assertIsNone(self.app.last_content)
        self.assertIsNone(self.app.last_update)
        self.assertIsNone(self.app.last_refresh_ms)
        self.assertIsNone(self.manager.hold_until)
        self.assertIsNone(self.manager.get_status()["last_update"])
        await self.tick(600)
        self.assertEqual(len(self.destinations), 1)
        await self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "New target"})
        self.assertEqual(self.destinations[-1], "http://127.0.0.2:8002/api/display/raw")
        self.assertEqual(self.app.last_content["name"], "New target")

    async def test_unchanged_target_keeps_valid_frame_hold_and_cleanup(self):
        self.add(expires=1)
        await self.app.push_image(await self.scene.generate(self.gen), self.app.scene_content(self.scene), 10)
        await self.settled()
        before = (self.app.last_image, self.app.last_update, self.app.last_content, self.manager.hold_until)
        await self.app.api_device_config(self.a.model_copy())
        self.assertEqual((self.app.last_image, self.app.last_update, self.app.last_content, self.manager.hold_until), before)
        await self.tick(60)
        self.assertEqual(len(self.destinations), 1)
        self.manager.release_hold()
        await self.settled()
        self.assertEqual(len(self.destinations), 2)
        self.assertTrue(all(url == "http://127.0.0.1:8001/api/display/raw" for url in self.destinations))

    async def test_target_change_serializes_with_transfer_and_rejects_old_queued_manual_send(self):
        self.block_first = True
        first = asyncio.create_task(self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "First"}, 10))
        await asyncio.wait_for(self.entered.wait(), 2)
        change = asyncio.create_task(self.app.api_device_config(self.b))
        stale = None
        try:
            checkpoint = asyncio.get_running_loop().create_future()
            asyncio.get_running_loop().call_soon(checkpoint.set_result, None)
            await checkpoint
            self.assertFalse(change.done(), "target mutation must wait for the in-flight transport")
            await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
            self.assertEqual(self.app.device_config, self.a)
            stale = asyncio.create_task(self.app.push_image(self.gen.create_blank(), {"kind": "image", "name": "Stale"}))
            await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        finally:
            self.release.set()
            await asyncio.gather(first, change)
        self.assertIsNotNone(stale)
        with self.assertRaisesRegex(RuntimeError, "target changed"):
            await stale
        self.assertIsNone(self.app.last_image)
        self.assertEqual(self.destinations, ["http://127.0.0.1:8001/api/display/raw"])
        await self.app.push_image(self.gen.create_blank(), {"kind": "image", "name": "Explicit new send"})
        self.assertEqual(self.destinations[-1], "http://127.0.0.2:8002/api/display/raw")

    async def test_round_trip_target_change_still_retires_queued_manual_frame(self):
        await self.app.send_lock.acquire()
        away = asyncio.create_task(self.app.api_device_config(self.b))
        await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        back = asyncio.create_task(self.app.api_device_config(self.a))
        await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        stale = asyncio.create_task(self.app.push_image(self.gen.create_blank(), {"kind": "image", "name": "Old request"}))
        await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        self.app.send_lock.release()
        await asyncio.gather(away, back)
        with self.assertRaisesRegex(RuntimeError, "target changed"):
            await stale
        self.assertEqual(self.app.device_config, self.a)
        self.assertEqual(self.destinations, [])
        self.assertIsNone(self.app.last_image)

    async def test_target_change_retires_queued_expiry_before_delivery(self):
        self.add(expires=1)
        await self.show()
        await self.app.send_lock.acquire()
        change = asyncio.create_task(self.app.api_device_config(self.b))
        await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        Clock.value += timedelta(minutes=1)
        self.changed.set()
        await asyncio.wait_for(self.app.send_lock.queued.get(), 2)
        self.app.send_lock.release()
        await asyncio.wait_for(change, 2)
        await self.settled()
        self.assertEqual(self.destinations, ["http://127.0.0.1:8001/api/display/raw"])
        self.assertIsNone(self.app.last_image)
        self.assertIsNone(self.manager._last_update)


if __name__ == "__main__":
    unittest.main()
