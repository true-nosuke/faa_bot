"""ranktime（指定時刻の早押しランキング）の単体テスト。"""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cogs.ranktime import (JST, collect_entries, format_ranking, parse_target,
                           split_text)

TARGET = datetime(2027, 1, 1, 0, 0, 0, tzinfo=JST)


def at(hour, minute, second, ms=0, year=2027, month=1, day=1):
    return datetime(year, month, day, hour, minute, second, ms * 1000, tzinfo=JST)


def fake_author(uid, mention, bot=False, name=""):
    return SimpleNamespace(id=uid, mention=mention, bot=bot, name=name)


def fake_message(author, created_at, content="あけおめ"):
    return SimpleNamespace(author=author, created_at=created_at, content=content)


class ParseTargetTests(unittest.TestCase):
    def test_hyphen_no_seconds(self):
        self.assertEqual(parse_target("2027-01-01 00:00"), TARGET)

    def test_slash_with_seconds(self):
        self.assertEqual(parse_target("2027/1/1 0:00:00"), TARGET)

    def test_hyphen_with_seconds(self):
        self.assertEqual(
            parse_target("2027-01-01 00:00:30"),
            datetime(2027, 1, 1, 0, 0, 30, tzinfo=JST))

    def test_invalid(self):
        for bad in ["", "2027-01-01", "2027-02-30 00:00", "2027-13-01 00:00",
                    "2027-01-01 25:00", "あけおめ", "2027/01/01"]:
            self.assertIsNone(parse_target(bad), bad)


class CollectEntriesTests(unittest.TestCase):
    def test_first_ranked_only_per_user(self):
        a = fake_author(1, "@A")
        msgs = [
            fake_message(a, at(0, 0, 1, 100), "1通目"),
            fake_message(a, at(0, 0, 2, 200), "2通目"),
        ]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "ranked")
        self.assertEqual(entries[0][3], "1通目")

    def test_flying_keeps_closest_to_target(self):
        a = fake_author(1, "@A")
        msgs = [
            fake_message(a, at(23, 59, 58, 100, year=2026, month=12, day=31), "1通目"),
            fake_message(a, at(23, 59, 59, 200, year=2026, month=12, day=31), "2通目"),
        ]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "flying")
        self.assertEqual(entries[0][3], "2通目")

    def test_igarinpiano_not_manual(self):
        a = fake_author(11, "@IGARIN", name="igarinpiano")
        msgs = [fake_message(a, at(0, 0, 0, 500), "あけおめ")]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertFalse(entries[0][4])

    def test_user_with_both_flying_and_ranked(self):
        a = fake_author(1, "@A")
        msgs = [
            fake_message(a, at(23, 59, 59, 900, year=2026, month=12, day=31), "フライング"),
            fake_message(a, at(0, 0, 1, 100), "有効"),
        ]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0][0], "flying")
        self.assertEqual(entries[1][0], "ranked")

    def test_bot_included(self):
        bot = fake_author(9, "@BOT", bot=True)
        msgs = [fake_message(bot, at(0, 0, 0, 100), "bot")]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "ranked")

    def test_webhook_included(self):
        hook = fake_author(10, "@HOOK", bot=True)
        msgs = [SimpleNamespace(author=hook, created_at=at(0, 0, 0, 200),
                                 content="webhook", webhook_id=12345)]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "ranked")

    def test_exact_target_is_ranked(self):
        a = fake_author(1, "@A")
        msgs = [fake_message(a, TARGET, "ちょうど")]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0][0], "ranked")

    def test_sorted_by_created_at(self):
        a = fake_author(1, "@A")
        b = fake_author(2, "@B")
        msgs = [
            fake_message(b, at(0, 0, 2), "B"),
            fake_message(a, at(0, 0, 1), "A"),
        ]
        entries = collect_entries(msgs, TARGET)
        self.assertEqual([e[1].mention for e in entries], ["@A", "@B"])


