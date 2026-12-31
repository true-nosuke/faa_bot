import json
import os
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs import ai_reply as ar
from cogs.ai_reply import AIReply
from cogs import affinity as affinity_module
from cogs.affinity import Affinity
from cogs.relay_bridge import (AFFINITY_AUTO_MAX_AMOUNT, APPROVAL_ADMIN_ID,
                               OpsError, RelayBridge, RevealStore,
                               RelayQueue, RelayService,
                               approval_decision_content,
                               approval_decision_payload,
                               approval_disabled_view, approval_result_content,
                               dm_attachment_payload, key_matches,
                               kyote_attachment_payload,
                               kyote_create_content, kyote_create_payload,
                               kyote_image_attachment_payload,
                               kyote_decision_content, kyote_decision_payload,
                               parse_affinity_adjust_payload,
                               parse_approval_button_custom_id,
                               parse_kyote_button_custom_id,
                               parse_reveal_button_custom_id,
                               parse_shiritori_correct_payload)


def make_item(event_id="100", **overrides):
    item = {
        "event_id": event_id,
        "guild_id": "1",
        "channel_id": "5",
        "author_id": "7",
        "author": "質問者",
        "content": "天気は？",
        "created_at": "2026-11-30T23:00:00+09:00",
        "context": [],
    }
    item.update(overrides)
    return item


class KeyMatchesTests(unittest.TestCase):
    def test_correct_key(self):
        self.assertTrue(key_matches("secret", "secret"))

    def test_wrong_key(self):
        self.assertFalse(key_matches("wrong", "secret"))

    def test_missing_key(self):
        self.assertFalse(key_matches(None, "secret"))
        self.assertFalse(key_matches("", "secret"))
        self.assertFalse(key_matches("secret", ""))
        self.assertFalse(key_matches("secret", None))


class RelayQueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "relay_queue.json"
        self.queue = RelayQueue(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    async def test_enqueue_dedupes_by_event_id(self):
        self.assertTrue(await self.queue.enqueue(make_item()))
        self.assertFalse(await self.queue.enqueue(make_item()))
        self.assertTrue(self.queue.has_pending())

    async def test_claim_moves_to_processing_oldest_first(self):
        await self.queue.enqueue(make_item("1"))
        await self.queue.enqueue(make_item("2"))
        await self.queue.enqueue(make_item("3"))
        claimed = await self.queue.claim(2)
        self.assertEqual([item["event_id"] for item in claimed], ["1", "2"])
        self.assertTrue(all(item["state"] == "processing" for item in claimed))
        self.assertTrue(self.queue.has_pending())   # 3 がまだ pending
        rest = await self.queue.claim(10)
        self.assertEqual([item["event_id"] for item in rest], ["3"])
        self.assertFalse(self.queue.has_pending())

    async def test_claim_limit_is_capped(self):
        for i in range(12):
            await self.queue.enqueue(make_item(str(i)))
        claimed = await self.queue.claim(100)
        self.assertEqual(len(claimed), 10)

    async def test_expired_lease_returns_to_pending(self):
        await self.queue.enqueue(make_item())
        await self.queue.claim(1)
        self.queue._items["100"]["claimed_at"] = time.time() - 10000
        claimed = await self.queue.claim(1)
        self.assertEqual([item["event_id"] for item in claimed], ["100"])

    async def test_complete_only_from_processing(self):
        await self.queue.enqueue(make_item())
        self.assertIsNone(await self.queue.complete("100", "555"))
        await self.queue.claim(1)
        done = await self.queue.complete("100", "555")
        self.assertEqual(done["state"], "done")
        self.assertEqual(done["result_message_id"], "555")
        self.assertIsNone(await self.queue.complete("100", "556"))

    async def test_silent_marks_done_with_flag(self):
        await self.queue.enqueue(make_item())
        await self.queue.claim(1)
        done = await self.queue.silent("100")
        self.assertEqual(done["state"], "done")
        self.assertTrue(done["silent"])

    async def test_release_returns_to_pending(self):
        await self.queue.enqueue(make_item())
        await self.queue.claim(1)
        released = await self.queue.release("100")
        self.assertEqual(released["state"], "pending")
        claimed = await self.queue.claim(1)
        self.assertEqual([item["event_id"] for item in claimed], ["100"])

    async def test_close_for_fallback(self):
        await self.queue.enqueue(make_item("1"))
        await self.queue.enqueue(make_item("2"))
        await self.queue.claim(1)   # 1 は processing、2 は pending
        self.assertEqual((await self.queue.close("1", "fallback_done"))["state"],
                         "fallback_done")
        self.assertEqual((await self.queue.close("2", "fallback_done"))["state"],
                         "fallback_done")
        self.assertIsNone(await self.queue.close("1", "fallback_done"))

    async def test_persistence_across_instances(self):
        await self.queue.enqueue(make_item())
        reopened = RelayQueue(self.path)
        self.assertTrue(reopened.has_pending())
        claimed = await reopened.claim(1)
        self.assertEqual(claimed[0]["content"], "天気は？")


class RelayServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.queue = RelayQueue(Path(self.tmp.name) / "relay_queue.json")
        self.posted = []

        async def poster(item, text, reaction):
            self.posted.append((item, text, reaction))
            return "555"

        self.service = RelayService(self.queue, poster)

    def tearDown(self):
        self.tmp.cleanup()

    async def enqueue_and_claim(self):
        await self.queue.enqueue(make_item())
        items = await self.service.fetch_queue(10)
        self.assertEqual(len(items), 1)
        return items[0]

    async def test_flag(self):
        self.assertEqual(await self.service.flag(), {"pending": False})
        await self.queue.enqueue(make_item())
        self.assertEqual(await self.service.flag(), {"pending": True})

    async def test_fetch_queue_returns_public_fields_only(self):
        item = await self.enqueue_and_claim()
        self.assertEqual(item["event_id"], "100")
        self.assertEqual(item["content"], "天気は？")
        self.assertEqual(item["kind"], "mention")
        self.assertEqual(item["payload"], {})
        self.assertNotIn("enqueued_at", item)
        self.assertNotIn("state", item)

    async def test_fetch_queue_returns_kyote_payload(self):
        payload = kyote_create_payload(
            scenario="化石を落とす話", section="第3問", difficulty="難",
            image=True, daily_pool=True, guild_id=1, channel_id=5,
            author_id=7, author="質問者", created_at="2026-12-05T10:00:00+09:00")
        await self.queue.enqueue(make_item(
            "200", kind="kyote_create", payload=payload,
            content=kyote_create_content(payload)))
        items = await self.service.fetch_queue(10)
        self.assertEqual(items[0]["kind"], "kyote_create")
        self.assertEqual(items[0]["payload"]["scenario"], "化石を落とす話")
        self.assertTrue(items[0]["content"].startswith("[[KYOTE_CREATE]] "))

    def test_kyote_attachment_payload(self):
        payload = kyote_attachment_payload(
            1, filename="bgm.mp3", url="https://example.invalid/bgm.mp3",
            size=123, content_type="audio/mpeg")
        self.assertEqual(payload["index"], 1)
        self.assertEqual(payload["filename"], "bgm.mp3")
        with self.assertRaises(ValueError):
            kyote_attachment_payload(
                1, filename="note.txt", url="https://example.invalid/note.txt",
                size=123, content_type="text/plain")
        with self.assertRaises(ValueError):
            kyote_attachment_payload(
                1, filename="big.mp3", url="https://example.invalid/big.mp3",
                size=9 * 1024 * 1024, content_type="audio/mpeg")

    def test_kyote_image_attachment_payload(self):
        payload = kyote_image_attachment_payload(
            filename="figure.png", url="https://example.invalid/figure.png",
            size=123, content_type="image/png")
        self.assertEqual(payload["filename"], "figure.png")
        with self.assertRaises(ValueError):
            kyote_image_attachment_payload(
                filename="note.txt", url="https://example.invalid/note.txt",
                size=123, content_type="text/plain")
        with self.assertRaises(ValueError):
            kyote_image_attachment_payload(
                filename="big.jpg", url="https://example.invalid/big.jpg",
                size=9 * 1024 * 1024, content_type="image/jpeg")

    def test_kyote_payload_image_attachment(self):
        image_attachment = kyote_image_attachment_payload(
            filename="figure.webp", url="https://example.invalid/figure.webp",
            size=123, content_type="image/webp")
        payload = kyote_create_payload(
            scenario="テスト", section=None, difficulty=None,
            image=False, daily_pool=True, guild_id=None, channel_id=5,
            author_id=7, author="質問者", created_at="2026-12-09T14:00:00+09:00",
            image_attachment=image_attachment)
        # 画像を添付したら図を使う問題として扱う
        self.assertTrue(payload["image"])
        self.assertEqual(payload["image_attachment"], image_attachment)
        payload = kyote_create_payload(
            scenario="テスト", section=None, difficulty=None,
            image=False, daily_pool=True, guild_id=None, channel_id=5,
            author_id=7, author="質問者", created_at="2026-12-09T14:00:00+09:00")
        self.assertFalse(payload["image"])
        self.assertNotIn("image_attachment", payload)

    def test_kyote_payload_defaults(self):
        payload = kyote_create_payload(
            scenario="  テスト  ", section=None, difficulty=None,
            image=False, daily_pool=True, guild_id=None, channel_id=5,
            author_id=7, author="質問者", created_at="2026-12-05T10:00:00+09:00")
        self.assertEqual(payload["scenario"], "テスト")
        self.assertEqual(payload["section"], "auto")
        self.assertEqual(payload["difficulty"], "標準")
        self.assertEqual(payload["guild_id"], "")
        self.assertNotIn("wpm", payload)

    def test_kyote_payload_wpm(self):
        payload = kyote_create_payload(
            scenario="テスト", section=None, difficulty=None,
            image=False, daily_pool=True, guild_id=None, channel_id=5,
            author_id=7, author="質問者", created_at="2026-12-08T15:00:00+09:00",
            wpm=180)
        self.assertEqual(payload["wpm"], 180)
        for bad in (79, 301, "180", 180.5, True):
            with self.assertRaises(ValueError):
                kyote_create_payload(
                    scenario="テスト", section=None, difficulty=None,
                    image=False, daily_pool=True, guild_id=None, channel_id=5,
                    author_id=7, author="質問者",
                    created_at="2026-12-08T15:00:00+09:00", wpm=bad)

    def test_kyote_payload_eiken_format(self):
        base = dict(scenario="テスト", section=None, difficulty=None,
                    image=False, daily_pool=True, guild_id=None, channel_id=5,
                    author_id=7, author="質問者",
                    created_at="2026-12-18T10:00:00+09:00")
        # 未指定は共通テスト形式で、part は入らない
        payload = kyote_create_payload(**base)
        self.assertEqual(payload["format"], "kyote")
        self.assertNotIn("part", payload)
        # 英検2級は第1部・第2部、準1級はPart 1〜3
        for fmt, part in (("eiken2", "1"), ("eiken2", "2"),
                          ("eiken_pre1", "1"), ("eiken_pre1", "2"),
                          ("eiken_pre1", "3")):
            payload = kyote_create_payload(**base, format=fmt, part=part)
            self.assertEqual(payload["format"], fmt)
            self.assertEqual(payload["part"], part)
        # part 未指定の英検形式も受け付ける（生成側で選ぶ）
        payload = kyote_create_payload(**base, format="eiken2")
        self.assertNotIn("part", payload)
        for kwargs in ({"format": "eiken2", "part": "3"},
                       {"format": "kyote", "part": "1"},
                       {"part": "1"},
                       {"format": "eiken1"}):
            with self.assertRaises(ValueError):
                kyote_create_payload(**base, **kwargs)

    async def test_reply_posts_and_completes(self):
        await self.enqueue_and_claim()
        status, payload = await self.service.reply("100", "晴れです", "🔍")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True, "message_id": "555"})
        self.assertEqual(self.posted[0][1], "晴れです")
        self.assertEqual(self.posted[0][2], "🔍")
        self.assertEqual((await self.queue.get("100"))["state"], "done")

    async def test_reply_unknown_event(self):
        status, _ = await self.service.reply("999", "回答")
        self.assertEqual(status, 404)

    async def test_reply_requires_processing(self):
        await self.queue.enqueue(make_item())   # claim していない
        status, payload = await self.service.reply("100", "回答")
        self.assertEqual(status, 409)
        self.assertEqual(payload["state"], "pending")
        self.assertEqual(self.posted, [])

    async def test_reply_rejects_empty_text(self):
        await self.enqueue_and_claim()
        status, _ = await self.service.reply("100", "  ")
        self.assertEqual(status, 400)

    async def test_reply_poster_failure_keeps_processing(self):
        async def failing_poster(item, text, reaction):
            raise RuntimeError("投稿失敗")

        self.service.poster = failing_poster
        await self.enqueue_and_claim()
        status, _ = await self.service.reply("100", "回答")
        self.assertEqual(status, 502)
        self.assertEqual((await self.queue.get("100"))["state"], "processing")

    async def test_result_saves_without_posting(self):
        await self.enqueue_and_claim()
        judged = {"verdict": "ok", "subject": "数学",
                  "meaning": "数の計算や図形を扱う学問"}
        status, payload = await self.service.result("100", judged)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True})
        # Discordへの投稿は発生しない
        self.assertEqual(self.posted, [])
        item = await self.queue.get("100")
        self.assertEqual(item["state"], "done")
        self.assertEqual(item["result"], judged)
        self.assertNotIn("result_message_id", item)

    async def test_result_accepts_string(self):
        await self.enqueue_and_claim()
        status, _ = await self.service.result("100", '{"verdict": "ng"}')
        self.assertEqual(status, 200)
        self.assertEqual((await self.queue.get("100"))["result"],
                         '{"verdict": "ng"}')
        self.assertEqual(self.posted, [])

    async def test_result_unknown_event(self):
        status, _ = await self.service.result("999", {"verdict": "ok"})
        self.assertEqual(status, 404)

    async def test_result_requires_processing(self):
        await self.queue.enqueue(make_item())   # claim していない
        status, payload = await self.service.result("100", {"verdict": "ok"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["state"], "pending")
        # 既に done の項目も拒否される
        await self.service.fetch_queue(10)
        await self.service.silent("100")
        status, payload = await self.service.result("100", {"verdict": "ok"})
        self.assertEqual(status, 409)
        self.assertEqual(payload["state"], "done")

    async def test_result_rejects_empty_and_oversized(self):
        await self.enqueue_and_claim()
        for bad in (None, "", {}, [], 123):
            status, _ = await self.service.result("100", bad)
            self.assertEqual(status, 400, bad)
        status, _ = await self.service.result(
            "100", {"meaning": "あ" * 5000})
        self.assertEqual(status, 400)
        # 拒否されても processing のまま（後から正しい結果を送れる）
        self.assertEqual((await self.queue.get("100"))["state"], "processing")

    async def test_silent_and_release(self):
        await self.enqueue_and_claim()
        status, _ = await self.service.silent("100")
        self.assertEqual(status, 200)
        status, _ = await self.service.silent("100")
        self.assertEqual(status, 409)   # 既に done
        status, _ = await self.service.silent("999")
        self.assertEqual(status, 404)

        await self.queue.enqueue(make_item("200"))
        await self.service.fetch_queue(10)
        status, _ = await self.service.release("200")
        self.assertEqual(status, 200)
        self.assertEqual((await self.queue.get("200"))["state"], "pending")


def make_message(content, msg_id=10):
    return SimpleNamespace(
        id=msg_id,
        guild=SimpleNamespace(id=1),
        content=content,
        attachments=[],
        mentions=[SimpleNamespace(id=999, display_name="Pちゃん")],
        mention_everyone=False,
        reference=None,
        author=SimpleNamespace(id=1, bot=False, display_name="質問者"),
        channel=SimpleNamespace(id=5),
        add_reaction=AsyncMock(),
    )


def make_relay(enabled=True):
    return SimpleNamespace(
        enabled=enabled,
        enqueue_mention=AsyncMock(return_value=True),
        mark_fallback_done=AsyncMock(),
    )


def make_cog(relay):
    cog = AIReply.__new__(AIReply)
    cog.bot = SimpleNamespace(
        user=SimpleNamespace(id=999),
        get_cog=lambda name: relay if name == "RelayBridge" else None)
    cog._respond = AsyncMock()
    cog.scheduled = []
    cog._schedule_fallback = lambda message, question: cog.scheduled.append((message, question))
    return cog


class RelayServiceOpsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.queue = RelayQueue(Path(self.tmp.name) / "relay_queue.json")
        self.service = RelayService(self.queue, AsyncMock(return_value="555"))
        self.executed_with = []

        async def executor(item, operations):
            self.executed_with.append((item, operations))
            return 2, []

        self.executor = executor

    def tearDown(self):
        self.tmp.cleanup()

    async def claim(self):
        await self.queue.enqueue(make_item())
        await self.service.fetch_queue(10)

    async def test_ops_executes_and_closes_item(self):
        await self.claim()
        status, payload = await self.service.ops(
            "100", [{"name": "task_my", "args": {}}], self.executor)
        self.assertEqual(status, 200)
        self.assertEqual(payload["executed"], 2)
        self.assertEqual(payload["rejected"], [])
        item = await self.queue.get("100")
        self.assertEqual(item["state"], "done")

    async def test_ops_unknown_event(self):
        status, _ = await self.service.ops(
            "999", [{"name": "task_my", "args": {}}], self.executor)
        self.assertEqual(status, 404)

    async def test_ops_requires_processing(self):
        await self.queue.enqueue(make_item())   # pending のまま
        status, _ = await self.service.ops(
            "100", [{"name": "task_my", "args": {}}], self.executor)
        self.assertEqual(status, 409)

    async def test_ops_rejects_empty_and_too_many(self):
        await self.claim()
        status, _ = await self.service.ops("100", [], self.executor)
        self.assertEqual(status, 400)
        status, _ = await self.service.ops(
            "100", [{"name": "task_my", "args": {}}] * 7, self.executor)
        self.assertEqual(status, 400)

    async def test_ops_no_valid_operations_keeps_processing(self):
        await self.claim()

        async def none_executor(item, operations):
            return 0, ["bogus"]

        status, payload = await self.service.ops(
            "100", [{"name": "bogus", "args": {}}], none_executor)
        self.assertEqual(status, 400)
        self.assertEqual(payload["rejected"], ["bogus"])
        item = await self.queue.get("100")
        self.assertEqual(item["state"], "processing")

    async def test_ops_executor_ops_error(self):
        await self.claim()

        async def failing(item, operations):
            raise OpsError(503, {"error": "chat operations are unavailable"})

        status, payload = await self.service.ops(
            "100", [{"name": "task_my", "args": {}}], failing)
        self.assertEqual(status, 503)
        self.assertEqual(payload["error"], "chat operations are unavailable")

    async def test_ops_executor_unexpected_error(self):
        await self.claim()

        async def broken(item, operations):
            raise RuntimeError("boom")

        status, _ = await self.service.ops(
            "100", [{"name": "task_my", "args": {}}], broken)
        self.assertEqual(status, 502)


class RelayRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_normal_mention_is_enqueued_and_fallback_scheduled(self):
        relay = make_relay(enabled=True)
        cog = make_cog(relay)
        message = make_message("<@999> 天気は？")
        await cog.on_message(message)
        relay.enqueue_mention.assert_awaited_once_with(message, "天気は？")
        self.assertEqual(cog.scheduled, [(message, "天気は？")])
        cog._respond.assert_not_awaited()

    async def test_disabled_relay_is_not_enqueued(self):
        relay = make_relay(enabled=False)
        cog = make_cog(relay)
        message = make_message("<@999> 天気は？")
        await cog.on_message(message)
        relay.enqueue_mention.assert_not_awaited()
        self.assertEqual(cog.scheduled, [(message, "天気は？")])

    async def test_urgent_mention_is_never_enqueued(self):
        relay = make_relay(enabled=True)
        cog = make_cog(relay)
        await cog.on_message(make_message("<@999> すぐに返答して、天気は？"))
        relay.enqueue_mention.assert_not_awaited()
        cog._respond.assert_awaited_once()


class RelayFallbackTests(unittest.IsolatedAsyncioTestCase):
    def make_cog(self, relay, answered_sequence):
        cog = AIReply.__new__(AIReply)
        cog.bot = SimpleNamespace(
            user=SimpleNamespace(id=999),
            get_cog=lambda name: relay if name == "RelayBridge" else None)
        cog._respond = AsyncMock()
        cog._answered_by_bot = AsyncMock(side_effect=answered_sequence)
        return cog

    async def test_groq_fallback_closes_queue_item(self):
        relay = make_relay()
        cog = self.make_cog(relay, [False, True])
        message = make_message("<@999> 天気は？")
        with patch.object(ar, "FALLBACK_DELAY_SECONDS", 0):
            await cog._fallback_later(message, "天気は？")
        cog._respond.assert_awaited_once()
        relay.mark_fallback_done.assert_awaited_once_with(message.id)

    async def test_failed_groq_post_keeps_queue_item_open(self):
        relay = make_relay()
        cog = self.make_cog(relay, [False, False])
        message = make_message("<@999> 天気は？")
        with patch.object(ar, "FALLBACK_DELAY_SECONDS", 0):
            await cog._fallback_later(message, "天気は？")
        relay.mark_fallback_done.assert_not_awaited()


def make_dm_item(event_id="300", **overrides):
    item = make_item(event_id, kind="dm_message", guild_id="",
                     channel_id="6", content="秘密の相談",
                     context=[{"author_id": "1", "author": "質問者",
                               "content": "前の発言", "created_at": ""}],
                     attachments=[{"filename": "a.png",
                                   "url": "https://example.invalid/a.png",
                                   "size": 10, "content_type": "image/png"}])
    item.update(overrides)
    return item


class DmRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "relay_queue.json"
        self.queue = RelayQueue(self.path)
        self.posted = []

        async def poster(item, text, reaction):
            self.posted.append((item, text, reaction))
            return "777"

        self.service = RelayService(self.queue, poster)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dm_attachment_payload(self):
        payload = dm_attachment_payload(
            filename="dir/a.png", url="https://example.invalid/a.png",
            size=10, content_type="image/png")
        self.assertEqual(payload, {
            "filename": "a.png", "url": "https://example.invalid/a.png",
            "size": 10, "content_type": "image/png"})

    async def test_enqueue_dm_and_fetch_queue(self):
        bridge = RelayBridge.__new__(RelayBridge)
        bridge.queue = self.queue
        prior = SimpleNamespace(
            author=SimpleNamespace(id=1, display_name="質問者"),
            content="前の発言",
            created_at=datetime(2026, 12, 12, tzinfo=timezone.utc))

        def history(limit, before):
            async def gen():
                yield prior
            return gen()

        message = SimpleNamespace(
            id=300, guild=None,
            channel=SimpleNamespace(id=6, history=history),
            author=SimpleNamespace(id=1, display_name="質問者"),
            attachments=[SimpleNamespace(
                filename="a.png", url="https://example.invalid/a.png",
                size=10, content_type="image/png")],
            created_at=datetime(2026, 12, 12, tzinfo=timezone.utc))
        self.assertTrue(await bridge.enqueue_dm(message, "秘密の相談"))
        items = await self.service.fetch_queue(10)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["kind"], "dm_message")
        self.assertEqual(item["event_id"], "300")
        self.assertEqual(item["guild_id"], "")
        self.assertEqual(item["channel_id"], "6")
        self.assertEqual(item["author_id"], "1")
        self.assertEqual(item["content"], "秘密の相談")
        self.assertEqual(item["context"][0]["content"], "前の発言")
        self.assertEqual(item["attachments"][0]["filename"], "a.png")

    async def test_dm_reply_posts_and_scrubs_content(self):
        await self.queue.enqueue(make_dm_item())
        await self.service.fetch_queue(10)
        status, payload = await self.service.reply("300", "返信です")
        self.assertEqual(status, 200)
        self.assertEqual(payload["message_id"], "777")
        self.assertEqual(self.posted[0][0]["channel_id"], "6")
        stored = await self.queue.get("300")
        self.assertEqual(stored["state"], "done")
        # DMの本文・文脈・添付・表示名は保存分から消えている
        self.assertEqual(stored["content"], "")
        self.assertEqual(stored["context"], [])
        self.assertEqual(stored["attachments"], [])
        self.assertEqual(stored["author"], "")
        saved = self.path.read_text(encoding="utf-8")
        self.assertNotIn("秘密の相談", saved)
        self.assertNotIn("前の発言", saved)

    async def test_dm_silent_and_fallback_scrub_content(self):
        await self.queue.enqueue(make_dm_item("301"))
        await self.queue.enqueue(make_dm_item("302"))
        await self.service.fetch_queue(10)
        self.assertEqual((await self.service.silent("301"))[0], 200)
        await self.queue.close("302", "fallback_done")
        for event_id in ("301", "302"):
            stored = await self.queue.get(event_id)
            self.assertEqual(stored["content"], "")
            self.assertEqual(stored["context"], [])

    async def test_dm_release_keeps_content_for_retry(self):
        await self.queue.enqueue(make_dm_item())
        await self.service.fetch_queue(10)
        self.assertEqual((await self.service.release("300"))[0], 200)
        stored = await self.queue.get("300")
        self.assertEqual(stored["state"], "pending")
        self.assertEqual(stored["content"], "秘密の相談")


