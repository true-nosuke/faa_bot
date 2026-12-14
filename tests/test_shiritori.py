"""分野限定しりとり（cogs/shiritori.py）の単体テスト。"""
import json
import sys
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cogs import shiritori as shiritori_mod
from cogs.shiritori import (BOT_TURN_KIND, Shiritori, ShiritoriStore,
                            build_bot_turn_task_content, build_judge_prompt,
                            effective_last_kana, expected_start, field_of,
                            format_bot_term, format_duplicate,
                            format_judged, format_mismatch, format_not_kana,
                            format_unknown, is_kana_only, kata_to_hira,
                            normalize_term, parse_bot_turn_reply,
                            parse_judge_response, validate_bot_term)

JST = ZoneInfo("Asia/Tokyo")


class KanaTests(unittest.TestCase):
    def test_hiragana_ok(self):
        self.assertTrue(is_kana_only("さんすう"))
        self.assertTrue(is_kana_only("うみ"))

    def test_katakana_ok(self):
        self.assertTrue(is_kana_only("エネルギー"))
        self.assertTrue(is_kana_only("サン"))

    def test_mixed_rejected(self):
        self.assertFalse(is_kana_only("さんすう1"))
        self.assertFalse(is_kana_only("算数"))
        self.assertFalse(is_kana_only("さんすう 算数"))
        self.assertFalse(is_kana_only("サンすう"))  # ひらがな・カタカナ混在
        self.assertFalse(is_kana_only(""))
        self.assertFalse(is_kana_only("hello"))

    def test_kata_to_hira(self):
        self.assertEqual(kata_to_hira("エネルギー"), "えねるぎー")
        self.assertEqual(kata_to_hira("サン"), "さん")

    def test_normalize_term(self):
        self.assertEqual(normalize_term("エネルギー"), "えねるぎー")
        self.assertEqual(normalize_term(" さんすう "), "さんすう")


class ChainTests(unittest.TestCase):
    def test_effective_last_kana(self):
        self.assertEqual(effective_last_kana("うみ"), "み")
        self.assertEqual(effective_last_kana("さん"), "さ")  # んは1つ前の文字
        self.assertEqual(effective_last_kana("ほん"), "ほ")
        self.assertEqual(effective_last_kana("ん"), "ん")  # 1文字だけならそのまま

    def test_expected_start(self):
        self.assertIsNone(expected_start(None))
        self.assertEqual(expected_start("うみ"), "み")
        self.assertEqual(expected_start("さん"), "さ")


class JudgeTests(unittest.TestCase):
    def test_parse_full(self):
        r = parse_judge_response(
            '{"kanji": "算数", "subject": "数学", "subjects": ["数学"]}')
        self.assertEqual(r["kanji"], "算数")
        self.assertEqual(r["subject"], "数学")
        self.assertEqual(r["subjects"], ["数学"])

    def test_parse_multiple_subjects(self):
        r = parse_judge_response(
            '判定します {"kanji": "算数", "subject": "", "subjects": ["数学", "物理"]}')
        self.assertEqual(r["subject"], "")
        self.assertEqual(r["subjects"], ["数学", "物理"])

    def test_parse_invalid(self):
        self.assertEqual(parse_judge_response("判定できません"), {})
        self.assertEqual(parse_judge_response(""), {})

    def test_prompt_mentions_katakana_priority(self):
        prompt = build_judge_prompt("えねるぎー")
        self.assertIn("えねるぎー", prompt)
        self.assertIn("カタカナ用語", prompt)
        self.assertIn("JSON", prompt)

    def test_field_of(self):
        self.assertEqual(field_of("数学"), "理系")
        self.assertEqual(field_of("地理"), "文系")
        self.assertIsNone(field_of("不明な科目"))


