import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs import ai_reply as ar
from cogs.ai_reply import AIReply, is_urgent


class IsUrgentTests(unittest.TestCase):
    def test_japanese_phrases(self):
        self.assertTrue(is_urgent("すぐに返答して、今日の天気は？"))
        self.assertTrue(is_urgent("いますぐに教えて"))
        self.assertTrue(is_urgent("今すぐ答えてほしい"))
        self.assertTrue(is_urgent("至急お願いします"))

    def test_english_phrases(self):
        self.assertTrue(is_urgent("reply now: what time is it?"))
        self.assertTrue(is_urgent("Please answer RIGHT NOW"))
        self.assertTrue(is_urgent("tell me immediately"))
        self.assertTrue(is_urgent("asap please"))

    def test_not_urgent(self):
        self.assertFalse(is_urgent("今日の天気は？"))
        self.assertFalse(is_urgent("すぐに終わるって本当？"))   # 「すぐに」だけでは発動しない
        self.assertFalse(is_urgent("この仕様を考えておいて"))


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


def make_routing_cog(member=True, relay=None):
    cog = AIReply.__new__(AIReply)
    not_found = ar.discord.HTTPException(
        SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")
    guild = SimpleNamespace(
        get_member=lambda uid: object() if member else None,
        fetch_member=AsyncMock(
            return_value=object() if member else None,
            side_effect=None if member else not_found),
    )
    cog.bot = SimpleNamespace(
        user=SimpleNamespace(id=999),
        get_cog=lambda name: relay if name == "RelayBridge" else None,
        get_guild=lambda gid: guild if gid == ar.DM_HOME_GUILD_ID else None,
    )
    cog._respond = AsyncMock()
    cog.scheduled = []
    cog._schedule_fallback = lambda message, question: cog.scheduled.append((message, question))
    return cog


def make_dm_message(content, msg_id=20, attachments=None):
    return SimpleNamespace(
        id=msg_id,
        guild=None,
        content=content,
        attachments=attachments or [],
        mentions=[],
        mention_everyone=False,
        reference=None,
        author=SimpleNamespace(id=1, bot=False, display_name="質問者"),
        channel=SimpleNamespace(id=6, type=ar.discord.ChannelType.private),
        add_reaction=AsyncMock(),
    )


class RoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_urgent_goes_to_groq_immediately(self):
        cog = make_routing_cog()
        await cog.on_message(make_message("<@999> すぐに返答して、天気は？"))
        cog._respond.assert_awaited_once()
        self.assertEqual(cog.scheduled, [])
        self.assertFalse(cog._respond.await_args.args[2])   # deepではない

    async def test_normal_mention_waits_for_claude(self):
        cog = make_routing_cog()
        message = make_message("<@999> 天気は？")
        await cog.on_message(message)
        cog._respond.assert_not_awaited()
        self.assertEqual(cog.scheduled, [(message, "天気は？")])
        message.add_reaction.assert_awaited_once_with(ar.ACK_REACTION)

    async def test_ack_failure_does_not_break_routing(self):
        cog = make_routing_cog()
        message = make_message("<@999> 天気は？")
        message.add_reaction = AsyncMock(side_effect=RuntimeError("権限なし"))
        await cog.on_message(message)
        self.assertEqual(cog.scheduled, [(message, "天気は？")])

    async def test_deep_still_goes_to_groq_immediately(self):
        cog = make_routing_cog()
        await cog.on_message(make_message("<@999> 深く考えて、なぜ空は青いの？"))
        cog._respond.assert_awaited_once()
        self.assertTrue(cog._respond.await_args.args[2])   # deep
        self.assertEqual(cog.scheduled, [])


def make_relay_stub():
    return SimpleNamespace(enabled=True, enqueue_mention=AsyncMock(),
                           enqueue_dm=AsyncMock())


class DmRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_dm_waits_for_claude(self):
        relay = make_relay_stub()
        cog = make_routing_cog(relay=relay)
        message = make_dm_message("天気は？")
        await cog.on_message(message)
        cog._respond.assert_not_awaited()
        relay.enqueue_dm.assert_awaited_once_with(message, "天気は？")
        relay.enqueue_mention.assert_not_awaited()
        self.assertEqual(cog.scheduled, [(message, "天気は？")])
        message.add_reaction.assert_awaited_once_with(ar.ACK_REACTION)

    async def test_non_member_dm_is_ignored(self):
        relay = make_relay_stub()
        cog = make_routing_cog(member=False, relay=relay)
        message = make_dm_message("天気は？")
        await cog.on_message(message)
        cog._respond.assert_not_awaited()
        relay.enqueue_dm.assert_not_awaited()
        self.assertEqual(cog.scheduled, [])
        message.add_reaction.assert_not_awaited()

    async def test_urgent_dm_goes_to_groq_immediately(self):
        relay = make_relay_stub()
        cog = make_routing_cog(relay=relay)
        await cog.on_message(make_dm_message("すぐに返答して、天気は？"))
        cog._respond.assert_awaited_once()
        relay.enqueue_dm.assert_not_awaited()
        self.assertEqual(cog.scheduled, [])

    async def test_attachment_only_dm_is_enqueued(self):
        relay = make_relay_stub()
        cog = make_routing_cog(relay=relay)
        attachment = SimpleNamespace(filename="a.png", url="https://example.invalid/a.png",
                                     size=10, content_type="image/png")
        message = make_dm_message("", attachments=[attachment])
        await cog.on_message(message)
        relay.enqueue_dm.assert_awaited_once_with(message, "")
        # Groqフォールバック用の質問文には添付の注記が付く
        self.assertEqual(cog.scheduled,
                         [(message, "（添付ファイルあり。内容は読めません）")])

    async def test_empty_dm_is_ignored(self):
        relay = make_relay_stub()
        cog = make_routing_cog(relay=relay)
        message = make_dm_message("")
        await cog.on_message(message)
        relay.enqueue_dm.assert_not_awaited()
        self.assertEqual(cog.scheduled, [])


def history_of(items):
    def history(limit, after):
        async def gen():
            for item in items:
                yield item
        return gen()
    return history


def history_item(author_id, reply_to=None):
    return SimpleNamespace(
        author=SimpleNamespace(id=author_id),
        reference=SimpleNamespace(message_id=reply_to) if reply_to is not None else None,
    )


class AnsweredByBotTests(unittest.IsolatedAsyncioTestCase):
    def make_cog(self, items):
        cog = AIReply.__new__(AIReply)
        cog.bot = SimpleNamespace(user=SimpleNamespace(id=999))
        message = SimpleNamespace(
            id=10, channel=SimpleNamespace(history=history_of(items)))
        return cog, message

    async def test_bot_reply_counts_as_answered(self):
        cog, message = self.make_cog([history_item(999, reply_to=10)])
        self.assertTrue(await cog._answered_by_bot(message))

    async def test_bot_post_without_reply_does_not_count(self):
        cog, message = self.make_cog([history_item(999)])
        self.assertFalse(await cog._answered_by_bot(message))

    async def test_bot_reply_to_another_message_does_not_count(self):
        cog, message = self.make_cog([history_item(999, reply_to=11)])
        self.assertFalse(await cog._answered_by_bot(message))

    async def test_human_reply_does_not_count(self):
        cog, message = self.make_cog([history_item(1, reply_to=10)])
        self.assertFalse(await cog._answered_by_bot(message))

    async def test_no_messages(self):
        cog, message = self.make_cog([])
        self.assertFalse(await cog._answered_by_bot(message))


class FallbackLaterTests(unittest.IsolatedAsyncioTestCase):
    def make_cog(self, answered):
        cog = AIReply.__new__(AIReply)
        cog._respond = AsyncMock()
        cog._answered_by_bot = AsyncMock(return_value=answered)
        return cog

    async def test_answered_by_claude_skips_groq(self):
        cog = self.make_cog(True)
        with patch.object(ar, "FALLBACK_DELAY_SECONDS", 0):
            await cog._fallback_later(make_message("<@999> 天気は？"), "天気は？")
        cog._respond.assert_not_awaited()

    async def test_unanswered_falls_back_to_groq(self):
        cog = self.make_cog(False)
        message = make_message("<@999> 天気は？")
        with patch.object(ar, "FALLBACK_DELAY_SECONDS", 0):
            await cog._fallback_later(message, "天気は？")
        cog._respond.assert_awaited_once_with(message, "天気は？", False)


if __name__ == "__main__":
    unittest.main()