class RelayBridgeSettingsTests(unittest.TestCase):
    def test_reads_settings_from_bot_config(self):
        # faa_botの設定は .env → bot.config 経由（DISCORD_BOT_TOKEN や GROQ_API と同じ）
        with TemporaryDirectory() as tmp:
            queue_path = str(Path(tmp) / "q.json")
            cog = RelayBridge(SimpleNamespace(config={
                "RELAY_KEY": "secret",
                "RELAY_PORT": "9999",
                "RELAY_QUEUE_PATH": queue_path,
            }))
            self.assertEqual(cog.key, "secret")
            self.assertEqual(cog.port, 9999)
            self.assertEqual(str(cog.queue.path), queue_path)

    def test_environ_fallback_and_config_priority(self):
        with TemporaryDirectory() as tmp:
            queue_path = str(Path(tmp) / "q.json")
            env = {"RELAY_KEY": "from-env", "RELAY_QUEUE_PATH": queue_path}
            with patch.dict(os.environ, env, clear=True):
                cog = RelayBridge(SimpleNamespace(config={}))
                self.assertEqual(cog.key, "from-env")
                cog = RelayBridge(SimpleNamespace(config={"RELAY_KEY": "from-config"}))
                self.assertEqual(cog.key, "from-config")

    def test_defaults_without_settings(self):
        with TemporaryDirectory() as tmp:
            queue_path = str(Path(tmp) / "q.json")
            with patch.dict(os.environ, {}, clear=True):
                cog = RelayBridge(SimpleNamespace(
                    config={"RELAY_QUEUE_PATH": queue_path}))
                self.assertEqual(cog.key, "")
                self.assertEqual(cog.port, 8080)


