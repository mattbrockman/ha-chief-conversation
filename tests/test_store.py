import asyncio
import importlib.util
import os
import unittest

_P = os.path.join(os.path.dirname(__file__), "..", "custom_components",
                  "chief_conversation", "store.py")
_spec = importlib.util.spec_from_file_location("chief_store", _P)
store = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(store)


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


class StoreTests(unittest.IsolatedAsyncioTestCase):
    def test_no_homeassistant_import(self):
        with open(_P) as f:
            src = f.read()
        self.assertNotIn("import homeassistant", src)
        self.assertNotIn("from homeassistant", src)

    async def test_next_returns_oldest_then_none(self):
        s = store.RequestStore()
        a = s.submit("one", "d", "u", "c", "en")
        s.submit("two")
        self.assertEqual((await s.next(0))["id"], a["id"])
        self.assertEqual((await s.next(0))["text"], "two")
        self.assertIsNone(await s.next(0.05))

    async def test_unclaimed_timeout_is_not_late(self):
        # review 1 MAJOR-3: never promise Telegram when the Mini never took it
        s = store.RequestStore()
        r = s.submit("hi")
        self.assertIsNone(await s.wait_reply(r["id"], 0.02))
        self.assertFalse(s.is_late(r["id"]))
        self.assertIsNone(await s.next(0))
        r2 = s.submit("two")
        await s.next(0)
        self.assertIsNone(await s.wait_reply(r2["id"], 0.02))
        self.assertTrue(s.is_late(r2["id"]))

    async def test_next_waits_for_submit(self):
        s = store.RequestStore()
        task = asyncio.ensure_future(s.next(5))
        await asyncio.sleep(0.01)
        s.submit("hi")
        self.assertEqual((await task)["text"], "hi")

    async def test_deliver_and_wait_reply(self):
        s = store.RequestStore()
        r = s.submit("q")
        task = asyncio.ensure_future(s.wait_reply(r["id"], 5))
        await asyncio.sleep(0.01)
        self.assertTrue(s.deliver(r["id"], "ans"))
        self.assertEqual(await task, "ans")
        self.assertFalse(s.deliver(r["id"], "again"))
        self.assertFalse(s.deliver("nope", "x"))

    async def test_late_reply_hook(self):
        got = []
        s = store.RequestStore(on_late_reply=lambda req, t: got.append((req["id"], t)))
        r = s.submit("q", device_id="dev")
        await s.next(0)  # the Mini takes it
        self.assertIsNone(await s.wait_reply(r["id"], 0.01))
        self.assertTrue(s.deliver(r["id"], "later"))
        self.assertEqual(got, [(r["id"], "later")])
        self.assertFalse(s.deliver(r["id"], "twice"))

    async def test_on_time_reply_skips_late_hook(self):
        got = []
        s = store.RequestStore(on_late_reply=lambda req, t: got.append(t))
        r = s.submit("q")
        task = asyncio.ensure_future(s.wait_reply(r["id"], 5))
        await asyncio.sleep(0.01)
        s.deliver(r["id"], "ok")
        self.assertEqual(await task, "ok")
        self.assertEqual(got, [])

    async def test_reply_truncated(self):
        got = []
        s = store.RequestStore(on_late_reply=lambda req, t: got.append(t))
        r = s.submit("q")
        await s.next(0)
        await s.wait_reply(r["id"], 0.01)
        s.deliver(r["id"], "x" * 5000)
        self.assertEqual(len(got[0]), 3500)

    async def test_expiry(self):
        c = Clock()
        s = store.RequestStore(clock=c)
        a = s.submit("a")
        b = s.submit("b")
        await s.next(0)  # claims a
        c.t = 121
        self.assertEqual(s.pending(), 1)  # b unclaimed and dropped
        self.assertFalse(s.deliver(b["id"], "x"))
        c.t = 901
        self.assertFalse(s.deliver(a["id"], "x"))
        self.assertEqual(s.pending(), 0)

    async def test_caps(self):
        s = store.RequestStore()
        with self.assertRaises(store.StoreError):
            s.submit("x" * 4001)
        with self.assertRaises(store.StoreError):
            s.submit("  ")
        s.submit("é" * 2000)  # exactly 4000 bytes
        with self.assertRaises(store.StoreError):
            s.submit("é" * 2001)
        for _ in range(19):
            s.submit("q")
        with self.assertRaises(store.StoreError):
            s.submit("one too many")

    async def test_wait_capped(self):
        s = store.RequestStore()
        seen = []
        orig = asyncio.wait_for

        async def spy(aw, timeout):
            seen.append(timeout)
            return await orig(aw, 0.01)
        asyncio.wait_for = spy
        try:
            await s.next(999)
        finally:
            asyncio.wait_for = orig
        self.assertEqual(seen, [30])


if __name__ == "__main__":
    unittest.main()


class MoreTests(unittest.IsolatedAsyncioTestCase):
    """0.2.0: a first line ("On it") is spoken now; the final answer is announced later."""

    async def test_first_line_spoken_then_final_announced(self):
        said = []
        s = store.RequestStore(on_late_reply=lambda req, text: said.append((req["id"], text)))
        r = s.submit("message the buyers")
        await s.next(0)
        waiting = asyncio.ensure_future(s.wait_reply(r["id"], 5))
        await asyncio.sleep(0)
        self.assertTrue(s.deliver(r["id"], "On it, messaging both now.", more=True))
        self.assertEqual(await waiting, "On it, messaging both now.")
        self.assertTrue(s.is_late(r["id"]))
        self.assertTrue(s.deliver(r["id"], "Sent to both."))
        self.assertEqual(said, [(r["id"], "Sent to both.")])
        self.assertFalse(s.deliver(r["id"], "again"))

    async def test_first_line_after_assist_gave_up_is_dropped(self):
        said = []
        s = store.RequestStore(on_late_reply=lambda req, text: said.append(text))
        r = s.submit("slow")
        await s.next(0)
        self.assertIsNone(await s.wait_reply(r["id"], 0.01))
        self.assertTrue(s.deliver(r["id"], "On it.", more=True))
        self.assertEqual(said, [])
        self.assertTrue(s.deliver(r["id"], "Done."))
        self.assertEqual(said, ["Done."])

    async def test_second_first_line_is_dropped(self):
        said = []
        s = store.RequestStore(on_late_reply=lambda req, text: said.append(text))
        r = s.submit("x")
        await s.next(0)
        waiting = asyncio.ensure_future(s.wait_reply(r["id"], 5))
        await asyncio.sleep(0)
        s.deliver(r["id"], "On it.", more=True)
        self.assertEqual(await waiting, "On it.")
        self.assertTrue(s.deliver(r["id"], "Still going.", more=True))
        self.assertEqual(said, [])

    async def test_plain_reply_unchanged(self):
        s = store.RequestStore()
        r = s.submit("quick")
        await s.next(0)
        waiting = asyncio.ensure_future(s.wait_reply(r["id"], 5))
        await asyncio.sleep(0)
        self.assertTrue(s.deliver(r["id"], "Sunny."))
        self.assertEqual(await waiting, "Sunny.")
        self.assertFalse(s.is_late(r["id"]))

    def test_no_telegram_promise(self):
        with open(os.path.join(os.path.dirname(_P), "const.py")) as f:
            src = f.read()
        self.assertNotIn("Telegram", src)
        self.assertIn("QUICK_WAIT_S = 30", src)
