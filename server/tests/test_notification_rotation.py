"""Notification lifecycle regressions with local state and isolated transports."""

import asyncio
import io
from datetime import datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import httpx

from PIL import Image, ImageChops, ImageDraw

from test_mcp_security import call_tool, client_for, initialize, load_app
from scenes import NotificationsScene, Scene


class Clock(datetime):
    value = datetime(2030, 1, 2, 12, 0)

    @classmethod
    def now(cls, tz=None):
        return cls.value


class NotificationFixture(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app()

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        for target, name, value in (
            (Scene, "data_dir", Path(self.directory.name)),
            (NotificationsScene, "_notifications", []),
            (NotificationsScene, "_next_id", 0),
        ):
            context = patch.object(target, name, value)
            context.start()
            self.addCleanup(context.stop)
        monotonic = patch("scene_manager.time", SimpleNamespace(monotonic=lambda: Clock.value.timestamp()))
        monotonic.start()
        self.addCleanup(monotonic.stop)
        for target in ("scenes.notifications.datetime", "scene_manager.datetime"):
            context = patch(target, Clock)
            context.start()
            self.addCleanup(context.stop)
        Clock.value = datetime(2030, 1, 2, 12, 0)
        self.scene = NotificationsScene()
        self.gen = self.app.generator

    def add(self, title="Notice", priority="normal", expires=None):
        return NotificationsScene.add_notification(title, "Body", priority, expires)

class NotificationTests(NotificationFixture):
    async def test_priority_then_newest_then_id_before_limit_keeps_history(self):
        self.add("Older urgent", "high")
        Clock.value += timedelta(seconds=1)
        self.add("Normal")
        self.add("Tied normal")
        Clock.value += timedelta(seconds=1)
        self.add("Newer normal")
        Clock.value += timedelta(seconds=1)
        self.add("Newest low", "low")
        read = self.add("Read", "high")
        NotificationsScene.mark_read(read["id"])
        self.add("Newest urgent", "high")
        self.scene.config.settings["max_notifications"] = 3
        data = await self.scene.fetch_data()
        self.assertEqual([n["id"] for n in data["notifications"]], [6, 0, 3])
        self.assertEqual(data["total_unread"], 6)
        self.scene.config.settings["max_notifications"] = 10
        data = await self.scene.fetch_data()
        self.assertEqual([n["id"] for n in data["notifications"]], [6, 0, 3, 2, 1, 4])
        self.assertEqual([n["id"] for n in NotificationsScene.get_notifications()], [0, 1, 2, 3, 4, 5, 6])
        NotificationsScene.load()
        self.assertEqual([n["id"] for n in NotificationsScene.get_notifications()], [0, 1, 2, 3, 4, 5, 6])
        NotificationsScene.clear_notifications()
        self.assertEqual(self.add()["id"], 7)

    async def test_only_high_preempts_and_only_when_enabled_in_order(self):
        with patch.object(self.app.SceneManager, "CONFIG_FILE", Path(self.directory.name) / "config.json"):
            manager = self.app.SceneManager(self.gen)
        manager.rotation_order = ["system", "notifications"]
        self.add()
        self.assertEqual(manager.get_current_scene().id, "system")
        self.add("Urgent", "high")
        self.assertEqual(manager.get_current_scene().id, "notifications")
        manager.scenes["notifications"].config.enabled = False
        self.assertEqual(manager.get_current_scene().id, "system")
        manager.scenes["notifications"].config.enabled = True
        manager.rotation_order = ["system"]
        self.assertEqual(manager.get_current_scene().id, "system")
        manager.rotation_order = []
        self.assertIsNone(manager.get_current_scene())

    async def test_expiry_boundary_and_cached_preview_mutations(self):
        first = self.add("First", expires=1)
        await self.scene.generate(self.gen)
        self.add("Second")
        await self.scene.render_cached(self.gen)
        self.assertEqual(self.scene._last_data["total_unread"], 2)
        NotificationsScene.mark_read(first["id"])
        await self.scene.render_cached(self.gen)
        self.assertEqual([n["title"] for n in self.scene._last_data["notifications"]], ["Second"])
        NotificationsScene.clear_notifications()
        self.add("Temporary", expires=1)
        await self.scene.render_cached(self.gen)
        Clock.value += timedelta(minutes=1)
        await self.scene.render_cached(self.gen)
        self.assertEqual(self.scene._last_data["notifications"], [])
        self.assertEqual(NotificationsScene.get_notifications(), [])
        self.add("Clear me")
        await self.scene.render_cached(self.gen)
        NotificationsScene.clear_notifications()
        await self.scene.render_cached(self.gen)
        self.assertEqual(self.scene._last_data["total_unread"], 0)

    async def test_render_complete_rows_pixel_bounds_time_and_overflow(self):
        self.add("Skubus ŽĄSŲ WWWWWWWWWWWWWWWWW", "high")
        for _ in range(2):
            Clock.value += timedelta(seconds=1)
            NotificationsScene.add_notification("Naujas Ąžuolas WWWWWWWWW", "Žinutė WWWWWWWWWWWWWWWWWWWWWWWWW")
        data = await self.scene.fetch_data()
        calls = []
        original = ImageDraw.ImageDraw.text

        def record(draw, xy, text, *args, **kwargs):
            box = draw.textbbox(xy, text, font=kwargs.get("font"))
            calls.append((text, box))
            return original(draw, xy, text, *args, **kwargs)

        with patch.object(ImageDraw.ImageDraw, "text", record):
            img = self.scene.render(data, self.gen)
        self.assertEqual(img.size, (250, 122))
        self.assertTrue(calls)
        for text, (left, top, right, bottom) in calls:
            with self.subTest(text=text):
                self.assertGreaterEqual(left, 0)
                self.assertGreaterEqual(top, 0)
                self.assertLessEqual(right, 250)
                self.assertLessEqual(bottom, 122)
        titles = [box for text, box in calls if text.startswith(("Skubus", "Naujas"))]
        times = [box for text, box in calls if text == "12:00"]
        self.assertGreaterEqual(len(titles), 1)
        self.assertEqual(len(titles), len(times))
        for title, time in zip(titles, times):
            self.assertLessEqual(title[2] + 4, time[0])
        self.assertLess(len(titles), 3)
        self.assertTrue(any(text == "+1 more" for text, _ in calls))
        self.assertTrue(next(text for text, _ in calls if text.startswith(("Skubus", "Naujas"))).startswith("Skubus"))
        raw = self.gen.to_raw_bytes(img)
        self.assertEqual(len(raw), 4000)
        self.assertIsNone(ImageChops.difference(self.gen.to_1bit(img), self.app.frame_to_image(raw)).getbbox())


class ObservedEvent(asyncio.Event):
    """Expose scheduler wait boundaries without sleeps or a real device."""
    def __init__(self):
        super().__init__()
        self.waits = asyncio.Queue()

    async def wait(self):
        if not self.is_set():
            self.waits.put_nowait(None)
        return await super().wait()


class DisplayFixture(NotificationFixture):
    async def asyncSetUp(self):
        config = patch.object(self.app.SceneManager, "CONFIG_FILE", Path(self.directory.name) / "config.json")
        config.start()
        self.addCleanup(config.stop)
        self.manager = self.app.SceneManager(self.gen)
        self.manager.rotation_enabled = False
        self.manager.rotation_order = ["notifications", "system"]
        self.scene = self.manager.scenes["notifications"]
        self.changed = ObservedEvent()
        self.manager._notification_changed = self.changed
        self.sent = []
        self.fail_send = False
        original = httpx.AsyncClient

        async def receive(request):
            self.assertEqual(str(request.url), "http://127.0.0.1/api/display/raw")
            self.assertEqual(request.method, "POST")
            self.assertEqual(len(request.content), 4000)
            self.sent.append(request.content)
            return httpx.Response(503 if self.fail_send else 200, json={"ok": not self.fail_send})

        def client(*args, **kwargs):
            kwargs.setdefault("transport", httpx.MockTransport(receive))
            kwargs["trust_env"] = False
            return original(*args, **kwargs)

        for context in (
            patch.object(self.app, "scene_manager", self.manager),
            patch.object(self.app, "send_lock", asyncio.Lock()),
            patch.object(self.app, "last_image", None),
            patch.object(self.app, "last_update", None),
            patch.object(self.app, "last_content", None),
            patch.object(self.app, "datetime", Clock),
            patch.object(self.app.httpx, "AsyncClient", client),
        ):
            context.start()
            self.addCleanup(context.stop)
        self.manager.set_send_callback(self.app.send_to_esp32)
        if hasattr(self.manager, "start"):
            self.manager.start()
            await self.settled()

    async def asyncTearDown(self):
        if hasattr(self.manager, "close"):
            await self.manager.close()
        else:
            self.manager.stop_rotation()

    async def settled(self):
        task = getattr(self.manager, "_notification_task", None)
        if task is not None and not task.done():
            while not self.changed.waits.empty():
                self.changed.waits.get_nowait()
            self.changed.set()
            await asyncio.wait_for(self.changed.waits.get(), 2)

    async def tick(self, seconds):
        Clock.value += timedelta(seconds=seconds)
        self.changed.set()
        await self.settled()

    async def show(self):
        await self.app.push_image(await self.scene.generate(self.gen), self.app.scene_content(self.scene))
        await self.settled()

class LifecycleTests(DisplayFixture):
    async def test_paused_expiry_replaces_once_without_foreground_get(self):
        self.add(expires=1)
        await self.show()
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.frame_to_image(self.app.last_image).convert("L").getextrema(), (255, 255))
        self.assertEqual(self.app.last_content["kind"], "blank")
        await self.tick(600)
        self.assertEqual(len(self.sent), 2)

    async def test_expiry_keeps_another_eligible_notification_then_empties(self):
        self.add("Urgent", "high", 1)
        self.add("Later", expires=2)
        await self.show()
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.scene._last_data["total_unread"], 1)
        self.assertEqual(self.app.last_content["scene_id"], "notifications")
        self.assertNotEqual(self.sent[0], self.sent[1])
        await self.tick(60)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.app.frame_to_image(self.app.last_image).convert("L").getextrema(), (255, 255))

    async def test_read_and_clear_coalesce_behind_minimum_refresh_interval(self):
        notice = self.add()
        await self.show()
        NotificationsScene.mark_read(notice["id"])
        await self.tick(0)
        self.assertEqual(len(self.sent), 1)
        await self.tick(9)
        self.assertEqual(len(self.sent), 1)
        await self.tick(1)
        self.assertEqual(len(self.sent), 2)
        self.add("Clear")
        await self.show()
        NotificationsScene.clear_notifications()
        await self.tick(10)
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_superseding_manual_frame_and_hold_are_not_cleaned_up(self):
        self.add(expires=1)
        await self.show()
        await self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "Manual"}, 10)
        await self.settled()
        held = self.manager.hold_until
        self.add("Urgent", "high")
        await self.tick(61)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_image, b"\x00" * 4000)
        self.assertEqual(self.manager.hold_until, held)

    async def test_manual_image_metadata_does_not_claim_notification_ownership(self):
        notice = self.add(expires=1)
        img = self.gen.create_blank(False)
        img.info["notification_ids"] = (notice["id"],)
        await self.app.push_image(img, {"kind": "image", "name": "Pinned"}, 10)
        await self.tick(60)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_content["name"], "Pinned")
        self.assertEqual(self.app.last_image, b"\x00" * 4000)
        self.assertEqual(self.manager.hold_until, datetime(2030, 1, 2, 12, 10))

    async def test_preview_and_off_rotation_add_never_deliver(self):
        self.add("Urgent", "high", 1)
        await self.scene.render_cached(self.gen)
        await self.tick(60)
        self.assertEqual(self.sent, [])

    async def test_failed_cleanup_keeps_last_sent_state_and_does_not_retry(self):
        self.add(expires=1)
        await self.show()
        before = (self.app.last_image, self.app.last_update, self.app.last_content)
        self.fail_send = True
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual((self.app.last_image, self.app.last_update, self.app.last_content), before)
        await self.tick(600)
        self.assertEqual(len(self.sent), 2)

    async def test_close_cancels_independent_cleanup(self):
        self.add(expires=1)
        await self.show()
        task = getattr(self.manager, "_notification_task", None)
        self.assertIsNotNone(task, "notification cleanup needs an independent lifecycle")
        await self.manager.close()
        self.assertTrue(task.done())
        self.assertNotIn(self.changed.set, NotificationsScene._listeners)
        self.add("Changed")
        await self.tick(60)
        self.assertEqual(len(self.sent), 1)

    async def test_hidden_notification_replacement_uses_local_empty_frame(self):
        self.add(expires=1)
        self.add("Still active")
        await self.show()
        self.manager.rotation_order = []
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.frame_to_image(self.app.last_image).convert("L").getextrema(), (255, 255))

    async def test_public_mutation_cannot_bypass_display_throttle(self):
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        async with client_for(module) as client:
            await initialize(client)
            shown = await call_tool(client, "notify", {"title": "Notice", "message": "Body", "show_now": True})
            self.assertFalse(shown["isError"])
            await self.settled()
            for _ in range(3):
                read = await call_tool(client, "mark_notification_read", {"notification_id": 0})
                self.assertFalse(read["isError"])
            await self.tick(0)
            self.assertEqual(len(self.sent), 1)
            denied = await call_tool(client, "show_message", {"title": "Again", "text": "Too soon"})
            self.assertTrue(denied["isError"])
            await self.tick(10)
            self.assertEqual(len(self.sent), 2)

    async def test_clock_jump_cannot_bypass_cleanup_minimum_refresh(self):
        self.add(expires=1)
        # Wall time can jump without any monotonic time elapsing.
        monotonic = Clock.value.timestamp()
        import scene_manager
        with patch.object(scene_manager, "time", SimpleNamespace(monotonic=lambda: monotonic), create=True):
            await self.show()
            Clock.value += timedelta(hours=1)
            await self.tick(0)
            self.assertEqual(len(self.sent), 1)
            monotonic += 10
            await self.tick(0)
            self.assertEqual(len(self.sent), 2)

    async def test_failed_mcp_attempt_defers_owned_notification_cleanup(self):
        self.add()
        await self.show()
        await self.tick(9)
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        self.fail_send = True
        async with client_for(module) as client:
            await initialize(client)
            failed = await call_tool(client, "show_message", {"title": "Failed", "text": "No delivery"})
            self.assertTrue(failed["isError"])
        NotificationsScene.mark_read(0)
        await self.tick(1)
        self.assertEqual(len(self.sent), 2)
        self.fail_send = False
        await self.tick(9)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_cleanup_cannot_be_followed_by_an_unthrottled_mcp_push(self):
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        with patch("mcp_server.time", SimpleNamespace(monotonic=lambda: Clock.value.timestamp())):
            async with client_for(module) as client:
                await initialize(client)
                shown = await call_tool(client, "notify", {"title": "Notice", "message": "Body", "show_now": True})
                self.assertFalse(shown["isError"])
                NotificationsScene.mark_read(0)
                await self.tick(10)
                self.assertEqual(len(self.sent), 2)
                denied = await call_tool(client, "show_message", {"title": "Too soon", "text": "After cleanup"})
                self.assertTrue(denied["isError"])
                self.assertEqual(len(self.sent), 2)
                await self.tick(10)
                allowed = await call_tool(client, "show_message", {"title": "Ready", "text": "Now"})
                self.assertFalse(allowed["isError"])
                self.assertEqual(len(self.sent), 3)

    async def test_notify_accepts_pending_rotation_countdown_without_sending(self):
        module = load_app(MCP_PUBLIC="true")
        module.scene_manager = self.manager
        self.manager.rotation_enabled = True
        async with client_for(module) as client:
            await initialize(client)
            added = await call_tool(client, "notify", {"title": "Notice", "message": "Body"})
            self.assertFalse(added["isError"])
        self.assertEqual(self.sent, [])

    async def test_rest_add_is_storage_only_until_explicit_show_now(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app.app), base_url="http://localhost:8000") as client:
            response = await client.post("/api/notifications", json={"title": "First", "message": "Body", "priority": "high"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["id"], 0)
            await self.tick(10)
            self.assertEqual(self.sent, [])
            response = await client.post("/api/notifications", json={"title": "Second", "message": "Body", "show_now": True})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(len(self.sent), 1)

    async def test_adding_high_while_paused_does_not_replace_valid_notification_frame(self):
        self.add()
        await self.show()
        before = self.app.last_image
        self.add("Urgent", "high")
        await self.tick(10)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_image, before)