class KyoteButtonTests(unittest.TestCase):
    AUTHOR = "1365224970439098398"
    CHANNEL = "1530498317220577390"

    def test_parse_valid_all_decisions(self):
        for decision in ("pool", "send", "cancel"):
            parsed = parse_kyote_button_custom_id(
                f"kyote:{decision}:C0007:{self.AUTHOR}:{self.CHANNEL}")
            self.assertEqual(parsed, {
                "decision": decision,
                "unit_id": "C0007",
                "author_id": self.AUTHOR,
                "channel_id": self.CHANNEL,
            })

    def test_parse_malformed(self):
        bad = [
            "other:pool:C0007:1:2",       # bad prefix
            "kyote:pool:C0007:1",         # too few parts
            "kyote:pool:C0007:1:2:3",     # too many parts
            "kyote:later:C0007:1:2",      # bad decision
            "kyote:pool:C0007:abc:2",     # non-digit author
            "kyote:pool:C0007:1:xyz",     # non-digit channel
            "kyote:pool:Q7:1:2",          # bad unit id
            "kyote:pool:C7x:1:2",         # bad unit id
            "kyote:pool::1:2",            # empty unit id
            "",
            None,
            123,
        ]
        for custom_id in bad:
            with self.subTest(custom_id=custom_id):
                self.assertIsNone(parse_kyote_button_custom_id(custom_id))

    def test_decision_payload_and_content(self):
        payload = kyote_decision_payload(
            unit_id="C0007", decision="pool", author_id=self.AUTHOR,
            channel_id=self.CHANNEL, author="直人")
        self.assertEqual(payload, {
            "unit_id": "C0007",
            "decision": "pool",
            "author_id": self.AUTHOR,
            "channel_id": self.CHANNEL,
            "author": "直人",
        })
        content = kyote_decision_content(payload)
        self.assertTrue(content.startswith("[[KYOTE_DECISION]] "))
        self.assertEqual(
            json.loads(content[len("[[KYOTE_DECISION]] "):]), payload)


