"""英語限定ディベートバトル（cogs/debate.py）の単体テスト。"""
import asyncio
import json
import random
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cogs import affinity as affinity_module
from cogs.affinity import Affinity
from cogs.debate import (
    BOT_ANSWER_ANCHOR_TEXT, BOT_ANSWER_KIND, CONTEXT_MESSAGES,
    JAPANESE_RATIO_THRESHOLD, MAX_MESSAGE_CHARS, SCORING_POINT_NAMES,
    SECTION_MAX_COUNT, SECTION_MIN_COUNT, Debate, DebateStore,
    build_bot_answer_task_content, build_score_task_content,
    format_accept_reply, format_score_entry, format_section_end_notice,
    format_section_scores,
    format_totals, japanese_ratio, parse_score_reply, random_section_count,
    reaction_for, split_message, validate_answer,
)

JST = ZoneInfo("Asia/Tokyo")


class JapaneseRatioTests(unittest.TestCase):
    def test_pure_english(self):
        self.assertEqual(japanese_ratio("I think uniforms should be abolished."), 0.0)

    def test_pure_japanese(self):
        self.assertEqual(japanese_ratio("これは日本語です"), 1.0)

    def test_mixed(self):
        self.assertAlmostEqual(japanese_ratio("abあ"), 1 / 3)

    def test_empty(self):
        self.assertEqual(japanese_ratio(""), 0.0)
        self.assertEqual(japanese_ratio("   "), 0.0)

    def test_threshold_boundary(self):
        # 日本語が3割ちょうどなら無効（>= 0.3）になる側
        text = "abcdefg" + "あああ"  # 3/10 = 0.3
        self.assertGreaterEqual(japanese_ratio(text), JAPANESE_RATIO_THRESHOLD)
        text = "abcdefgh" + "あ"  # 1/9 < 0.3
        self.assertLess(japanese_ratio(text), JAPANESE_RATIO_THRESHOLD)


class ValidateAnswerTests(unittest.TestCase):
    def test_valid_english(self):
        self.assertIsNone(validate_answer(
            "I think school uniforms should be abolished.", is_reply=False))

    def test_reply(self):
        self.assertEqual(validate_answer("I agree with you.", is_reply=True),
                         "reply")

    def test_hyphen_half_width(self):
        self.assertEqual(validate_answer("well-known fact", is_reply=False),
                         "hyphen")

    def test_hyphen_full_width(self):
        self.assertEqual(validate_answer("よくある－話です", is_reply=False),
                         "hyphen")

    def test_japanese_heavy(self):
        self.assertEqual(validate_answer("これは日本語の発言です", is_reply=False),
                         "japanese")

    def test_empty(self):
        self.assertEqual(validate_answer("", is_reply=False), "empty")
        self.assertEqual(validate_answer("   ", is_reply=False), "empty")

    def test_little_japanese_ok(self):
        # 日本語が少し混ざる程度（3割未満）なら有効
        self.assertIsNone(validate_answer(
            "I think this is good すごい idea for everyone.", is_reply=False))


class ReactionForTests(unittest.TestCase):
    def test_reply_and_hyphen_have_no_reaction(self):
        self.assertIsNone(reaction_for("reply"))
        self.assertIsNone(reaction_for("hyphen"))

    def test_japanese_and_empty_get_cross(self):
        self.assertEqual(reaction_for("japanese"), "❌")
        self.assertEqual(reaction_for("empty"), "❌")

    def test_valid_has_no_reaction(self):
        self.assertIsNone(reaction_for(None))


class AcceptReplyTests(unittest.TestCase):
    def test_no_count_when_many_remain(self):
        text = format_accept_reply(1, 5)
        self.assertTrue(text.startswith("✅セクション1\n"))
        self.assertNotIn("残り", text)
        self.assertIn("-# 採点はセクション終了後送られます", text)

    def test_count_shown_when_two_remain(self):
        self.assertIn("（残り2回）", format_accept_reply(2, 2))

    def test_count_shown_when_one_remains(self):
        self.assertIn("（残り1回）", format_accept_reply(2, 1))

    def test_no_count_when_zero_remain(self):
        self.assertNotIn("残り", format_accept_reply(2, 0))