class StepTimer(asyncio.Event):
    """Explicit timer completions; no wall-clock sleeps in ordering tests."""
    def __init__(self):
        super().__init__()
        self.waits = asyncio.Queue()
        self.pending = None

    async def wait(self):
        self.pending = asyncio.get_running_loop().create_future()
        self.waits.put_nowait(None)
        return await self.pending

    def set(self):
        super().set()
        if self.pending is not None and not self.pending.done():
            self.pending.set_result(True)

    def expire(self):
        self.pending.set_exception(asyncio.TimeoutError())


class QueuedLock(asyncio.Lock):
    def __init__(self):
        super().__init__()
        self.queued = asyncio.Queue()

    async def acquire(self):
        if self.locked():
            self.queued.put_nowait(None)
        return await super().acquire()


class RotationTests(DisplayFixture):
    async def start_rotation(self):
        self.manager.rotation_enabled = True
        self.manager.rotation_order = ["system"]
        self.timer = StepTimer()
        self.manager._timer_reset = self.timer
        self.manager.start_rotation()
        await asyncio.wait_for(self.timer.waits.get(), 2)

    async def test_queued_rotation_cannot_overwrite_successful_manual_send(self):
        lock = QueuedLock()
        self.app.send_lock = lock
        entered, release = asyncio.Event(), asyncio.Event()
        raw_transport = self.app.httpx.AsyncClient

        async def receive(request):
            self.sent.append(request.content)
            if len(self.sent) == 1:
                entered.set()
                await release.wait()
            return httpx.Response(200, json={"ok": True})

        def client(**kwargs):
            return raw_transport(transport=httpx.MockTransport(receive), **kwargs)

        with patch.object(self.app.httpx, "AsyncClient", client):
            manual = asyncio.create_task(self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "Manual"}, 10))
            await asyncio.wait_for(entered.wait(), 2)
            await self.start_rotation()
            self.timer.expire()
            await asyncio.wait_for(lock.queued.get(), 2)
            release.set()
            await asyncio.wait_for(manual, 2)
            await asyncio.wait_for(self.timer.waits.get(), 2)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_image, b"\x00" * 4000)
        self.assertEqual(self.app.last_content["name"], "Manual")
        self.assertEqual(self.app.last_update, Clock.value)
        self.assertIsNone(self.manager._last_update)

    async def test_manual_send_during_render_still_cancels_rotation(self):
        entered, release = asyncio.Event(), asyncio.Event()
        scene = self.manager.scenes["system"]
        original = scene.generate

        async def render(generator):
            entered.set()
            await release.wait()
            return await original(generator)

        with patch.object(scene, "generate", render):
            await self.start_rotation()
            self.timer.expire()
            await asyncio.wait_for(entered.wait(), 2)
            await self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "Manual"})
            release.set()
            await asyncio.wait_for(self.timer.waits.get(), 2)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_content["name"], "Manual")
        self.assertIsNone(self.manager._last_update)

    async def test_stop_invalidates_queued_ordinary_work_even_before_restart(self):
        self.manager.rotation_enabled = True
        lock = QueuedLock()
        self.app.send_lock = lock
        await lock.acquire()
        work = asyncio.create_task(self.manager._send_automatic(
            self.gen.create_blank(), {"kind": "scene", "name": "Old", "source": "rotation"}, self.manager._generation))
        await asyncio.wait_for(lock.queued.get(), 2)
        self.manager.stop_rotation()
        lock.release()
        await asyncio.wait_for(work, 2)
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.app.last_image)
        self.assertIsNone(self.manager._last_update)

    async def test_all_automatic_priorities_wait_behind_manual_hold(self):
        self.manager.rotation_enabled = True
        await self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "Pinned"}, 10)
        for priority in ("low", "normal", "high"):
            self.add(priority, priority)
            img = await self.scene.generate(self.gen)
            await self.manager._send_automatic(img, {"kind": "scene", "name": "Notifications"}, self.manager._generation)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.manager.hold_until, Clock.value + timedelta(minutes=10))
        self.manager.release_hold()
        await self.manager._send_automatic(await self.scene.generate(self.gen), {"kind": "scene", "name": "Notifications"}, self.manager._generation)
        self.assertEqual(len(self.sent), 2)

    async def test_queued_cleanup_does_not_replace_a_new_manual_owner(self):
        self.add(expires=1)
        await self.show()
        lock = QueuedLock()
        self.app.send_lock = lock
        await lock.acquire()
        # Queue an explicit manual send first, then let expiry prepare old work.
        manual = asyncio.create_task(self.app.push_image(self.gen.create_blank(False), {"kind": "image", "name": "Pinned"}, 10))
        await asyncio.wait_for(lock.queued.get(), 2)
        Clock.value += timedelta(minutes=1)
        self.changed.set()
        await asyncio.wait_for(lock.queued.get(), 2)
        lock.release()
        await asyncio.wait_for(manual, 2)
        await self.settled()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["name"], "Pinned")
        self.assertIsNone(self.manager._last_update)

    async def test_queued_cleanup_rechecks_notification_read_state(self):
        self.add(expires=1)
        remaining = self.add("Remaining", expires=2)
        await self.show()
        lock = QueuedLock()
        self.app.send_lock = lock
        await lock.acquire()
        Clock.value += timedelta(minutes=1)
        self.changed.set()
        await asyncio.wait_for(lock.queued.get(), 2)
        NotificationsScene.mark_read(remaining["id"])
        lock.release()
        await self.settled()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")
        self.assertEqual(self.app.frame_to_image(self.app.last_image).convert("L").getextrema(), (255, 255))

    async def test_queued_cleanup_rechecks_expiry_boundary(self):
        self.add(expires=1)
        self.add("Remaining", expires=2)
        await self.show()
        lock = QueuedLock()
        self.app.send_lock = lock
        await lock.acquire()
        Clock.value += timedelta(minutes=1)
        self.changed.set()
        await asyncio.wait_for(lock.queued.get(), 2)
        Clock.value += timedelta(minutes=1)
        lock.release()
        await self.settled()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_automatically_sent_notification_is_cleaned_after_stop(self):
        self.add("Urgent", "high", 1)
        await self.start_rotation()
        self.manager.rotation_order = ["system", "notifications"]
        self.timer.expire()
        await asyncio.wait_for(self.timer.waits.get(), 2)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.app.last_content["source"], "rotation")
        self.manager.rotation_enabled = False
        self.manager.stop_rotation()
        await self.tick(60)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_rotation_config_changes_invalidate_queued_scene(self):
        self.manager.rotation_enabled = True
        for change in ("order", "enabled"):
            self.manager.rotation_order = ["system"]
            self.manager.scenes["system"].config.enabled = True
            lock = QueuedLock()
            self.app.send_lock = lock
            await lock.acquire()
            work = asyncio.create_task(self.manager._send_automatic(
                self.gen.create_blank(), {"kind": "scene", "scene_id": "system", "source": "rotation"}, self.manager._generation))
            await asyncio.wait_for(lock.queued.get(), 2)
            if change == "order":
                self.manager.update_rotation_order([])
            else:
                self.manager.update_scene_config("system", {"enabled": False})
            lock.release()
            await asyncio.wait_for(work, 2)
            self.assertEqual(len(self.sent), 0, change)

    async def test_queued_cleanup_rechecks_enabled_rotation_subset(self):
        self.add(expires=1)
        self.add("Remaining", expires=2)
        await self.show()
        lock = QueuedLock()
        self.app.send_lock = lock
        await lock.acquire()
        Clock.value += timedelta(minutes=1)
        self.changed.set()
        await asyncio.wait_for(lock.queued.get(), 2)
        self.manager.update_rotation_order([])
        lock.release()
        await self.settled()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.app.last_content["kind"], "blank")

    async def test_saved_rotation_subset_and_empty_order_survive_reload(self):
        config = Path(self.directory.name) / "config.json"
        with patch.object(self.app.SceneManager, "CONFIG_FILE", config):
            for order in (["system"], []):
                manager = self.app.SceneManager(self.gen)
                manager.update_rotation_order(order)
                reloaded = self.app.SceneManager(self.gen)
                self.assertEqual(reloaded.rotation_order, order)
                self.assertEqual(reloaded.get_enabled_scenes(), order)
            config.write_text(json.dumps({"rotation_enabled": False}))
            reloaded = self.app.SceneManager(self.gen)
            self.assertEqual(reloaded.rotation_order, list(reloaded.scenes))

    async def test_no_enabled_scenes_does_not_send_or_crash_rotation(self):
        await self.start_rotation()
        self.manager.rotation_order = []
        self.timer.expire()
        await asyncio.wait_for(self.timer.waits.get(), 2)
        self.assertEqual(self.sent, [])
        self.assertIsNone(self.manager.get_current_scene())