class FormatRankingTests(unittest.TestCase):
    def _fixture(self):
        authors = {n: fake_author(n, f"@{c}") for n, c in
                   [(1, "A"), (2, "B"), (3, "C"), (4, "D"), (5, "E"), (6, "F")]}
        msgs = [
            fake_message(authors[1], at(23, 59, 58, 412, year=2026, month=12, day=31), "あけおめ！"),
            fake_message(authors[2], at(23, 59, 59, 900, year=2026, month=12, day=31), "あけおめ"),
            fake_message(authors[3], at(0, 0, 0, 342), "あけおめ"),
            fake_message(authors[4], at(0, 0, 1, 105), "あけおめ"),
            fake_message(authors[5], at(0, 0, 2, 730), "あけおめ"),
            fake_message(authors[6], at(0, 0, 3, 100), "あけおめ"),
        ]
        return collect_entries(msgs, TARGET)

    def test_full_format(self):
        expected = (
            "# AJTCランキング 2027/1/1 0:00:00\n"
            "\n"
            "**フライング** @A《手動》 23:59:58.412（1.588秒早い）\n"
            "> あけおめ！\n"
            "**フライング** @B《手動》 23:59:59.900（0.100秒早い）\n"
            "> あけおめ\n"
            "## 1位 @C《手動》 ~~00:00:00.342（+0.342秒）~~ 00:00:00.192（+0.192秒）\n"
            "> あけおめ\n"
            "### 2位 @D《手動》 ~~00:00:01.105（+1.105秒）~~ 00:00:00.955（+0.955秒）\n"
            "> あけおめ\n"
            "### 3位 @E《手動》 ~~00:00:02.730（+2.730秒）~~ 00:00:02.580（+2.580秒）\n"
            "> あけおめ\n"
            "4位 @F《手動》 ~~00:00:03.100（+3.100秒）~~ 00:00:02.950（+2.950秒）\n"
            "> あけおめ"
        )
        self.assertEqual(format_ranking(self._fixture(), TARGET), expected)

    def test_handicap_reorders_ranking(self):
        bot = fake_author(9, "@BOT", bot=True)
        human = fake_author(1, "@A")
        msgs = [
            fake_message(bot, at(0, 0, 0, 100), "bot"),
            fake_message(human, at(0, 0, 0, 200), "手動"),
        ]
        text = format_ranking(collect_entries(msgs, TARGET), TARGET)
        self.assertIn(
            "## 1位 @A《手動》 ~~00:00:00.200（+0.200秒）~~ 00:00:00.050（+0.050秒）", text)
        self.assertIn("### 2位 @BOT 00:00:00.100（+0.100秒）", text)

    def test_flying_manual_not_corrected(self):
        a = fake_author(1, "@A")
        msgs = [fake_message(
            a, at(23, 59, 59, 900, year=2026, month=12, day=31), "フライング")]
        text = format_ranking(collect_entries(msgs, TARGET), TARGET)
        self.assertIn("**フライング** @A《手動》 23:59:59.900（0.100秒早い）", text)
        self.assertNotIn("~~", text)

    def test_igarinpiano_no_manual_mark_no_correction(self):
        a = fake_author(11, "@IGARIN", name="igarinpiano")
        msgs = [fake_message(a, at(0, 0, 0, 500), "あけおめ")]
        text = format_ranking(collect_entries(msgs, TARGET), TARGET)
        self.assertIn("## 1位 @IGARIN 00:00:00.500（+0.500秒）", text)
        self.assertNotIn("《手動》", text)
        self.assertNotIn("~~", text)

    def test_bot_and_webhook_have_no_manual_mark(self):
        bot = fake_author(9, "@BOT", bot=True)
        hook = fake_author(10, "@HOOK", bot=True)
        msgs = [
            fake_message(bot, at(0, 0, 0, 100), "bot"),
            SimpleNamespace(author=hook, created_at=at(0, 0, 0, 200),
                            content="webhook", webhook_id=12345),
        ]
        text = format_ranking(collect_entries(msgs, TARGET), TARGET)
        self.assertIn("## 1位 @BOT 00:00:00.100（+0.100秒）", text)
        self.assertIn("### 2位 @HOOK 00:00:00.200（+0.200秒）", text)
        self.assertNotIn("《手動》", text)

    def test_empty(self):
        self.assertEqual(format_ranking([], TARGET),
                         "該当するメッセージがありませんでした。")

    def test_empty_content_has_no_quote(self):
        a = fake_author(1, "@A")
        entries = collect_entries([fake_message(a, at(0, 0, 0, 500), "")], TARGET)
        text = format_ranking(entries, TARGET)
        self.assertNotIn(">", text)
        self.assertIn(
            "## 1位 @A《手動》 ~~00:00:00.500（+0.500秒）~~ 00:00:00.350（+0.350秒）", text)

    def test_long_content_truncated(self):
        a = fake_author(1, "@A")
        entries = collect_entries(
            [fake_message(a, at(0, 0, 0, 500), "あ" * 150)], TARGET)
        text = format_ranking(entries, TARGET)
        self.assertIn("> " + "あ" * 100 + "…", text)


class SplitTextTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(split_text("abc"), ["abc"])

    def test_long_text_splits_under_limit(self):
        text = "\n".join(f"行{i}" for i in range(1000))
        chunks = split_text(text)
        self.assertTrue(len(chunks) > 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 2000)
        self.assertEqual("\n".join(chunks), text)


if __name__ == "__main__":
    unittest.main()