class SectionEndNoticeTests(unittest.TestCase):
    def test_notice_text(self):
        self.assertEqual(format_section_end_notice(1),
                         "# セクション1終了　採点中")
        self.assertEqual(format_section_end_notice(3),
                         "# セクション3終了　採点中")


class RandomSectionCountTests(unittest.TestCase):
    def test_within_range(self):
        rng = random.Random(0)
        for _ in range(200):
            count = random_section_count(rng)
            self.assertGreaterEqual(count, SECTION_MIN_COUNT)
            self.assertLessEqual(count, SECTION_MAX_COUNT)

    def test_uses_constants(self):
        self.assertEqual((SECTION_MIN_COUNT, SECTION_MAX_COUNT), (5, 8))


class ParseScoreReplyTests(unittest.TestCase):
    def test_valid_dict(self):
        parsed = parse_score_reply({
            "stance": "pro", "delta": 3,
            "applied": [{"name": "文法・スペルが正しい", "points": 1},
                        {"name": "具体例や根拠がある", "points": 2}],
            "comment": "良い発言"})
        self.assertEqual(parsed, {
            "stance": "pro", "delta": 3,
            "applied": [{"name": "文法・スペルが正しい", "points": 1},
                        {"name": "具体例や根拠がある", "points": 2}],
            "comment": "良い発言", "correction": ""})

    def test_applied_plain_string_becomes_points_none(self):
        parsed = parse_score_reply({
            "stance": "pro", "delta": 1,
            "applied": ["文法・スペルが正しい", 123,
                        {"name": "具体例や根拠がある", "points": "2"}]})
        self.assertEqual(parsed["applied"], [
            {"name": "文法・スペルが正しい", "points": None},
            {"name": "具体例や根拠がある", "points": None}])

    def test_correction_kept(self):
        parsed = parse_score_reply({
            "stance": "pro", "delta": 10,
            "applied": [], "comment": "",
            "correction": "~~I is~~ I am a student."})
        self.assertEqual(parsed["correction"], "~~I is~~ I am a student.")
        parsed = parse_score_reply({"stance": "pro", "delta": 0,
                                    "correction": 123})
        self.assertEqual(parsed["correction"], "")

    def test_valid_json_string(self):
        parsed = parse_score_reply(
            '{"stance": "con", "delta": -3, "applied": [], "comment": ""}')
        self.assertEqual(parsed["stance"], "con")
        self.assertEqual(parsed["delta"], -3)

    def test_invalid_json(self):
        self.assertIsNone(parse_score_reply("{not json"))

    def test_delta_missing(self):
        self.assertIsNone(parse_score_reply({"stance": "pro"}))

    def test_delta_not_int(self):
        self.assertIsNone(parse_score_reply({"stance": "pro", "delta": "12"}))
        self.assertIsNone(parse_score_reply({"stance": "pro", "delta": True}))
        self.assertIsNone(parse_score_reply({"stance": "pro", "delta": 1.5}))

    def test_bad_stance_becomes_unknown(self):
        parsed = parse_score_reply({"stance": "yes", "delta": 5})
        self.assertEqual(parsed["stance"], "unknown")

    def test_applied_and_comment_defaults(self):
        parsed = parse_score_reply({"stance": "pro", "delta": 0})
        self.assertEqual(parsed["applied"], [])
        self.assertEqual(parsed["comment"], "")

    def test_zero_delta_is_valid(self):
        parsed = parse_score_reply({"stance": "neutral", "delta": 0})
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["delta"], 0)