def make_kyote_interaction(custom_id, user_id, interaction_id=777):
    return SimpleNamespace(
        id=interaction_id,
        guild_id=1,
        user=SimpleNamespace(id=int(user_id), display_name="直人"),
        data={"custom_id": custom_id},
        response=SimpleNamespace(send_message=AsyncMock()),
    )


class KyoteButtonListenerTests(unittest.IsolatedAsyncioTestCase):
    AUTHOR = "1365224970439098398"
    CHANNEL = "1530498317220577390"

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.cog = RelayBridge(SimpleNamespace(config={
            "RELAY_KEY": "secret",
            "RELAY_QUEUE_PATH": str(Path(self.tmp.name) / "q.json"),
        }))
        self.cog.enabled = True

    def tearDown(self):
        self.tmp.cleanup()

    async def test_author_gets_ack_and_one_queue_item(self):
        acks = {
            "pool": "受け付けました。毎日配信に追加します。",
            "send": "受け付けました。今チャンネルへ送ります。",
            "cancel": "受け付けました。キャンセルします。",
        }
        for i, (decision, ack) in enumerate(acks.items()):
            interaction = make_kyote_interaction(
                f"kyote:{decision}:C0007:{self.AUTHOR}:{self.CHANNEL}",
                self.AUTHOR, interaction_id=700 + i)
            await self.cog.on_interaction(interaction)
            interaction.response.send_message.assert_awaited_once_with(
                ack, ephemeral=True)
            item = await self.cog.queue.get(str(700 + i))
            self.assertEqual(item["kind"], "kyote_decision")
            self.assertEqual(item["payload"], {
                "unit_id": "C0007",
                "decision": decision,
                "author_id": self.AUTHOR,
                "channel_id": self.CHANNEL,
                "author": "直人",
            })
            self.assertEqual(item["channel_id"], self.CHANNEL)
            self.assertTrue(item["content"].startswith("[[KYOTE_DECISION]] "))

    async def test_non_author_gets_denial_and_nothing_enqueued(self):
        interaction = make_kyote_interaction(
            f"kyote:pool:C0007:{self.AUTHOR}:{self.CHANNEL}", "12345")
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_awaited_once_with(
            "作成者だけが操作できます。", ephemeral=True)
        self.assertFalse(self.cog.queue.has_pending())

    async def test_malformed_custom_id_gets_error_and_nothing_enqueued(self):
        interaction = make_kyote_interaction(
            "kyote:later:C0007:1:2", self.AUTHOR)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_awaited_once_with(
            "このボタンは使えません。", ephemeral=True)
        self.assertFalse(self.cog.queue.has_pending())

    async def test_non_kyote_interaction_is_ignored(self):
        interaction = make_kyote_interaction("other:pool:C0007:1:2", self.AUTHOR)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_not_awaited()
        self.assertFalse(self.cog.queue.has_pending())

    async def test_disabled_cog_ignores_interaction(self):
        self.cog.enabled = False
        interaction = make_kyote_interaction(
            f"kyote:pool:C0007:{self.AUTHOR}:{self.CHANNEL}", self.AUTHOR)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_not_awaited()
        self.assertFalse(self.cog.queue.has_pending())

    async def test_enqueue_failure_gets_failure_message(self):
        custom_id = f"kyote:pool:C0007:{self.AUTHOR}:{self.CHANNEL}"
        first = make_kyote_interaction(custom_id, self.AUTHOR)
        await self.cog.on_interaction(first)
        self.assertTrue(self.cog.queue.has_pending())
        # 同じ interaction.id では重複排除で enqueue が False になる
        second = make_kyote_interaction(custom_id, self.AUTHOR)
        await self.cog.on_interaction(second)
        second.response.send_message.assert_awaited_once_with(
            "受け付けに失敗しました。もう一度お試しください。", ephemeral=True)