class LoopbackFrameTests(NotificationFixture):
    async def test_real_http_frame_send_and_png_round_trip(self):
        received = asyncio.get_running_loop().create_future()
        finished = asyncio.Event()

        async def receive(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                lines = headers.decode("ascii").split("\r\n")
                self.assertEqual(lines[0], "POST /api/display/raw HTTP/1.1")
                fields = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
                self.assertEqual(fields["Content-Type"], "application/octet-stream")
                frame = await reader.readexactly(int(fields["Content-Length"]))
                received.set_result(frame)
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{"ok":true}')
                await writer.drain()
            except Exception as error:
                if not received.done():
                    received.set_exception(error)
            finally:
                writer.close()
                await writer.wait_closed()
                finished.set()

        server = await asyncio.start_server(receive, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        with patch.object(self.app.SceneManager, "CONFIG_FILE", Path(self.directory.name) / "config.json"):
            manager = self.app.SceneManager(self.gen)
        img = self.gen.create_blank()
        ImageDraw.Draw(img).rectangle((0, 0, 20, 20), fill=0)
        try:
            with patch.object(self.app, "scene_manager", manager), patch.object(self.app, "device_config", self.app.DeviceConfig(ip="127.0.0.1", port=port)), patch.object(self.app, "send_lock", asyncio.Lock()):
                async with asyncio.timeout(5):
                    result = await self.app.push_image(img, {"kind": "image", "name": "Loopback", "source": "api"})
                    frame = await received
                    await finished.wait()
                self.assertEqual(result, {"ok": True})
                self.assertEqual(len(frame), 4000)
                decoded = self.app.frame_to_image(frame).convert("L")
                self.assertEqual(decoded.size, (250, 122))
                self.assertEqual(decoded.getpixel((0, 0)), 0)
                self.assertEqual(decoded.getpixel((249, 121)), 255)
                self.assertEqual(decoded.histogram()[0], 21 * 21)
                response = await self.app.api_last_image()
                preview = Image.open(io.BytesIO(response.body)).convert("L")
                self.assertEqual(preview.size, (500, 244))
                self.assertEqual(preview.getpixel((0, 0)), 0)
                self.assertEqual(preview.getpixel((499, 243)), 255)
                self.assertEqual(self.app.last_image, frame)
        finally:
            server.close()
            await server.wait_closed()
            await manager.close()


if __name__ == "__main__":
    unittest.main()