class FormatScoreEntryTests(unittest.TestCase):
    def test_pro_positive(self):
        text = format_score_entry({
            "user_id": 111,
            "content": "I think uniforms are expensive for families.",
            "score": {"stance": "pro", "delta": 3,
                      "applied": [{"name": "文法・スペルが正しい", "points": 1},
                                  {"name": "具体例や根拠がある", "points": 1},
                                  {"name": "立場が明確である", "points": 1}],
                      "comment": "具体例があって分かりやすい",
                      "correction": ""}})
        lines = text.split("\n")
        self.assertEqual(lines[0], "**🔵 <@111> : 賛成**")
        self.assertEqual(lines[1], "文法・スペルが正しい+1")
        self.assertEqual(lines[2], "具体例や根拠がある+1")
        self.assertEqual(lines[3], "立場が明確である+1")
        self.assertEqual(lines[4], "")
        self.assertEqual(lines[5], "添削:")
        self.assertEqual(
            lines[6],
            "「I think uniforms are expensive for families.」")
        self.assertEqual(lines[7], "")
        self.assertEqual(lines[8], "一言: 具体例があって分かりやすい")
        self.assertEqual(lines[9], "## 採点結果: +3好感度")

    def test_con_negative_with_correction(self):
        text = format_score_entry({
            "user_id": 222, "content": "I is agree because uniforms is expensive.",
            "score": {"stance": "con", "delta": -2,
                      "applied": [{"name": "文法・スペルミスが多い", "points": -1},
                                  {"name": "内容が薄い・主張がない", "points": -1}],
                      "comment": "",
                      "correction": "~~I is agree because uniforms is~~ I agree because uniforms are expensive."}})
        lines = text.split("\n")
        self.assertEqual(lines[0], "**🔴 <@222> : 反対**")
        self.assertEqual(lines[1], "文法・スペルミスが多い-1")
        self.assertEqual(lines[2], "内容が薄い・主張がない-1")
        self.assertIn("添削:", lines)
        self.assertIn("~~I is agree because uniforms is~~", text)
        self.assertNotIn("一言:", text)
        self.assertEqual(lines[-1], "## 採点結果: -2好感度")

    def test_neutral_and_unknown(self):
        text = format_score_entry({
            "user_id": 333, "content": "Maybe both sides have a point.",
            "score": {"stance": "neutral", "delta": 0,
                      "applied": [], "comment": "", "correction": ""}})
        lines = text.split("\n")
        self.assertEqual(lines[0], "**🟢 <@333> : 中立**")
        self.assertEqual(lines[1], "採点なし")
        self.assertEqual(lines[-1], "## 採点結果: +0好感度")
        text = format_score_entry({"user_id": 444, "content": "Hello.",
                                   "score": None})
        lines = text.split("\n")
        self.assertEqual(lines[0], "**❓ <@444> : 不明**")
        self.assertEqual(lines[1], "採点なし")
        self.assertIn("「Hello.」", text)

    def test_unknown_point_name_shown_without_value(self):
        text = format_score_entry({
            "user_id": 111, "content": "Hi.",
            "score": {"stance": "pro", "delta": 0,
                      "applied": ["知らないポイント"], "comment": "",
                      "correction": ""}})
        self.assertIn("知らないポイント", text)
        text = format_score_entry({
            "user_id": 111, "content": "Hi.",
            "score": {"stance": "pro", "delta": 0,
                      "applied": [{"name": "知らないポイント", "points": None}],
                      "comment": "", "correction": ""}})
        self.assertIn("知らないポイント", text)


class SplitMessageTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(split_message("hello"), ["hello"])

    def test_long_text_is_split_by_lines(self):
        text = "\n".join(["a" * 10] * 10)
        chunks = split_message(text, limit=25)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 25)

    def test_default_limit_is_2000(self):
        self.assertEqual(MAX_MESSAGE_CHARS, 2000)


class FormatSectionScoresTests(unittest.TestCase):
    def test_header_and_entries(self):
        entries = [
            {"user_id": 111, "content": "I agree.",
             "score": {"stance": "pro", "delta": 5,
                       "applied": ["文法・スペルが正しい"], "comment": ""}},
            {"user_id": 222, "content": "I disagree.",
             "score": {"stance": "con", "delta": -3,
                       "applied": ["テーマと関係がない"], "comment": ""}},
        ]
        chunks = format_section_scores("Should uniforms be abolished?", 1, entries)
        # 見出し1件＋発言1件ごとに1メッセージ。
        self.assertEqual(len(chunks), 3)
        self.assertIn("## セクション1の採点", chunks[0])
        self.assertIn("<@111>", chunks[1])
        self.assertNotIn("<@222>", chunks[1])
        self.assertIn("<@222>", chunks[2])
        for chunk in chunks:
            self.assertLessEqual(len(chunk), MAX_MESSAGE_CHARS)