class ApprovalButtonTests(unittest.TestCase):
    def test_parse_valid(self):
        for decision in ("approve", "reject"):
            parsed = parse_approval_button_custom_id(
                f"approval:{decision}:req-2026_001")
            self.assertEqual(parsed, {
                "decision": decision, "request_id": "req-2026_001"})

    def test_parse_malformed(self):
        bad = [
            "other:approve:req1",          # bad prefix
            "approval:approve",            # too few parts
            "approval:approve:req1:extra",  # too many parts
            "approval:later:req1",         # bad decision
            "approval:approve:",           # empty request id
            "approval:approve:req.1",      # dot not allowed
            "approval:approve:req 1",      # space not allowed
            "approval:approve:依頼1",       # non-ascii not allowed
            "approval:approve:" + "a" * 81,  # too long
            "",
            None,
            123,
        ]
        for custom_id in bad:
            with self.subTest(custom_id=custom_id):
                self.assertIsNone(parse_approval_button_custom_id(custom_id))

    def test_decision_payload_and_content(self):
        payload = approval_decision_payload(
            request_id="req-1", decision="approve",
            approver_id=APPROVAL_ADMIN_ID, message_id=111, channel_id=222)
        self.assertEqual(payload, {
            "request_id": "req-1",
            "decision": "approve",
            "approver_id": APPROVAL_ADMIN_ID,
            "message_id": "111",
            "channel_id": "222",
        })
        content = approval_decision_content(payload)
        self.assertTrue(content.startswith("[[APPROVAL_DECISION]] "))
        self.assertEqual(
            json.loads(content[len("[[APPROVAL_DECISION]] "):]), payload)

    def test_result_content_keeps_original_and_appends_line(self):
        self.assertEqual(
            approval_result_content("投稿してよいですか？", "approve"),
            "投稿してよいですか？\n\n✅ 承認済み")
        self.assertEqual(
            approval_result_content("投稿してよいですか？", "reject"),
            "投稿してよいですか？\n\n❌ 拒否済み")
        self.assertEqual(approval_result_content("", "approve"), "✅ 承認済み")

    def test_result_content_truncates_to_discord_limit(self):
        result = approval_result_content("あ" * 3000, "reject")
        self.assertLessEqual(len(result), 2000)
        self.assertTrue(result.endswith("❌ 拒否済み"))

    def test_disabled_view_fallback_buttons(self):
        view = approval_disabled_view(SimpleNamespace(components=[]), "req-1")
        self.assertEqual(
            [(b.label, b.custom_id, b.disabled) for b in view.children],
            [("承認", "approval:approve:req-1", True),
             ("拒否", "approval:reject:req-1", True)])


def make_approval_interaction(custom_id, user_id, interaction_id=888,
                              message_content="投稿してよいですか？",
                              edit_side_effect=None):
    return SimpleNamespace(
        id=interaction_id,
        guild_id=1,
        channel_id=222,
        user=SimpleNamespace(id=int(user_id), display_name="のすけ"),
        data={"custom_id": custom_id},
        message=SimpleNamespace(id=111, content=message_content,
                                components=[]),
        response=SimpleNamespace(
            send_message=AsyncMock(),
            edit_message=AsyncMock(side_effect=edit_side_effect)),
    )


class ApprovalButtonListenerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.cog = RelayBridge(SimpleNamespace(config={
            "RELAY_KEY": "secret",
            "RELAY_QUEUE_PATH": str(Path(self.tmp.name) / "q.json"),
        }))
        self.cog.enabled = True

    def tearDown(self):
        self.tmp.cleanup()

    async def test_admin_approve_enqueues_and_disables_buttons(self):
        interaction = make_approval_interaction(
            "approval:approve:req-1", APPROVAL_ADMIN_ID)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_not_awaited()
        interaction.response.edit_message.assert_awaited_once()
        edit_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertEqual(edit_kwargs["content"],
                         "投稿してよいですか？\n\n✅ 承認済み")
        self.assertTrue(all(b.disabled for b in edit_kwargs["view"].children))
        item = await self.cog.queue.get("888")
        self.assertEqual(item["kind"], "approval_decision")
        self.assertEqual(item["payload"], {
            "request_id": "req-1",
            "decision": "approve",
            "approver_id": APPROVAL_ADMIN_ID,
            "message_id": "111",
            "channel_id": "222",
        })
        self.assertEqual(item["channel_id"], "222")
        self.assertEqual(item["author_id"], APPROVAL_ADMIN_ID)
        self.assertTrue(item["content"].startswith("[[APPROVAL_DECISION]] "))

    async def test_admin_reject_shows_rejected(self):
        interaction = make_approval_interaction(
            "approval:reject:req-2", APPROVAL_ADMIN_ID)
        await self.cog.on_interaction(interaction)
        edit_kwargs = interaction.response.edit_message.await_args.kwargs
        self.assertEqual(edit_kwargs["content"],
                         "投稿してよいですか？\n\n❌ 拒否済み")
        item = await self.cog.queue.get("888")
        self.assertEqual(item["payload"]["decision"], "reject")

    async def test_non_admin_gets_denial_and_nothing_enqueued(self):
        interaction = make_approval_interaction("approval:approve:req-1", "12345")
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_awaited_once_with(
            "管理者だけが操作できます。", ephemeral=True)
        interaction.response.edit_message.assert_not_awaited()
        self.assertFalse(self.cog.queue.has_pending())

    async def test_malformed_custom_id_gets_error_and_nothing_enqueued(self):
        interaction = make_approval_interaction(
            "approval:approve:req.1", APPROVAL_ADMIN_ID)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_awaited_once_with(
            "このボタンは使えません。", ephemeral=True)
        self.assertFalse(self.cog.queue.has_pending())

    async def test_second_decision_for_same_request_is_rejected(self):
        first = make_approval_interaction(
            "approval:approve:req-1", APPROVAL_ADMIN_ID, interaction_id=800)
        await self.cog.on_interaction(first)
        second = make_approval_interaction(
            "approval:reject:req-1", APPROVAL_ADMIN_ID, interaction_id=801)
        await self.cog.on_interaction(second)
        second.response.send_message.assert_awaited_once_with(
            "すでに決定済みです。", ephemeral=True)
        second.response.edit_message.assert_not_awaited()
        self.assertIsNone(await self.cog.queue.get("801"))

    async def test_edit_failure_still_enqueues_and_acks_ephemerally(self):
        interaction = make_approval_interaction(
            "approval:approve:req-1", APPROVAL_ADMIN_ID,
            edit_side_effect=RuntimeError("edit failed"))
        await self.cog.on_interaction(interaction)
        self.assertTrue(self.cog.queue.has_pending())
        interaction.response.send_message.assert_awaited_once_with(
            "承認を受け付けました。", ephemeral=True)

    async def test_disabled_cog_ignores_interaction(self):
        self.cog.enabled = False
        interaction = make_approval_interaction(
            "approval:approve:req-1", APPROVAL_ADMIN_ID)
        await self.cog.on_interaction(interaction)
        interaction.response.send_message.assert_not_awaited()
        interaction.response.edit_message.assert_not_awaited()
        self.assertFalse(self.cog.queue.has_pending())