class BotTurnTests(unittest.TestCase):
    """連携先ClaudeへのBot用語の依頼文・返信の解析・検証。"""

    def test_task_content_has_start_and_rules(self):
        content = build_bot_turn_task_content(
            "み", ["さんすう", "うみ"])
        self.assertIn("「み」から始まる", content)
        self.assertIn("さんすう", content)
        self.assertIn("うみ", content)
        self.assertIn("カタカナ用語", content)
        self.assertIn('{"kana": "ひらがなの用語", "kanji": "漢字", "subject": "科目"}', content)
        self.assertIn("JSONのみ", content)

    def test_task_content_without_used_terms(self):
        content = build_bot_turn_task_content("み", [])
        self.assertIn("「み」から始まる", content)
        self.assertNotIn("すでに出ている", content)

    def test_parse_reply_full(self):
        r = parse_bot_turn_reply(
            '{"kana": "うみ", "kanji": "海", "subject": "地理"}')
        self.assertEqual(r, {"kana": "うみ", "kanji": "海", "subject": "地理"})

    def test_parse_reply_kanji_defaults_to_kana(self):
        r = parse_bot_turn_reply('{"kana": "うみ"}')
        self.assertEqual(r["kanji"], "うみ")
        self.assertEqual(r["subject"], "")

    def test_parse_reply_invalid(self):
        self.assertEqual(parse_bot_turn_reply("うみ"), {})
        self.assertEqual(parse_bot_turn_reply(""), {})
        self.assertEqual(parse_bot_turn_reply('{"kanji": "海"}'), {})

    def test_validate_ok(self):
        store = ShiritoriStore(Path("/tmp/nonexistent-shiritori-a.json"),
                               Path("/tmp/nonexistent-shiritori-a-backup.json"))
        term = {"kana": "うみ", "kanji": "海", "subject": "地理"}
        self.assertEqual(validate_bot_term(term, "う", store), term)

    def test_validate_wrong_start(self):
        store = ShiritoriStore(Path("/tmp/nonexistent-shiritori-b.json"),
                               Path("/tmp/nonexistent-shiritori-b-backup.json"))
        term = {"kana": "かぜ", "kanji": "風", "subject": "理科"}
        self.assertIsNone(validate_bot_term(term, "う", store))

    def test_validate_not_kana(self):
        store = ShiritoriStore(Path("/tmp/nonexistent-shiritori-c.json"),
                               Path("/tmp/nonexistent-shiritori-c-backup.json"))
        term = {"kana": "海", "kanji": "海", "subject": "地理"}
        self.assertIsNone(validate_bot_term(term, "う", store))

    def test_validate_duplicate(self):
        store = ShiritoriStore(Path("/tmp/nonexistent-shiritori-d.json"),
                               Path("/tmp/nonexistent-shiritori-d-backup.json"))
        store.record_word("うみ", "海", "地理", 1)
        term = {"kana": "うみ", "kanji": "海", "subject": "地理"}
        self.assertIsNone(validate_bot_term(term, "う", store))