class FormatTotalsTests(unittest.TestCase):
    def test_sorted_by_delta_desc(self):
        text = format_totals({"111": 5, "222": 20, "333": -3})
        lines = text.split("\n")
        self.assertEqual(lines[0], "🏁 ディベート終了！合計好感度増減")
        self.assertEqual(lines[1], "<@222> +20")
        self.assertEqual(lines[2], "<@111> +5")
        self.assertEqual(lines[3], "<@333> -3")

    def test_empty(self):
        self.assertIn("ありませんでした", format_totals({}))


class ScoringPointsTests(unittest.TestCase):
    def test_all_spec_points_present(self):
        names = list(SCORING_POINT_NAMES)
        self.assertEqual(len(names), 25)
        for expected in ("文法・スペルが正しい", "立場が明確である",
                         "会話の流れに沿っている", "感情的・攻撃的な表現がある",
                         "議論を促す質問を投げかけている"):
            self.assertIn(expected, names)


class BuildScoreTaskContentTests(unittest.TestCase):
    def test_contains_theme_message_and_points(self):
        content = build_score_task_content(
            "Should uniforms be abolished?",
            "I think uniforms are expensive.", "Taro",
            [("Hanako", "I agree with uniforms.")],
            ["Uniforms cost a lot."])
        self.assertIn("Should uniforms be abolished?", content)
        self.assertIn("I think uniforms are expensive.", content)
        self.assertIn("Hanako: I agree with uniforms.", content)
        self.assertIn("Uniforms cost a lot.", content)
        self.assertIn("- 文法・スペルが正しい", content)
        self.assertNotIn("文法・スペルが正しい +", content)

    def test_no_context_sections_when_empty(self):
        content = build_score_task_content(
            "Theme?", "Hello.", "Taro", [], [])
        self.assertNotIn("直前の発言", content)
        self.assertNotIn("これまでの発言", content)


class DebateStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.path = Path(self.tmp.name) / "debate_state.json"
        self.backup = Path(self.tmp.name) / "debate_state_backup.json"
        self.store = DebateStore(self.path, self.backup)

    def tearDown(self):
        self.tmp.cleanup()

    def test_start_and_record(self):
        battle = self.store.start_battle("Theme?", 2, 777, 1, target=5)
        self.assertEqual(battle["section_no"], 1)
        self.assertEqual(battle["section_target"], 5)
        count, target = self.store.record_answer(1001, 111, "Hello.")
        self.assertEqual((count, target), (1, 5))
        self.assertFalse(self.store.current()["awaiting_scores"])

    def test_reaching_target_sets_awaiting_scores(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=2)
        self.store.record_answer(1001, 111, "One.")
        self.assertFalse(self.store.current()["awaiting_scores"])
        self.store.record_answer(1002, 222, "Two.")
        self.assertTrue(self.store.current()["awaiting_scores"])

    def test_set_score_and_all_scored(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=2)
        self.store.record_answer(1001, 111, "One.")
        self.store.record_answer(1002, 222, "Two.")
        self.assertFalse(self.store.all_scored())
        score = {"stance": "pro", "delta": 5, "applied": [], "comment": ""}
        self.assertTrue(self.store.set_score(1001, score))
        self.assertFalse(self.store.all_scored())
        self.assertTrue(self.store.set_score(1002, score))
        self.assertTrue(self.store.all_scored())
        self.assertFalse(self.store.set_score(9999, score))

    def test_next_section_resets(self):
        self.store.start_battle("Theme?", 2, 777, 1, target=2)
        self.store.record_answer(1001, 111, "One.")
        self.store.record_answer(1002, 222, "Two.")
        self.store.next_section(target=6)
        battle = self.store.current()
        self.assertEqual(battle["section_no"], 2)
        self.assertEqual(battle["section_target"], 6)
        self.assertEqual(battle["section_count"], 0)
        self.assertEqual(battle["entries"], [])
        self.assertFalse(battle["awaiting_scores"])

    def test_queue_is_fifo(self):
        self.store.queue_battle("Theme A", 1, 1)
        self.store.queue_battle("Theme B", 2, 2)
        first = self.store.pop_queue()
        self.assertEqual(first["theme"], "Theme A")
        second = self.store.pop_queue()
        self.assertEqual(second["theme"], "Theme B")
        self.assertIsNone(self.store.pop_queue())

    def test_totals_accumulate(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        self.store.add_total(111, 5)
        self.store.add_total(111, -2)
        self.store.add_total(222, 10)
        self.assertEqual(self.store.current()["totals"], {"111": 3, "222": 10})

    def test_save_load_roundtrip_and_backup(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        self.store.record_answer(1001, 111, "Hello.")
        self.assertTrue(self.backup.exists())
        loaded = DebateStore(self.path, self.backup)
        self.assertEqual(loaded.current()["theme"], "Theme?")
        self.assertEqual(len(loaded.current()["entries"]), 1)

    def test_end_battle(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        self.store.end_battle()
        self.assertIsNone(self.store.current())


class AdjustByDebateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "affinity.db")
        patcher = patch.object(affinity_module, "DB_PATH", db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cog = Affinity(SimpleNamespace())
        self.addCleanup(self.cog.db.close)
        self.addCleanup(self.tmp.cleanup)
        self.now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)

    def test_no_upper_limit(self):
        # adjust_by_relay の±200制限はこの経路にはない
        before, after = self.cog.adjust_by_debate(42, 500, "ディベートの採点", self.now)
        self.assertEqual((before, after), (0, 500))
        before, after = self.cog.adjust_by_debate(42, -300, "ディベートの採点", self.now)
        self.assertEqual((before, after), (500, 200))

    def test_zero_is_noop(self):
        self.assertIsNone(self.cog.adjust_by_debate(42, 0, "理由", self.now))
        row = self.cog.db.execute(
            "SELECT COUNT(*) AS n FROM affinity_log").fetchone()
        self.assertEqual(row["n"], 0)

    def test_records_history_as_debate(self):
        self.cog.adjust_by_debate(42, 12, "ディベートの採点", self.now)
        rows = self.cog.db.execute(
            "SELECT delta, reason, note FROM affinity_log").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["delta"], 12)
        self.assertEqual(rows[0]["reason"], "debate")
        self.assertEqual(json.loads(rows[0]["note"])["source"], "debate")

    def test_reason_too_long(self):
        with self.assertRaises(ValueError):
            self.cog.adjust_by_debate(42, 5, "あ" * 201, self.now)


class DebateCogConfigTests(unittest.TestCase):
    def _make_cog(self, config):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = DebateStore(Path(tmp.name) / "s.json",
                            Path(tmp.name) / "s_backup.json")
        bot = SimpleNamespace(config=config, get_cog=lambda name: None,
                              get_channel=lambda cid: None)
        return Debate(bot, store=store)

    def test_channel_id_from_config(self):
        cog = self._make_cog({"DEBATE_CHANNEL_ID": "123"})
        self.assertEqual(cog.channel_id, 123)

    def test_channel_id_missing_is_default(self):
        cog = self._make_cog({})
        self.assertEqual(cog.channel_id, 1582992330380541983)

    def test_channel_id_invalid_is_default(self):
        cog = self._make_cog({"DEBATE_CHANNEL_ID": "abc"})
        self.assertEqual(cog.channel_id, 1582992330380541983)


class HandleMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = DebateStore(Path(self.tmp.name) / "s.json",
                                 Path(self.tmp.name) / "s_backup.json")
        self.channel = SimpleNamespace(
            id=777, guild=SimpleNamespace(get_member=lambda uid: None),
            send=AsyncMock())
        self.bot = SimpleNamespace(
            config={"DEBATE_CHANNEL_ID": "777"},
            get_cog=lambda name: None,
            get_channel=lambda cid: self.channel)
        self.cog = Debate(self.bot, store=self.store)
        self.addAsyncCleanup(self._cancel_tasks)

    async def _cancel_tasks(self):
        tasks = [t for t in list(self.cog._score_tasks)
                 if not t.done()]
        if self.cog._section_task is not None:
            tasks.append(self.cog._section_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _message(self, content, *, user_id=111, message_id=1001,
                 is_reply=False, is_bot=False):
        message = SimpleNamespace(
            guild=SimpleNamespace(), channel=self.channel,
            author=SimpleNamespace(id=user_id, bot=is_bot),
            content=content, id=message_id,
            reference=SimpleNamespace() if is_reply else None,
            add_reaction=AsyncMock(), reply=AsyncMock())
        return message

    async def test_valid_answer_gets_check_and_reply(self):
        self.store.start_battle("Should uniforms be abolished?", 1, 777, 1,
                                target=5)
        message = self._message("I think uniforms should be abolished "
                                "because they are expensive.")
        await self.cog._handle_message(message)
        message.add_reaction.assert_awaited_once_with("✅")
        reply_text = message.reply.await_args.args[0]
        self.assertTrue(reply_text.startswith("✅セクション1\n"))
        self.assertNotIn("残り", reply_text)
        self.assertEqual(self.store.current()["section_count"], 1)

    async def test_remaining_shown_when_two_and_one_left(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=3)
        first = self._message("First valid answer here.", message_id=1001)
        await self.cog._handle_message(first)
        reply_text = first.reply.await_args.args[0]
        self.assertIn("（残り2回）", reply_text)
        second = self._message("Second valid answer here.", message_id=1002)
        await self.cog._handle_message(second)
        reply_text = second.reply.await_args.args[0]
        self.assertIn("（残り1回）", reply_text)

    async def test_hyphen_is_silently_ignored(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("well-known fact here", message_id=1001)
        await self.cog._handle_message(message)
        message.add_reaction.assert_not_called()
        message.reply.assert_not_called()
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_reply_is_silently_ignored(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("I agree with you.", message_id=1001,
                                is_reply=True)
        await self.cog._handle_message(message)
        message.add_reaction.assert_not_called()
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_japanese_heavy_gets_cross(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("これは日本語の発言です", message_id=1001)
        await self.cog._handle_message(message)
        message.add_reaction.assert_awaited_once_with("❌")
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_empty_gets_cross(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("", message_id=1001)
        await self.cog._handle_message(message)
        message.add_reaction.assert_awaited_once_with("❌")
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_bot_messages_ignored(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("Bot message.", message_id=1001, is_bot=True)
        await self.cog._handle_message(message)
        message.add_reaction.assert_not_called()
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_gap_after_section_end_gets_cross(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=1)
        first = self._message("Only answer in this section.", message_id=1001)
        await self.cog._handle_message(first)
        self.assertTrue(self.store.current()["awaiting_scores"])
        second = self._message("Too late answer here.", message_id=1002)
        await self.cog._handle_message(second)
        second.add_reaction.assert_awaited_once_with("❌")
        self.assertEqual(self.store.current()["section_count"], 1)

    async def test_section_end_posts_scoring_notice(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=1)
        message = self._message("Only answer in this section.",
                                message_id=1001)
        await self.cog._handle_message(message)
        self.assertTrue(self.store.current()["awaiting_scores"])
        # セクション終了タスクが採点結果を待たずに通知を出す。
        for _ in range(10):
            await asyncio.sleep(0)
            if self.channel.send.await_count:
                break
        self.channel.send.assert_awaited_once_with(
            "# セクション1終了　採点中")

    async def test_no_battle_is_ignored(self):
        message = self._message("Hello there.", message_id=1001)
        await self.cog._handle_message(message)
        message.add_reaction.assert_not_called()

    async def test_score_context(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        self.store.record_answer(1001, 111, "First from user 111.")
        self.store.record_answer(1002, 222, "Reply from user 222.")
        self.store.record_answer(1003, 111, "Second from user 111.")
        entry = {"message_id": 1004, "user_id": 111, "content": "Third."}
        prev, own = self.cog._score_context(entry)
        self.assertEqual(len(prev), CONTEXT_MESSAGES)
        self.assertEqual([c for _, c in prev],
                         ["First from user 111.", "Reply from user 222.",
                          "Second from user 111."])
        self.assertEqual(own, ["First from user 111.",
                               "Second from user 111."])

    async def test_marked_bot_answer_is_accepted_like_user(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        message = self._message("School uniforms are expensive.",
                                message_id=2001, user_id=999, is_bot=True)
        self.cog._bot_answer_ids.add(2001)
        await self.cog._handle_message(message)
        message.add_reaction.assert_awaited_once_with("✅")
        self.assertEqual(self.store.current()["section_count"], 1)

    def _interaction(self, user_id=1, is_admin=False):
        return SimpleNamespace(
            user=SimpleNamespace(
                id=user_id,
                guild_permissions=SimpleNamespace(administrator=is_admin)),
            response=SimpleNamespace(send_message=AsyncMock()))

    async def test_say_posts_bot_answer(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        sent = self._message("School uniforms are expensive.",
                             message_id=2001, user_id=999, is_bot=True)
        self.channel.send.return_value = sent
        interaction = self._interaction(user_id=1)
        await self.cog.debate_say.callback(
            self.cog, interaction, "School uniforms are expensive.")
        self.channel.send.assert_awaited_once_with(
            "School uniforms are expensive.")
        self.assertEqual(self.store.current()["section_count"], 1)
        sent.add_reaction.assert_awaited_once_with("✅")

    async def test_say_rejects_invalid_text(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        interaction = self._interaction(user_id=1)
        await self.cog.debate_say.callback(
            self.cog, interaction, "これは日本語の発言です")
        self.channel.send.assert_not_called()
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_say_rejects_non_starter(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        interaction = self._interaction(user_id=222)
        await self.cog.debate_say.callback(
            self.cog, interaction, "School uniforms are expensive.")
        self.channel.send.assert_not_called()

    async def test_bot_entry_gets_scored_but_no_affinity(self):
        battle = self.store.start_battle("Theme?", 1, 777, 1, target=2)
        self.store.record_answer(1001, 111, "I think uniforms are expensive.")
        self.store.record_answer(2001, 999, "School uniforms are expensive.")
        self.assertTrue(self.store.current()["awaiting_scores"])
        self.store.set_score(1001, {
            "stance": "pro", "delta": 3,
            "applied": [{"name": "文法・スペルが正しい", "points": 1}],
            "comment": "", "correction": ""})
        self.store.set_score(2001, {
            "stance": "pro", "delta": 2,
            "applied": [{"name": "具体例や根拠がある", "points": 2}],
            "comment": "", "correction": ""})
        affinity = SimpleNamespace(adjust_by_debate=Mock())
        self.bot.get_cog = lambda name: affinity if name == "Affinity" else None
        self.bot.user = SimpleNamespace(id=999)
        await self.cog._post_section_results(self.channel, battle["run_id"])
        affinity.adjust_by_debate.assert_called_once()
        args = affinity.adjust_by_debate.call_args.args
        self.assertEqual(args[0], 111)
        self.assertEqual(args[1], 3)
        totals = [c.args[0] for c in self.channel.send.call_args_list
                  if c.args[0].startswith("🏁")]
        self.assertEqual(len(totals), 1)
        self.assertIn("<@111>", totals[0])
        self.assertNotIn("<@999>", totals[0])


class BotAnswerTests(unittest.IsolatedAsyncioTestCase):
    """知人Muse経由のBot回答（kind: debate_bot_answer）。"""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = DebateStore(Path(self.tmp.name) / "s.json",
                                 Path(self.tmp.name) / "s_backup.json")
        self.channel = SimpleNamespace(
            id=777, guild=SimpleNamespace(get_member=lambda uid: None),
            send=AsyncMock(), fetch_message=AsyncMock(return_value=None))
        self.relay = SimpleNamespace(
            enabled=True,
            queue=SimpleNamespace(get=AsyncMock(return_value=None)),
            enqueue_task=AsyncMock(return_value=True),
            mark_fallback_done=AsyncMock(return_value=None))
        self.bot = SimpleNamespace(
            config={"DEBATE_CHANNEL_ID": "777"},
            get_cog=lambda name: self.relay if name == "RelayBridge" else None,
            get_channel=lambda cid: self.channel)
        self.cog = Debate(self.bot, store=self.store)
        self.addAsyncCleanup(self._cancel_tasks)
        self._patch_poll = patch(
            "cogs.debate.BOT_ANSWER_POLL_SECONDS", 0.01)
        self._patch_poll.start()
        self.addCleanup(self._patch_poll.stop)
        self._anchors = []
        self._sent = []

    async def _cancel_tasks(self):
        tasks = [t for t in list(self.cog._score_tasks) if not t.done()]
        if self.cog._section_task is not None:
            tasks.append(self.cog._section_task)
        if self.cog._bot_answer_task is not None:
            tasks.append(self.cog._bot_answer_task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _queue_get_once(self, item):
        calls = {"n": 0}

        async def fake_get(event_id):
            calls["n"] += 1
            if calls["n"] == 1:
                return item
            return None

        return fake_get

    def _send_side_effect(self, text):
        if text == BOT_ANSWER_ANCHOR_TEXT:
            anchor = SimpleNamespace(id=777,
                                     delete=AsyncMock(return_value=None))
            self._anchors.append(anchor)
            return anchor
        sent = SimpleNamespace(
            guild=SimpleNamespace(), channel=self.channel,
            author=SimpleNamespace(id=999, bot=True),
            content=text, id=2001 + len(self._sent),
            reference=None,
            add_reaction=AsyncMock(), reply=AsyncMock())
        self._sent.append(sent)
        return sent

    def test_bot_answer_task_content(self):
        content = build_bot_answer_task_content("Should uniforms be abolished?")
        self.assertIn("Should uniforms be abolished?", content)
        self.assertIn("「回答して」", content)

    async def test_request_enqueues_bot_answer_task(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        anchor = SimpleNamespace(id=777, delete=AsyncMock(return_value=None))
        self.channel.send.return_value = anchor
        await self.cog._request_bot_answer(self.channel)
        self.channel.send.assert_awaited_once_with(BOT_ANSWER_ANCHOR_TEXT)
        self.relay.enqueue_task.assert_awaited_once()
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[0], anchor)
        self.assertEqual(args[1], BOT_ANSWER_KIND)
        self.assertIn("Theme?", args[2])
        self.assertTrue(self.cog._bot_answer_pending)
        self.assertIsNotNone(self.cog._bot_answer_task)

    async def test_reply_is_reposted_as_bot_answer(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        raw = SimpleNamespace(id=888,
                              content="School uniforms are expensive.",
                              delete=AsyncMock(return_value=None))
        self.channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = self._queue_get_once({
            "state": "done", "silent": False, "result_message_id": "888"})
        self.channel.send.side_effect = self._send_side_effect
        await self.cog._request_bot_answer(self.channel)
        first_task = self.cog._bot_answer_task
        self.assertIsNotNone(first_task)
        await first_task
        raw.delete.assert_awaited_once()
        self.assertEqual(len(self._anchors), 2)
        self._anchors[0].delete.assert_awaited_once()
        self.assertEqual(len(self._sent), 1)
        self.assertEqual(self._sent[0].content,
                         "School uniforms are expensive.")
        self.assertEqual(self.store.current()["section_count"], 1)
        self._sent[0].add_reaction.assert_awaited_once_with("✅")
        # Bot回答の依頼がもう1件出ている（採点タスクとは別）
        bot_answer_calls = [
            c for c in self.relay.enqueue_task.await_args_list
            if c.args[1] == BOT_ANSWER_KIND]
        self.assertEqual(len(bot_answer_calls), 2)

    async def test_silent_reply_reenqueues(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        self.relay.queue.get = self._queue_get_once({
            "state": "done", "silent": True})
        anchor = SimpleNamespace(id=777, delete=AsyncMock(return_value=None))
        self.channel.send.return_value = anchor
        await self.cog._request_bot_answer(self.channel)
        first_task = self.cog._bot_answer_task
        await first_task
        anchor.delete.assert_awaited_once()
        self.assertEqual(self.relay.enqueue_task.await_count, 2)
        self.assertEqual(self.store.current()["section_count"], 0)

    async def test_battle_end_deletes_anchor(self):
        self.store.start_battle("Theme?", 1, 777, 1, target=5)
        anchor = SimpleNamespace(id=777, delete=AsyncMock(return_value=None))
        self.channel.send.return_value = anchor
        await self.cog._request_bot_answer(self.channel)
        first_task = self.cog._bot_answer_task
        self.store.end_battle()
        await first_task
        anchor.delete.assert_awaited_once()
        self.relay.mark_fallback_done.assert_awaited_once_with(777)
        self.assertFalse(self.cog._bot_answer_pending)


if __name__ == "__main__":
    unittest.main()