class AffinityAdjustPayloadTests(unittest.TestCase):
    def test_valid_payload(self):
        parsed = parse_affinity_adjust_payload(
            {"user_id": "123", "amount": 10, "reason": " 進捗が良い "})
        self.assertEqual(parsed, {"user_id": 123, "amount": 10,
                                  "reason": "進捗が良い"})

    def test_reason_is_optional(self):
        parsed = parse_affinity_adjust_payload({"user_id": 123, "amount": -5})
        self.assertEqual(parsed["reason"], "")

    def test_amount_bounds(self):
        for amount in (AFFINITY_AUTO_MAX_AMOUNT, -AFFINITY_AUTO_MAX_AMOUNT):
            parsed = parse_affinity_adjust_payload(
                {"user_id": "1", "amount": amount})
            self.assertEqual(parsed["amount"], amount)
        for amount in (0, AFFINITY_AUTO_MAX_AMOUNT + 1,
                       -AFFINITY_AUTO_MAX_AMOUNT - 1, True, "10", 1.5, None):
            with self.assertRaises(ValueError):
                parse_affinity_adjust_payload({"user_id": "1", "amount": amount})

    def test_user_id_required(self):
        for body in ({}, {"amount": 5}, {"user_id": "", "amount": 5},
                     {"user_id": "abc", "amount": 5},
                     {"user_id": True, "amount": 5}, None, []):
            with self.assertRaises(ValueError):
                parse_affinity_adjust_payload(body)

    def test_reason_too_long(self):
        with self.assertRaises(ValueError):
            parse_affinity_adjust_payload(
                {"user_id": "1", "amount": 5, "reason": "あ" * 201})


class ShiritoriCorrectPayloadTests(unittest.TestCase):
    def test_valid_payload(self):
        parsed = parse_shiritori_correct_payload(
            {"term": " 算数 ", "reading": "さんすう", "subject": "数学",
             "user_id": "42"})
        self.assertEqual(parsed, {"term": "算数", "reading": "さんすう",
                                  "subject": "数学", "user_id": 42})
        parsed = parse_shiritori_correct_payload(
            {"term": "算数", "reading": "さんすう", "subject": "数学",
             "user_id": 42})
        self.assertEqual(parsed["user_id"], 42)

    def test_invalid_payload(self):
        valid = {"term": "算数", "reading": "さんすう", "subject": "数学",
                 "user_id": "42"}
        for body in (None, [], {},
                     {**valid, "term": ""}, {**valid, "term": "  "},
                     {**valid, "reading": None}, {**valid, "subject": 1},
                     {**valid, "user_id": ""}, {**valid, "user_id": "abc"},
                     {**valid, "user_id": True}, {**valid, "user_id": 1.5},
                     {**valid, "term": "あ" * 101},
                     {**valid, "reading": "あ" * 101},
                     {**valid, "subject": "あ" * 51}):
            with self.assertRaises(ValueError):
                parse_shiritori_correct_payload(body)


class ShiritoriCorrectHandlerTests(unittest.IsolatedAsyncioTestCase):
    def _cog(self, tmp, shiritori_cog):
        bot = SimpleNamespace(
            config={"RELAY_KEY": "secret",
                    "RELAY_QUEUE_PATH": str(Path(tmp) / "q.json"),
                    "TTS_QUEUE_PATH": str(Path(tmp) / "tts.json"),
                    "TTS_MODELS_PATH": str(Path(tmp) / "models.json"),
                    "RELAY_QUIZ_PATH": str(Path(tmp) / "quiz.json")},
            get_cog=lambda name: shiritori_cog if name == "Shiritori" else None)
        return RelayBridge(bot)

    def _request(self, body, key="secret"):
        async def json_body():
            return body
        return SimpleNamespace(headers={"X-Relay-Key": key}, json=json_body)

    async def test_correct_calls_store_and_returns_next_kana(self):
        calls = []

        def correct_ng(term, reading, subject, user_id):
            calls.append((term, reading, subject, user_id))
            return {"removed_penalties": 1, "next_kana": "う"}

        shiritori_cog = SimpleNamespace(
            store=SimpleNamespace(correct_ng=correct_ng))
        with TemporaryDirectory() as tmp:
            cog = self._cog(tmp, shiritori_cog)
            response = await cog._handle_shiritori_correct(self._request(
                {"term": "算数", "reading": "さんすう", "subject": "数学",
                 "user_id": "42"}))
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.text),
                         {"ok": True, "next_kana": "う",
                          "removed_penalties": 1})
        self.assertEqual(calls, [("算数", "さんすう", "数学", 42)])

    async def test_unauthorized_and_invalid_and_unavailable(self):
        valid = {"term": "算数", "reading": "さんすう", "subject": "数学",
                 "user_id": "42"}
        with TemporaryDirectory() as tmp:
            cog = self._cog(tmp, None)
            response = await cog._handle_shiritori_correct(
                self._request(valid, key="wrong"))
            self.assertEqual(response.status, 401)
            response = await cog._handle_shiritori_correct(
                self._request({**valid, "reading": ""}))
            self.assertEqual(response.status, 400)
            # Shiritori Cog が無ければ503
            response = await cog._handle_shiritori_correct(
                self._request(valid))
            self.assertEqual(response.status, 503)


class AdjustByRelayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "affinity.db")
        patcher = patch.object(affinity_module, "DB_PATH", db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cog = Affinity(SimpleNamespace())
        self.addCleanup(self.cog.db.close)
        self.addCleanup(self.tmp.cleanup)
        self.now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)

    def test_adjust_records_history(self):
        before, after = self.cog.adjust_by_relay(42, 10, "進捗が良い", self.now)
        self.assertEqual((before, after), (0, 10))
        before, after = self.cog.adjust_by_relay(42, -5, "荒らし気味", self.now)
        self.assertEqual((before, after), (10, 5))
        rows = self.cog.db.execute(
            "SELECT delta, reason, note FROM affinity_log ORDER BY id").fetchall()
        self.assertEqual([row["delta"] for row in rows], [10, -5])
        self.assertTrue(all(row["reason"] == "relay_auto" for row in rows))
        self.assertEqual(json.loads(rows[0]["note"])["reason"], "進捗が良い")

    def test_adjust_rejects_out_of_range(self):
        limit = affinity_module.RELAY_AUTO_MAX_AMOUNT
        for amount in (0, limit + 1, -limit - 1):
            with self.assertRaises(ValueError):
                self.cog.adjust_by_relay(42, amount, "理由", self.now)
        row = self.cog.db.execute(
            "SELECT COUNT(*) AS n FROM affinity_log").fetchone()
        self.assertEqual(row["n"], 0)


class EnqueueTaskTests(unittest.IsolatedAsyncioTestCase):
    """Bot発タスクの payload / author_id がキュー項目へ渡る。"""

    async def test_enqueue_task_with_payload(self):
        bridge = RelayBridge.__new__(RelayBridge)
        bridge.queue = SimpleNamespace(enqueue=AsyncMock(return_value=True))
        anchor = SimpleNamespace(
            id=555, guild=SimpleNamespace(id=100),
            channel=SimpleNamespace(id=200))
        ok = await bridge.enqueue_task(
            anchor, "shiritori_allin", "依頼文", author="しりとり",
            payload={"subject": "数学", "charge": 35}, author_id="42")
        self.assertTrue(ok)
        item = bridge.queue.enqueue.await_args.args[0]
        self.assertEqual(item["kind"], "shiritori_allin")
        self.assertEqual(item["payload"], {"subject": "数学", "charge": 35})
        self.assertEqual(item["author_id"], "42")
        self.assertEqual(item["event_id"], "555")

    async def test_enqueue_task_without_payload_defaults(self):
        bridge = RelayBridge.__new__(RelayBridge)
        bridge.queue = SimpleNamespace(enqueue=AsyncMock(return_value=True))
        anchor = SimpleNamespace(
            id=556, guild=None, channel=SimpleNamespace(id=200))
        await bridge.enqueue_task(anchor, "shiritori_judge", "依頼文")
        item = bridge.queue.enqueue.await_args.args[0]
        self.assertEqual(item["payload"], {})
        self.assertEqual(item["author_id"], "")


class RevealButtonTests(unittest.TestCase):
    def test_parse_valid_custom_id(self):
        self.assertEqual(
            parse_reveal_button_custom_id("reveal:weekday-grid-20261231_v2"),
            {"reveal_id": "weekday-grid-20261231_v2"})

    def test_parse_rejects_malformed_custom_ids(self):
        for custom_id in (
            "reveal:",                 # empty reveal id
            "reveal:a:b",              # too many parts
            "reveal:req.1",            # dot not allowed
            "reveal:req 1",            # space not allowed
            "reveal:" + "a" * 81,      # too long
            "kyote:pool:C0001:1:2",    # other button kind
            None,
            123,
        ):
            with self.subTest(custom_id=custom_id):
                self.assertIsNone(parse_reveal_button_custom_id(custom_id))

    def test_store_register_and_reload(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "reveal.json"
            store = RevealStore(path)
            status, payload = store.register(
                {"reveal_id": "grid-v2", "text": " 回答とscript "})
            self.assertEqual(status, 200)
            self.assertEqual(payload, {"ok": True, "reveal_id": "grid-v2"})
            reloaded = RevealStore(path)
            self.assertEqual(reloaded.get("grid-v2")["text"], "回答とscript")
            self.assertIsNone(reloaded.get("unknown"))

    def test_store_rejects_invalid_registration(self):
        with TemporaryDirectory() as tmp:
            store = RevealStore(Path(tmp) / "reveal.json")
            for body in (
                {"reveal_id": "bad.id", "text": "x"},
                {"reveal_id": "", "text": "x"},
                {"reveal_id": "ok", "text": ""},
                {"reveal_id": "ok", "text": "  "},
                {"reveal_id": "ok", "text": "あ" * 8001},
                {"reveal_id": "ok"},
            ):
                with self.subTest(body=str(body)[:40]):
                    status, _ = store.register(body)
                    self.assertEqual(status, 400)
            self.assertIsNone(store.get("ok"))


def make_reveal_interaction(custom_id, user_id=12345):
    return SimpleNamespace(
        id=999,
        guild_id=1,
        channel_id=222,
        user=SimpleNamespace(id=user_id, display_name="利用者",
                             send=AsyncMock()),
        data={"custom_id": custom_id},
        message=SimpleNamespace(id=111, content="音声", components=[]),
        response=SimpleNamespace(send_message=AsyncMock(),
                                 edit_message=AsyncMock()),
    )


class RevealButtonListenerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.cog = RelayBridge(SimpleNamespace(config={
            "RELAY_KEY": "secret",
            "RELAY_QUEUE_PATH": str(Path(self.tmp.name) / "q.json"),
            "RELAY_REVEAL_PATH": str(Path(self.tmp.name) / "reveal.json"),
        }))
        self.cog.enabled = True
        self.cog.reveal_store.register(
            {"reveal_id": "grid-v2", "text": "回答です\nscriptです"})

    def tearDown(self):
        self.tmp.cleanup()

    async def test_press_dms_answer_and_script_to_presser(self):
        interaction = make_reveal_interaction("reveal:grid-v2")
        await self.cog.on_interaction(interaction)
        interaction.user.send.assert_awaited_once_with(
            content="回答です\nscriptです")
        interaction.response.send_message.assert_awaited_once_with(
            "回答とscriptをDMで送りました。", ephemeral=True)
        self.assertFalse(self.cog.queue.has_pending())

    async def test_second_press_within_cooldown_does_not_resend(self):
        first = make_reveal_interaction("reveal:grid-v2")
        await self.cog.on_interaction(first)
        second = make_reveal_interaction("reveal:grid-v2")
        await self.cog.on_interaction(second)
        second.user.send.assert_not_awaited()
        second.response.send_message.assert_awaited_once_with(
            "回答とscriptは送信済みです。DMを確認してください。",
            ephemeral=True)

    async def test_unknown_reveal_id_gets_error(self):
        interaction = make_reveal_interaction("reveal:unknown")
        await self.cog.on_interaction(interaction)
        interaction.user.send.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once_with(
            "このボタンは使えません。", ephemeral=True)


if __name__ == "__main__":
    unittest.main()