class FormatTests(unittest.TestCase):
    def test_judged(self):
        self.assertEqual(
            format_judged("算数", "数学", "う"),
            "## 算数\n科目：数学（理系）\n\n# 次は「う」から")

    def test_judged_with_n(self):
        text = format_judged("山", "地理", "さ", ended_with_n=True, prev_kana="さ")
        self.assertIn("## 山", text)
        self.assertIn("1つ前の「さ」から続けます", text)
        self.assertIn('# 次は「さ」から', text)

    def test_unknown_lists_multiple(self):
        text = format_unknown("さんすう", "算数", ["数学", "物理"])
        self.assertEqual(
            text, "❓ 科目がはっきりしません\n"
                  "「さんすう → 算数」の可能性：数学／物理")

    def test_duplicate(self):
        self.assertEqual(
            format_duplicate("12/10", "み"),
            "⚠️ その用語はすでに出ています（12/10）\n"
            "別の用語で頑張って！\n\n# 次は「み」から")

    def test_mismatch(self):
        self.assertEqual(
            format_mismatch("み"),
            "❌ 前の語の末尾と合いません\n前は「み」からです")

    def test_not_kana(self):
        self.assertEqual(format_not_kana(), "❌ ひらがなかカタカナで送ってください")

    def test_bot_term(self):
        text = format_bot_term("うみ", "海", "地理", "み")
        self.assertEqual(text, "## 海\n科目：地理（文系）\n\n# 次は「み」から")
        idle = format_bot_term("うみ", "海", "地理", "み", idle=True)
        self.assertEqual(idle, "## 海\n科目：地理（文系）\n\n# 次は「み」から")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test"
        self.tmp.mkdir(exist_ok=True)
        self.path = self.tmp / "state.json"
        self.backup = self.tmp / "state_backup.json"

    def tearDown(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def test_save_writes_main_and_backup(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "数学", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        self.assertTrue(self.path.exists())
        self.assertTrue(self.backup.exists())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         json.loads(self.backup.read_text(encoding="utf-8")))

    def test_duplicate_across_dates(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "数学", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        # 日付が変わっても重複。カタカナ表記でも同じ語とみなす
        self.assertTrue(store.is_duplicate("さんすう"))
        self.assertTrue(store.is_duplicate("サンスウ"))
        self.assertEqual(store.first_date("さんすう"), "12/10")
        self.assertFalse(store.is_duplicate("うみ"))

    def test_load_falls_back_to_backup(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "数学", 42)
        self.path.unlink()
        reloaded = ShiritoriStore(self.path, self.backup)
        self.assertTrue(reloaded.is_duplicate("さんすう"))

    def test_daily_summary_hook(self):
        store = ShiritoriStore(self.path, self.backup)
        store.set_field(42, "文系")
        store.record_word("さんすう", "算数", "数学", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        summary = store.daily_summary("2026-12-10")
        self.assertEqual(summary["42"]["field"], "文系")
        self.assertEqual(summary["42"]["subjects"], ["数学"])
        self.assertEqual(summary["42"]["terms"], ["さんすう"])


def fake_bot():
    return SimpleNamespace(config={}, user=SimpleNamespace(id=1))


def fake_message(content, author_id=42):
    author = SimpleNamespace(id=author_id, bot=False,
                             send=AsyncMock(return_value=None))
    channel = SimpleNamespace(id=1582034092491284511,
                              send=AsyncMock(return_value=None))
    return SimpleNamespace(
        content=content, author=author, channel=channel,
        guild=SimpleNamespace(id=100),
        add_reaction=AsyncMock(return_value=None),
        reply=AsyncMock(return_value=None))


class OnMessageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test2"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.cog = Shiritori(fake_bot(), store=store)
        self.cog._groq_json = AsyncMock(
            return_value={"kanji": "算数", "subject": "数学",
                          "subjects": ["数学"]})
        self.cog._request_bot_term = AsyncMock(return_value=None)
        self.cog._rng = __import__("random").Random(0)  # Bot参加は確率0寄りに

    def tearDown(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    async def test_accepted_answer(self):
        msg = fake_message("さんすう")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("✅")
        self.assertIn("## 算数", msg.reply.await_args.args[0])
        self.assertIn('# 次は「う」から', msg.reply.await_args.args[0])
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))

    async def test_not_kana_error(self):
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("❌")
        self.assertEqual(msg.reply.await_args.args[0], format_not_kana())

    async def test_mismatch_error(self):
        await self.cog.on_message(fake_message("さんすう"))
        msg = fake_message("かぜ")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("❌")
        self.assertIn("前の語の末尾と合いません", msg.reply.await_args.args[0])

    async def test_duplicate_error(self):
        await self.cog.on_message(fake_message("さんすう"))
        # 「う」から始まる語を入れてから、再度「さんすう」は末尾不一致になるため
        # 重複だけを確かめる: last_term をリセットしてから再送する
        self.cog.store.data["last_term"] = None
        msg = fake_message("さんすう")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("❌")
        self.assertIn("すでに出ています", msg.reply.await_args.args[0])

    async def test_unknown_subject_lists_candidates(self):
        self.cog._groq_json = AsyncMock(
            return_value={"kanji": "算数", "subject": "",
                          "subjects": ["数学", "物理"]})
        msg = fake_message("さんすう")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("✅")
        self.assertIn("数学／物理", msg.reply.await_args.args[0])

    async def test_survey_dm_on_first_answer(self):
        msg = fake_message("さんすう")
        await self.cog.on_message(msg)
        msg.author.send.assert_awaited_once()
        sent_text = msg.author.send.await_args.args[0]
        self.assertIn("文系・理系のどちらですか", sent_text)

    async def test_other_channel_ignored(self):
        msg = fake_message("さんすう")
        msg.channel.id = 123
        await self.cog.on_message(msg)
        msg.reply.assert_not_awaited()
        msg.add_reaction.assert_not_awaited()


def fake_relay(queue_get_return=None, enabled=True, enqueue_ok=True):
    """RelayBridgeのふりをするFake。queue.get の返りを差し替えられる。"""
    queue = SimpleNamespace(get=AsyncMock(return_value=queue_get_return))
    return SimpleNamespace(
        enabled=enabled,
        queue=queue,
        enqueue_task=AsyncMock(return_value=enqueue_ok),
        mark_fallback_done=AsyncMock(return_value=None))


def fake_channel():
    anchor = SimpleNamespace(id=777, delete=AsyncMock(return_value=None),
                             add_reaction=AsyncMock(return_value=None))
    channel = SimpleNamespace(
        id=1582034092491284511,
        send=AsyncMock(return_value=anchor),
        fetch_message=AsyncMock(return_value=None))
    channel._anchor = anchor
    return channel


class BotTurnRelayTests(unittest.IsolatedAsyncioTestCase):
    """Bot用語のリレー経路。GroqはBotの用語には使わない。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test3"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.relay = fake_relay()
        self.bot.get_cog = lambda name: self.relay if name == "RelayBridge" else None
        self.cog = Shiritori(self.bot, store=store)
        # Groqはユーザー回答の判定だけに使い、Botの用語には使わない
        self.cog._groq_json = AsyncMock(
            return_value={"kanji": "算数", "subject": "数学",
                          "subjects": ["数学"]})
        # 待ち受けのポーリングを速くする
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "BOT_TURN_POLL_SECONDS", 0.01)
        self._patch_poll.start()
        self._patch_timeout = unittest.mock.patch.object(
            shiritori_mod, "BOT_TURN_TIMEOUT_SECONDS", 0.05)
        self._patch_timeout.start()

    def tearDown(self):
        self._patch_poll.stop()
        self._patch_timeout.stop()
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    async def _await_bot_turn_task(self):
        task = self.cog._bot_turn_task
        self.assertIsNotNone(task)
        await task

    async def test_request_enqueues_relay_task(self):
        channel = fake_channel()
        await self.cog._request_bot_term(channel, "う", idle=False)
        channel.send.assert_awaited_once()
        self.relay.enqueue_task.assert_awaited_once()
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[0], channel._anchor)
        self.assertEqual(args[1], BOT_TURN_KIND)
        self.assertIn("「う」から始まる", args[2])
        self.assertTrue(self.cog._bot_turn_pending)
        # Groqは呼ばれていない
        self.cog._groq_json.assert_not_awaited()
        await self._await_bot_turn_task()
        self.assertFalse(self.cog._bot_turn_pending)

    async def test_reply_accepted_and_raw_reply_deleted(self):
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888,
            content='{"kana": "うみ", "kanji": "海", "subject": "地理"}',
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_term(channel, "う", idle=False)
        await self._await_bot_turn_task()
        raw.delete.assert_awaited_once()
        channel._anchor.delete.assert_awaited_once()
        # 整えたBotの用語だけが投稿され、重複チェックにも記録される
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertTrue(any("## 海\n科目：地理（文系）" in s for s in sent))
        # Botの投稿にも ✅ が付く
        channel._anchor.add_reaction.assert_awaited_once_with("✅")
        self.assertTrue(self.cog.store.is_duplicate("うみ"))
        self.cog._groq_json.assert_not_awaited()

    async def test_invalid_reply_stays_silent(self):
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888,
            content='{"kana": "かぜ", "kanji": "風", "subject": "理科"}',
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_term(channel, "う", idle=False)
        await self._await_bot_turn_task()
        raw.delete.assert_awaited_once()
        # 用語の投稿は目印以外になく、記録もされない
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertFalse(any("ぼくの番" in s or "30分止まった" in s for s in sent))
        self.assertFalse(self.cog.store.is_duplicate("かぜ"))

    async def test_silent_reply_stays_silent(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": True})
        await self.cog._request_bot_term(channel, "う", idle=False)
        await self._await_bot_turn_task()
        channel._anchor.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertFalse(any("ぼくの番" in s for s in sent))
        self.relay.mark_fallback_done.assert_not_awaited()

    async def test_timeout_stays_silent_and_blocks_late_reply(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog._request_bot_term(channel, "う", idle=True)
        await self._await_bot_turn_task()
        self.relay.mark_fallback_done.assert_awaited_once_with(777)
        channel._anchor.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertFalse(any("30分止まったので、ぼくが出します\n" in s for s in sent))
        self.cog._groq_json.assert_not_awaited()

    async def test_relay_disabled_stays_silent(self):
        self.relay.enabled = False
        channel = fake_channel()
        await self.cog._request_bot_term(channel, "う", idle=False)
        channel.send.assert_not_awaited()
        self.relay.enqueue_task.assert_not_awaited()
        self.assertFalse(self.cog._bot_turn_pending)

    async def test_enqueue_failure_stays_silent(self):
        self.relay.enqueue_task = AsyncMock(return_value=False)
        channel = fake_channel()
        await self.cog._request_bot_term(channel, "う", idle=False)
        channel._anchor.delete.assert_awaited_once()
        self.assertFalse(self.cog._bot_turn_pending)
        self.assertIsNone(self.cog._bot_turn_task)

    async def test_second_request_while_pending_is_ignored(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog._request_bot_term(channel, "う", idle=False)
        await self.cog._request_bot_term(channel, "う", idle=False)
        self.assertEqual(self.relay.enqueue_task.await_count, 1)
        await self._await_bot_turn_task()


if __name__ == "__main__":
    unittest.main()
