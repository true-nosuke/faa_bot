"""分野限定しりとり（cogs/shiritori.py）の単体テスト。"""
import asyncio
import json
import sys
import unittest
import unittest.mock
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cogs import shiritori as shiritori_mod
from cogs.shiritori import (ALLIN_ANSWER_KIND, ALLIN_KIND,
                            BOT_DECIDE_KIND, DAILY_ANCHOR_TEXT, DAILY_KIND,
                            JUDGE_KIND,
                            Shiritori, ShiritoriStore,
                            allin_delta, allin_expiry_penalty,
                            allin_max_minus, allin_max_plus,
                            build_allin_answer_payload,
                            build_allin_answer_task_content,
                            build_allin_payload, build_allin_task_content,
                            build_bot_decide_task_content,
                            build_daily_affinity_task_content,
                            build_judge_task_content,
                            build_reading_prompt, dictionary_reading,
                            charge_for_difficulty,
                            effective_last_kana, english_reading,
                            expected_start, field_of, format_allin_expired,
                            format_allin_judged, format_allin_refund,
                            format_allin_result, format_allin_start,
                            format_duplicate,
                            format_judged, format_judged_with_meaning,
                            format_judging, format_mismatch, format_ng,
                            format_no_reading, format_not_kana, is_bot_output,
                            is_doubt_or_challenge, is_kana_only, kata_to_hira,
                            normalize_term, parse_allin_answer_reply,
                            parse_allin_reply, parse_allin_request,
                            parse_bot_turn_reply, parse_judge_reply,
                            parse_reading_response)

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
        # 長音ーで終わる語は直前の文字から続ける
        self.assertEqual(effective_last_kana("こんぴゅーたー"), "た")
        self.assertEqual(effective_last_kana("すきー"), "き")
        self.assertEqual(effective_last_kana("コンピューター"), "た")
        self.assertEqual(effective_last_kana("ー"), "ー")  # 1文字だけならそのまま
        # ん・ーの連続は実在の文字まで遡る
        self.assertEqual(effective_last_kana("せんたーー"), "た")
        self.assertEqual(effective_last_kana("さんー"), "さ")
        self.assertEqual(effective_last_kana("ーー"), "ー")
        # 小書き仮名で終わる語は対応する大文字から続ける
        self.assertEqual(effective_last_kana("うじのちょうじゃ"), "や")
        self.assertEqual(effective_last_kana("きんぎょ"), "よ")
        self.assertEqual(effective_last_kana("あっ"), "つ")
        self.assertEqual(effective_last_kana("きゃー"), "や")  # ーの直前が小書き
        self.assertEqual(effective_last_kana("シャ"), "や")  # カタカナも同様

    def test_expected_start(self):
        self.assertIsNone(expected_start(None))
        self.assertEqual(expected_start("うみ"), "み")
        self.assertEqual(expected_start("さん"), "さ")
        self.assertEqual(expected_start("こんぴゅーたー"), "た")
        self.assertEqual(expected_start("うじのちょうじゃ"), "や")


class JudgeTests(unittest.TestCase):
    def test_field_of(self):
        self.assertEqual(field_of("数学"), "理系")
        self.assertEqual(field_of("地理"), "文系")
        self.assertEqual(field_of("情報"), "理系")
        self.assertIsNone(field_of("不明な科目"))


class ReadingTests(unittest.TestCase):
    """v0.3: Groqは読みをひらがなに直すだけ。"""

    def test_parse_reading(self):
        r = parse_reading_response('{"kana": "さんすう"}')
        self.assertEqual(r, {"kana": "さんすう"})

    def test_parse_reading_katakana_normalized(self):
        r = parse_reading_response('{"kana": "エネルギー"}')
        self.assertEqual(r, {"kana": "えねるぎー"})

    def test_parse_reading_invalid(self):
        self.assertEqual(parse_reading_response("さんすう"), {})
        self.assertEqual(parse_reading_response(""), {})
        self.assertEqual(parse_reading_response('{"kana": "算数"}'), {})
        self.assertEqual(parse_reading_response('{"kana": ""}'), {})

    def test_reading_prompt(self):
        prompt = build_reading_prompt("算数")
        self.assertIn("算数", prompt)
        self.assertIn('{"kana": "ひらがなの読み"}', prompt)
        self.assertIn("高校の教科書に出る用語として、最も一般的な読み", prompt)
        self.assertNotIn("科目", prompt)


class DictionaryReadingTests(unittest.TestCase):
    """辞書（pykakasi）による読み変換。Groqより先に試す。"""

    def test_kanji_terms(self):
        self.assertEqual(dictionary_reading("化学"), "かがく")
        self.assertEqual(dictionary_reading("生物"), "せいぶつ")
        self.assertEqual(dictionary_reading("相対性理論"), "そうたいせいりろん")
        self.assertEqual(dictionary_reading("源氏物語"), "げんじものがたり")
        self.assertEqual(dictionary_reading("算数"), "さんすう")

    def test_katakana_and_kana(self):
        self.assertEqual(dictionary_reading("コンピューター"), "こんぴゅーたー")
        self.assertEqual(dictionary_reading("エネルギー"), "えねるぎー")
        self.assertEqual(dictionary_reading("さんすう"), "さんすう")

    def test_english_returns_empty(self):
        # 英語は辞書で読めないので ""。Groqに回す合図になる
        self.assertEqual(dictionary_reading("computer"), "")
        self.assertEqual(dictionary_reading("DNA"), "")
        self.assertEqual(dictionary_reading("energy"), "")

    def test_empty_returns_empty(self):
        self.assertEqual(dictionary_reading(""), "")

    def test_no_converter_returns_empty(self):
        # pykakasiが使えない環境では "" を返し、Groqにフォールバックする
        with unittest.mock.patch.object(
                shiritori_mod, "_get_kakasi", return_value=None):
            self.assertEqual(dictionary_reading("算数"), "")

    def test_converter_error_returns_empty(self):
        converter = unittest.mock.Mock()
        converter.convert.side_effect = RuntimeError("boom")
        with unittest.mock.patch.object(
                shiritori_mod, "_get_kakasi", return_value=converter):
            self.assertEqual(dictionary_reading("算数"), "")


class EnglishReadingTests(unittest.TestCase):
    """e2kによる英語の読み変換。辞書の次、Groqの前に試す。"""

    def test_common_words(self):
        self.assertEqual(english_reading("computer"), "こんぴゅーたー")
        self.assertEqual(english_reading("energy"), "えねるぎー")
        self.assertEqual(english_reading("photosynthesis"), "ふぉとしんせーしす")
        self.assertEqual(english_reading("oxygen"), "おきしげん")

    def test_case_insensitive(self):
        self.assertEqual(english_reading("Computer"), "こんぴゅーたー")
        self.assertEqual(english_reading("COMPUTER"), "こんぴゅーたー")

    def test_acronym_read_letter_by_letter(self):
        # 略語はカタカナ化せず1文字ずつ読む
        self.assertEqual(english_reading("DNA"), "でぃーえぬえー")
        self.assertEqual(english_reading("AI"), "えーあい")
        self.assertEqual(english_reading("MVP"), "えむぶいぴー")

    def test_non_english_returns_empty(self):
        self.assertEqual(english_reading("化学"), "")
        self.assertEqual(english_reading("コンピューター"), "")
        self.assertEqual(english_reading("123"), "")
        self.assertEqual(english_reading("hello-world"), "")
        self.assertEqual(english_reading(""), "")

    def test_no_converter_returns_empty(self):
        # e2kが使えない環境では "" を返し、Groqにフォールバックする
        with unittest.mock.patch.object(
                shiritori_mod, "_get_e2k", return_value=(None, None)):
            self.assertEqual(english_reading("computer"), "")

    def test_converter_error_returns_empty(self):
        c2k = unittest.mock.Mock()
        c2k.side_effect = RuntimeError("boom")
        with unittest.mock.patch.object(
                shiritori_mod, "_get_e2k", return_value=(c2k, None)):
            self.assertEqual(english_reading("computer"), "")


class JudgeTaskTests(unittest.TestCase):
    """v0.3: 科目判定は連携先Claudeにリレーで依頼する。"""

    def test_task_content_has_term_reading_and_rules(self):
        content = build_judge_task_content("算数", "さんすう", "文系")
        self.assertIn("算数", content)
        self.assertIn("さんすう", content)
        self.assertIn("文系", content)
        self.assertIn("教科書", content)
        self.assertIn("大学入試", content)
        self.assertIn("簡単すぎる", content)
        self.assertIn("カタカナ用語", content)
        self.assertIn('{"verdict": "ok"', content)
        self.assertIn('{"verdict": "ng"', content)
        self.assertIn("JSONのみ", content)

    def test_task_content_for_bot_term_has_no_field(self):
        # Bot自身の用語の判定依頼は、分野が「Bot」で文理の区別なしと明記する
        content = build_judge_task_content("算数", "さんすう", "Bot",
                                           is_bot=True)
        self.assertIn("算数", content)
        self.assertIn("さんすう", content)
        self.assertIn("Bot", content)
        self.assertIn("Bot自身の用語です", content)
        self.assertIn("文系／理系の区別なし", content)

    def test_parse_reply_ok(self):
        r = parse_judge_reply(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        self.assertEqual(r, {"verdict": "ok", "subject": "数学",
                             "meaning": "数の計算",
                             "difficulty": "standard"})

    def test_parse_reply_ok_without_meaning(self):
        r = parse_judge_reply('{"verdict": "ok", "subject": "数学"}')
        self.assertEqual(r["verdict"], "ok")
        self.assertEqual(r["meaning"], "")

    def test_parse_reply_ng(self):
        r = parse_judge_reply(
            '{"verdict": "ng", "reason": "受験に出てこない言葉です"}')
        self.assertEqual(r, {"verdict": "ng", "reason": "受験に出てこない言葉です"})

    def test_parse_reply_invalid(self):
        self.assertEqual(parse_judge_reply("okです"), {})
        self.assertEqual(parse_judge_reply(""), {})
        self.assertEqual(parse_judge_reply('{"verdict": "ok"}'), {})
        self.assertEqual(parse_judge_reply('{"verdict": "maybe"}'), {})

    def test_task_content_warns_reading_may_be_wrong(self):
        # 辞書の誤読（ヨウ素→ようもと等）を理由にngにさせない
        content = build_judge_task_content(
            "ヨウ素デンプン反応", "ようもとでんぷんはんのう", "文系")
        self.assertIn("機械変換", content)
        self.assertIn("理由に不適切にしない", content)
        self.assertIn('"reading"', content)

    def test_parse_reply_ok_with_corrected_reading(self):
        r = parse_judge_reply(
            '{"verdict": "ok", "subject": "化学", "meaning": "ヨウ素の反応", '
            '"reading": "ようそでんぷんはんのう"}')
        self.assertEqual(r["reading"], "ようそでんぷんはんのう")

    def test_parse_reply_ok_reading_katakana_normalized(self):
        r = parse_judge_reply(
            '{"verdict": "ok", "subject": "化学", "reading": "ヨウソ"}')
        self.assertEqual(r["reading"], "ようそ")

    def test_parse_reply_ok_invalid_reading_ignored(self):
        r = parse_judge_reply(
            '{"verdict": "ok", "subject": "化学", "reading": "ヨウ素"}')
        self.assertEqual(r["verdict"], "ok")
        self.assertNotIn("reading", r)


class BotDecideTests(unittest.TestCase):
    """連携先ClaudeがBotの自発投稿のタイミングを決める。

    30分以上止まったら「出すかどうか」を聞く（kind: shiritori_bot_turn_decide）。
    Bot側の気まぐれ参加（20%）はない。
    """

    def test_task_content_asks_whether_to_post(self):
        content = build_bot_decide_task_content(
            "み", ["さんすう", "うみ"])
        self.assertIn("出すかどうか決めてください", content)
        self.assertIn("「み」から始まる", content)
        self.assertIn("さんすう", content)
        self.assertIn("うみ", content)
        self.assertIn("カタカナ用語", content)
        self.assertIn("無言でかまいません", content)
        self.assertNotIn("JSON", content)

    def test_task_content_without_used_terms(self):
        content = build_bot_decide_task_content("み", [])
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

    def test_is_bot_output(self):
        # 判定文・エラー文・考え中表示は判定対象外
        self.assertTrue(is_bot_output("## 算数\n科目：数学（理系）"))
        self.assertTrue(is_bot_output("❌ 前の語の末尾と合いません"))
        self.assertTrue(is_bot_output("🤔 判定中…"))
        self.assertTrue(is_bot_output("🤖 30分止まったので、ぼくが出します"))
        # PR #89 の合格メンションと21時の好感度判定アンカーも判定対象外
        self.assertTrue(is_bot_output(
            "<@42> ✅判定に合格しました\n意味に嘘が含まれていればダウト！"))
        self.assertTrue(is_bot_output(DAILY_ANCHOR_TEXT))
        # 用語そのものは判定対象
        self.assertFalse(is_bot_output("さんすう"))
        self.assertFalse(is_bot_output("算数"))
        self.assertFalse(is_bot_output("energy"))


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

    def test_judged_with_meaning(self):
        text = format_judged_with_meaning(
            "算数", "数学", "数の計算や図形を扱う学問", "う")
        self.assertEqual(
            text, "## 算数\n科目：数学（理系）\n意味：数の計算や図形を扱う学問\n\n"
                  "# 次は「う」から\n"
                  "-# このメッセージに「ダウト」と返信して意図的な嘘を告発する")

    def test_judged_with_meaning_no_meaning(self):
        text = format_judged_with_meaning("算数", "数学", "", "う")
        self.assertEqual(text, format_judged("算数", "数学", "う"))

    def test_judging(self):
        # 判定中の目印は判定結果と同じ形で、科目と意味だけ「判定中」
        self.assertEqual(
            format_judging("算数", "う"),
            "## 算数\n科目：判定中\n意味：判定中\n\n# 次は「う」から")

    def test_judging_with_n(self):
        text = format_judging("山", "さ", ended_with_n=True, prev_kana="さ")
        self.assertIn("## 山", text)
        self.assertIn("科目：判定中", text)
        self.assertIn("意味：判定中", text)
        self.assertIn("1つ前の「さ」から続けます", text)
        self.assertIn('# 次は「さ」から', text)

    def test_ng(self):
        self.assertEqual(
            format_ng("さんすう", "受験に出てこない言葉です"),
            "❌ 「さんすう」\n理由：受験に出てこない言葉です\n"
            "-# このメッセージにチャレンジと返信して意図しない間違いを告発する")

    def test_no_reading(self):
        self.assertEqual(
            format_no_reading(),
            "❌ 読みが取れませんでした。漢字か英語で送ってください")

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
        self.assertEqual(summary["42"]["penalties"], [])

    def test_penalty_recorded_for_21h(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.record_penalty(42, "さんすう", "受験に出てこない言葉です",
                             now=datetime(2026, 12, 10, 12, 1, tzinfo=JST))
        summary = store.daily_summary("2026-12-10")
        self.assertEqual(summary["42"]["penalties"],
                         [{"term": "さんすう", "reason": "受験に出てこない言葉です"}])
        # 減点対象でも重複チェックの記録は残る
        self.assertTrue(store.is_duplicate("さんすう"))

    def test_update_word_subject(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.update_word_subject("さんすう", "数学", 42)
        self.assertEqual(store.data["words"]["さんすう"]["subject"], "数学")
        summary = store.daily_summary("2026-12-10")
        self.assertEqual(summary["42"]["subjects"], ["数学"])
        self.assertEqual(summary["42"]["terms"], ["さんすう"])

    def test_correct_word_reading(self):
        # 辞書の誤読で仮記録した分を正しい読みへ付け替える
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("ようもとでんぷんはんのう", "ヨウ素デンプン反応", "",
                          42, now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        self.assertTrue(store.correct_word_reading(
            "ようもとでんぷんはんのう", "ようそでんぷんはんのう", 42))
        self.assertFalse(store.is_duplicate("ようもとでんぷんはんのう"))
        self.assertTrue(store.is_duplicate("ようそでんぷんはんのう"))
        self.assertEqual(store.data["last_term"], "ようそでんぷんはんのう")
        summary = store.daily_summary("2026-12-10")
        self.assertEqual(summary["42"]["terms"], ["ようそでんぷんはんのう"])

    def test_correct_word_reading_keeps_last_term_when_chain_moved(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("そがまご", "蘇我馬子", "", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.record_word("ごみ", "ごみ", "", 43,
                          now=datetime(2026, 12, 10, 12, 1, tzinfo=JST))
        self.assertTrue(store.correct_word_reading("そがまご", "そがのうまこ", 42))
        self.assertTrue(store.is_duplicate("そがのうまこ"))
        self.assertEqual(store.data["last_term"], "ごみ")

    def test_correct_word_reading_noop(self):
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "", 42)
        self.assertFalse(store.correct_word_reading("さんすう", "さんすう", 42))
        self.assertFalse(store.correct_word_reading("", "さんすう", 42))

    def test_daily_affinity_sent_mark_is_persisted(self):
        store = ShiritoriStore(self.path, self.backup)
        self.assertFalse(store.is_daily_affinity_sent("2026-12-10"))
        store.mark_daily_affinity_sent("2026-12-10", 777, "auto")
        self.assertTrue(store.is_daily_affinity_sent("2026-12-10"))
        self.assertFalse(store.is_daily_affinity_sent("2026-12-11"))
        # 再読み込みでも送信済みが残る（二重送信防止）
        reloaded = ShiritoriStore(self.path, self.backup)
        self.assertTrue(reloaded.is_daily_affinity_sent("2026-12-10"))
        self.assertEqual(
            reloaded.data["daily_affinity_sent"]["2026-12-10"]["via"],
            "auto")

    def test_correct_ng_overwrites_last_term_and_removes_penalty(self):
        # ng判定の後にしりとりが先へ進んでいても、チャレンジ成功で
        # 直前の用語がその用語へ戻り、次の開始文字が末尾になる
        store = ShiritoriStore(self.path, self.backup)
        store.record_word("さんすう", "算数", "", 42,
                          now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.record_penalty(42, "さんすう", "受験に出てこない言葉です",
                             now=datetime(2026, 12, 10, 12, 1, tzinfo=JST))
        # 再確認中に別の回答で先へ進んだ状態
        store.record_word("うみ", "海", "", 43,
                          now=datetime(2026, 12, 10, 12, 2, tzinfo=JST))
        store.data["last_by_bot"] = True
        result = store.correct_ng(
            "算数", "さんすう", "数学", 42,
            now=datetime(2026, 12, 10, 12, 3, tzinfo=JST))
        self.assertEqual(result, {"removed_penalties": 1, "next_kana": "う"})
        self.assertEqual(store.data["last_term"], "さんすう")
        self.assertFalse(store.data["last_by_bot"])
        self.assertEqual(store.data["last_activity"],
                         "2026-12-10T12:03:00+09:00")
        entry = store.data["words"]["さんすう"]
        self.assertEqual(entry["kanji"], "算数")
        self.assertEqual(entry["subject"], "数学")
        self.assertEqual(entry["user_id"], 42)
        self.assertEqual(entry["date"], "12/10")  # 仮記録の日付を保持
        summary = store.daily_summary("2026-12-10")
        self.assertEqual(summary["42"]["penalties"], [])
        self.assertEqual(summary["42"]["subjects"], ["数学"])
        self.assertEqual(summary["42"]["terms"], ["さんすう"])
        # 保存され、再読み込みでも是正が残る
        reloaded = ShiritoriStore(self.path, self.backup)
        self.assertEqual(reloaded.data["last_term"], "さんすう")
        self.assertEqual(reloaded.daily_summary("2026-12-10")["42"]["penalties"],
                         [])

    def test_correct_ng_creates_word_and_removes_penalties_all_days(self):
        # 仮記録が無い用語でも作られ、penalty は全日付分が消える。
        # 他の用語・他のユーザーの penalty は残る
        store = ShiritoriStore(self.path, self.backup)
        store.record_penalty(42, "さんすう", "理由1",
                             now=datetime(2026, 12, 9, 12, 0, tzinfo=JST))
        store.record_penalty(42, "さんすう", "理由2",
                             now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.record_penalty(42, "うみ", "理由3",
                             now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        store.record_penalty(43, "さんすう", "理由4",
                             now=datetime(2026, 12, 10, 12, 0, tzinfo=JST))
        result = store.correct_ng(
            "算数", "サンスウ", "数学", 42,
            now=datetime(2026, 12, 10, 12, 5, tzinfo=JST))
        self.assertEqual(result, {"removed_penalties": 2, "next_kana": "う"})
        entry = store.data["words"]["さんすう"]
        self.assertEqual(entry, {"kanji": "算数", "subject": "数学",
                                 "date": "12/10", "user_id": 42})
        self.assertEqual(store.data["last_term"], "さんすう")
        summary = store.daily_summary("2026-12-10")
        self.assertEqual([p["term"] for p in summary["42"]["penalties"]],
                         ["うみ"])
        self.assertEqual([p["term"] for p in summary["43"]["penalties"]],
                         ["さんすう"])
        self.assertEqual(store.daily_summary("2026-12-09")["42"]["penalties"],
                         [])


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
        # v0.3: Groqは読み変換だけ（ユーザー回答・Bot自身の用語とも）
        self.cog._groq_json = AsyncMock(return_value={"kana": "さんすう"})
        self.cog._request_bot_decide = AsyncMock(return_value=None)

    def tearDown(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    async def test_accepted_answer(self):
        # 漢字入力はGroqで読みに直し、仮記録して判定中の目印を出す
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("✅")
        self.assertEqual(msg.reply.await_args.args[0],
                         format_judging("算数", "う"))
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))
        self.assertEqual(self.cog.store.data["last_term"], "さんすう")
        # 判定を待たずにしりとりは続く（次の開始文字は読みの末尾）
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["kanji"], "算数")
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"], "")

    async def test_kana_input_skips_groq(self):
        msg = fake_message("さんすう")
        await self.cog.on_message(msg)
        self.cog._groq_json.assert_not_awaited()
        self.assertEqual(msg.reply.await_args.args[0],
                         format_judging("さんすう", "う"))

    async def test_english_input_reading(self):
        # 英語はe2kで読めるのでGroqは呼ばない
        msg = fake_message("energy")
        await self.cog.on_message(msg)
        self.cog._groq_json.assert_not_awaited()
        msg.add_reaction.assert_awaited_with("✅")
        self.assertTrue(self.cog.store.is_duplicate("えねるぎー"))

    async def test_english_input_falls_back_to_groq(self):
        # e2kで読めない英語はGroqに回す
        with unittest.mock.patch.object(
                shiritori_mod, "english_reading", return_value=""):
            self.cog._groq_json = AsyncMock(return_value={"kana": "えねるぎー"})
            msg = fake_message("energy")
            await self.cog.on_message(msg)
            self.assertEqual(self.cog._groq_json.await_count, 1)
            msg.add_reaction.assert_awaited_with("✅")
            self.assertTrue(self.cog.store.is_duplicate("えねるぎー"))

    async def test_kanji_answer_uses_dictionary_not_groq(self):
        # 漢字入力は辞書で読めるのでGroqは呼ばない
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        self.cog._groq_json.assert_not_awaited()
        msg.add_reaction.assert_awaited_with("✅")
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))

    async def test_no_reading_error(self):
        # 辞書・e2kで読めない英語で、Groqも読みを返さなければエラー
        with unittest.mock.patch.object(
                shiritori_mod, "english_reading", return_value=""):
            self.cog._groq_json = AsyncMock(return_value={})
            msg = fake_message("energy")
            await self.cog.on_message(msg)
            msg.add_reaction.assert_awaited_with("❌")
            self.assertEqual(msg.reply.await_args.args[0], format_no_reading())
            self.assertFalse(self.cog.store.is_duplicate("えねるぎー"))

    async def test_mismatch_error(self):
        await self.cog.on_message(fake_message("算数"))
        msg = fake_message("かぜ")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("❌")
        self.assertIn("前の語の末尾と合いません", msg.reply.await_args.args[0])

    async def test_duplicate_error(self):
        await self.cog.on_message(fake_message("算数"))
        # 「う」から始まる語を入れてから、再度「算数」は末尾不一致になるため
        # 重複だけを確かめる: last_term をリセットしてから再送する
        self.cog.store.data["last_term"] = None
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("❌")
        self.assertIn("すでに出ています", msg.reply.await_args.args[0])

    async def test_concurrent_answers_only_one_accepted(self):
        # 同時に来た2回答は、片方だけが通る。もう片方は末尾不一致になる。
        await self.cog.on_message(fake_message("算数"))
        msg1 = fake_message("うみ", author_id=42)
        msg2 = fake_message("うし", author_id=43)
        await asyncio.gather(self.cog.on_message(msg1),
                             self.cog.on_message(msg2))
        reactions = [msg1.add_reaction.await_args.args[0],
                     msg2.add_reaction.await_args.args[0]]
        self.assertEqual(sorted(reactions), ["✅", "❌"])
        self.assertIn(self.cog.store.data["last_term"], ("うみ", "うし"))
        rejected = msg1 if reactions[0] == "❌" else msg2
        self.assertIn("前の語の末尾と合いません",
                      rejected.reply.await_args.args[0])

    async def test_concurrent_same_word_only_one_accepted(self):
        # 同じ言葉を同時に送っても、片方だけが通り、もう片方は重複エラー。
        # 「うみう」は最初と最後が同じ「う」なので、2回目は末尾チェックを
        # 通って重複チェックに届く。
        await self.cog.on_message(fake_message("算数"))
        msg1 = fake_message("うみう", author_id=42)
        msg2 = fake_message("うみう", author_id=43)
        await asyncio.gather(self.cog.on_message(msg1),
                             self.cog.on_message(msg2))
        reactions = [msg1.add_reaction.await_args.args[0],
                     msg2.add_reaction.await_args.args[0]]
        self.assertEqual(sorted(reactions), ["✅", "❌"])
        self.assertEqual(self.cog.store.data["last_term"], "うみう")
        rejected = msg1 if reactions[0] == "❌" else msg2
        self.assertIn("すでに出ています", rejected.reply.await_args.args[0])

    async def test_survey_dm_on_first_answer(self):
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        msg.author.send.assert_awaited_once()
        sent_text = msg.author.send.await_args.args[0]
        self.assertIn("文系・理系のどちらですか", sent_text)

    async def test_other_channel_ignored(self):
        msg = fake_message("算数")
        msg.channel.id = 123
        await self.cog.on_message(msg)
        msg.reply.assert_not_awaited()
        msg.add_reaction.assert_not_awaited()

    async def test_own_bot_kana_term_is_recorded_with_placeholder(self):
        # Bot名義でかなだけの用語が投稿されたら、ユーザー回答と同じく
        # 仮記録して判定中の目印を出す（Groqは呼ばない）。
        # fake_bot() の user.id は 1。リレーが無いので判定依頼は起きない。
        msg = fake_message("さんすう", author_id=1)
        msg.author.bot = True
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited_with("✅")
        self.assertEqual(msg.reply.await_args.args[0],
                         format_judging("さんすう", "う"))
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))
        self.assertTrue(self.cog.store.data["last_by_bot"])
        # 仮記録（科目は空）。判定は連携先Claudeに任せるので、ここでは
        # Groqの科目判定は呼ばれない
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["kanji"],
                         "さんすう")
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"], "")
        self.cog._groq_json.assert_not_awaited()
        # 好感度判定用の daily 記録とアンケートDMには入れない
        self.assertEqual(self.cog.store.daily_summary(), {})
        msg.author.send.assert_not_awaited()
        self.cog._request_bot_decide.assert_not_awaited()

    async def test_own_bot_kanji_term_uses_dictionary(self):
        # Bot名義で漢字の用語が投稿されたら、辞書で読むのでGroqは呼ばない
        msg = fake_message("算数", author_id=1)
        msg.author.bot = True
        await self.cog.on_message(msg)
        self.cog._groq_json.assert_not_awaited()
        msg.add_reaction.assert_awaited_with("✅")
        self.assertEqual(msg.reply.await_args.args[0],
                         format_judging("算数", "う"))
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))
        self.assertTrue(self.cog.store.data["last_by_bot"])
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["kanji"], "算数")
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"], "")

    async def test_own_bot_english_term_uses_e2k_not_groq(self):
        # Bot名義の英語の用語はe2kで読む（Groqは呼ばない）
        msg = fake_message("energy", author_id=1)
        msg.author.bot = True
        await self.cog.on_message(msg)
        self.cog._groq_json.assert_not_awaited()
        msg.add_reaction.assert_awaited_with("✅")
        self.assertTrue(self.cog.store.is_duplicate("えねるぎー"))

    async def test_own_bot_english_term_falls_back_to_groq_reading_only(self):
        # e2kで読めない英語なら、Bot名義でもGroqは読み変換だけに使う
        # （科目判定はGroqではしない）
        with unittest.mock.patch.object(
                shiritori_mod, "english_reading", return_value=""):
            self.cog._groq_json = AsyncMock(return_value={"kana": "えねるぎー"})
            msg = fake_message("energy", author_id=1)
            msg.author.bot = True
            await self.cog.on_message(msg)
            self.assertEqual(self.cog._groq_json.await_count, 1)
            prompt = self.cog._groq_json.await_args.args[0]
            self.assertIn("読み", prompt)
            self.assertNotIn("科目", prompt)
            msg.add_reaction.assert_awaited_with("✅")
            self.assertTrue(self.cog.store.is_duplicate("えねるぎー"))

    async def test_own_bot_kanji_term_no_reading_is_error(self):
        # 辞書・e2kで読めない英語で、Groqも読みを返さなければエラー（判定はしない）
        with unittest.mock.patch.object(
                shiritori_mod, "english_reading", return_value=""):
            self.cog._groq_json = AsyncMock(return_value={})
            msg = fake_message("energy", author_id=1)
            msg.author.bot = True
            await self.cog.on_message(msg)
            msg.add_reaction.assert_awaited_with("❌")
            self.assertEqual(msg.reply.await_args.args[0], format_no_reading())
            self.assertFalse(self.cog.store.is_duplicate("えねるぎー"))

    async def test_user_answer_never_requests_bot_decide(self):
        # ユーザー回答ではBotの自発投稿は起きない（20%の気まぐれ参加はなし）
        msg = fake_message("算数")
        await self.cog.on_message(msg)
        self.cog._request_bot_decide.assert_not_awaited()

    async def test_own_bot_judgement_post_is_ignored(self):
        # 判定結果など、かなだけではない自分の投稿ではループしない
        msg = fake_message("## 算数\n科目：数学（理系）\n\n# 次は「う」から",
                           author_id=1)
        msg.author.bot = True
        await self.cog.on_message(msg)
        msg.reply.assert_not_awaited()
        msg.add_reaction.assert_not_awaited()
        self.cog._groq_json.assert_not_awaited()

    async def test_hyphen_or_hash_ignored(self):
        # ハイフン・ハッシュを含む回答は回答として見なさず無視する
        for content in ("well-known", "#算数", "算数-テスト"):
            msg = fake_message(content)
            await self.cog.on_message(msg)
            msg.reply.assert_not_awaited()
            msg.add_reaction.assert_not_awaited()
            self.assertFalse(self.cog.store.is_duplicate(content))
        self.cog._groq_json.assert_not_awaited()

    async def test_doubt_reply_ignored(self):
        # ダウトの返信は用語回答として判定しない
        for content in ("ダウト", " ダウト ", "ダウト。", "ダウト！"):
            msg = fake_message(content)
            await self.cog.on_message(msg)
            msg.reply.assert_not_awaited()
            msg.add_reaction.assert_not_awaited()
        self.cog._groq_json.assert_not_awaited()
        self.assertEqual(self.cog.store.data.get("words", {}), {})

    async def test_challenge_reply_ignored(self):
        # チャレンジの返信は用語回答として判定しない
        for content in ("チャレンジ", "チャレンジ：意味が違う",
                        "チャレンジ:理由です", "チャレンジ：",
                        "チャレンジしたい", "チャレンジだと思う",
                        "これチャレンジしてみる"):
            msg = fake_message(content)
            await self.cog.on_message(msg)
            msg.reply.assert_not_awaited()
            msg.add_reaction.assert_not_awaited()
        self.cog._groq_json.assert_not_awaited()
        self.assertEqual(self.cog.store.data.get("words", {}), {})

    def test_is_doubt_or_challenge_strict(self):
        # ダウトは厳密な形だけが対象外。「チャレンジ」は含まれていれば対象外
        self.assertTrue(is_doubt_or_challenge("ダウト"))
        self.assertTrue(is_doubt_or_challenge("チャレンジ：理由"))
        self.assertTrue(is_doubt_or_challenge("チャレンジしたい"))
        self.assertTrue(is_doubt_or_challenge("チャレンジだと思う"))
        self.assertFalse(is_doubt_or_challenge("ダウトだと思う"))
        self.assertFalse(is_doubt_or_challenge("算数"))

    async def test_similar_sentence_still_judged(self):
        # 「ダウトだと思う」は従来どおり用語回答として判定される
        msg = fake_message("ダウトだと思う")
        await self.cog.on_message(msg)
        msg.add_reaction.assert_awaited()

    async def test_other_bot_ignored(self):
        msg = fake_message("さんすう", author_id=999)
        msg.author.bot = True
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


class BotDecideRelayTests(unittest.IsolatedAsyncioTestCase):
    """「出すかどうか」のリレー経路。GroqはBotの用語には使わない。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test3"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.relay = fake_relay()
        self.bot.get_cog = lambda name: self.relay if name == "RelayBridge" else None
        self.cog = Shiritori(self.bot, store=store)
        # Groqは読み変換だけに使い、Botの用語の科目判定には使わない
        self.cog._groq_json = AsyncMock(
            return_value={"kana": "さんすう"})
        # 待ち受けのポーリングを速くする
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "BOT_DECIDE_POLL_SECONDS", 0.01)
        self._patch_poll.start()
        self._patch_timeout = unittest.mock.patch.object(
            shiritori_mod, "BOT_DECIDE_TIMEOUT_SECONDS", 0.05)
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

    async def test_request_enqueues_decide_task(self):
        channel = fake_channel()
        await self.cog._request_bot_decide(channel, "う")
        channel.send.assert_awaited_once()
        self.relay.enqueue_task.assert_awaited_once()
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[0], channel._anchor)
        self.assertEqual(args[1], BOT_DECIDE_KIND)
        self.assertIn("出すかどうか決めてください", args[2])
        self.assertIn("「う」から始まる", args[2])
        self.assertTrue(self.cog._bot_turn_pending)
        self.assertIsNotNone(self.cog._last_decide_request)
        # Groqは呼ばれていない
        self.cog._groq_json.assert_not_awaited()
        await self._await_bot_turn_task()
        self.assertFalse(self.cog._bot_turn_pending)

    async def test_decide_within_30min_is_not_sent(self):
        # 前回の依頼から30分未満なら送らない
        self.cog._last_decide_request = datetime.now(JST)
        channel = fake_channel()
        await self.cog._request_bot_decide(channel, "う")
        channel.send.assert_not_awaited()
        self.relay.enqueue_task.assert_not_awaited()

    async def test_decide_after_30min_is_sent(self):
        self.cog._last_decide_request = datetime.now(JST) - timedelta(minutes=31)
        channel = fake_channel()
        await self.cog._request_bot_decide(channel, "う")
        self.relay.enqueue_task.assert_awaited_once()
        await self._await_bot_turn_task()

    async def test_plain_kana_reply_left_for_self_judgement(self):
        # 素のひらがなでの返信は消さずに残し、on_messageの判定に任せる
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888, content="うみ",
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        raw.delete.assert_not_awaited()
        channel._anchor.delete.assert_awaited_once()
        # 判定文の投稿はしない（on_messageが判定する）
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertFalse(any("## 海" in s for s in sent))
        self.assertFalse(self.cog.store.is_duplicate("うみ"))

    async def test_plain_kanji_reply_left_for_self_judgement(self):
        # 素の漢字での返信も消さずに残し、on_messageの判定に任せる
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888, content="海",
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        raw.delete.assert_not_awaited()
        channel._anchor.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertEqual(len(sent), 1)  # 目印だけ

    async def test_json_reply_reposted_as_kana_term(self):
        # JSONで返ってきた場合は、用語だけをBotの用語として投稿し直す
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888,
            content='{"kana": "うみ", "kanji": "海", "subject": "地理"}',
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        raw.delete.assert_awaited_once()
        channel._anchor.delete.assert_awaited_once()
        # 判定文ではなく、素の用語だけが投稿される
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertIn("うみ", sent)
        self.assertFalse(any("## 海" in s for s in sent))

    async def test_json_reply_without_kana_stays_silent(self):
        channel = fake_channel()
        raw = SimpleNamespace(
            id=888, content='{"kanji": "海"}',
            delete=AsyncMock(return_value=None))
        channel.fetch_message = AsyncMock(return_value=raw)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        raw.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertEqual(len(sent), 1)  # 目印だけ
        self.assertFalse(self.cog.store.is_duplicate("うみ"))

    async def test_silent_reply_stays_silent(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": True})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        channel._anchor.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertEqual(len(sent), 1)  # 目印だけ
        self.relay.mark_fallback_done.assert_not_awaited()

    async def test_timeout_stays_silent_and_blocks_late_reply(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog._request_bot_decide(channel, "う")
        await self._await_bot_turn_task()
        self.relay.mark_fallback_done.assert_awaited_once_with(777)
        channel._anchor.delete.assert_awaited_once()
        sent = [c.args[0] for c in channel.send.await_args_list]
        self.assertEqual(len(sent), 1)  # 目印だけ
        self.cog._groq_json.assert_not_awaited()

    async def test_relay_disabled_stays_silent(self):
        self.relay.enabled = False
        channel = fake_channel()
        await self.cog._request_bot_decide(channel, "う")
        channel.send.assert_not_awaited()
        self.relay.enqueue_task.assert_not_awaited()
        self.assertFalse(self.cog._bot_turn_pending)

    async def test_enqueue_failure_stays_silent(self):
        self.relay.enqueue_task = AsyncMock(return_value=False)
        channel = fake_channel()
        await self.cog._request_bot_decide(channel, "う")
        channel._anchor.delete.assert_awaited_once()
        self.assertFalse(self.cog._bot_turn_pending)
        self.assertIsNone(self.cog._bot_turn_task)

    async def test_second_request_while_pending_is_ignored(self):
        channel = fake_channel()
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog._request_bot_decide(channel, "う")
        await self.cog._request_bot_decide(channel, "う")
        self.assertEqual(self.relay.enqueue_task.await_count, 1)
        await self._await_bot_turn_task()


def fake_placeholder():
    return SimpleNamespace(id=555, edit=AsyncMock(return_value=None),
                           delete=AsyncMock(return_value=None),
                           add_reaction=AsyncMock(return_value=None))


class JudgeWatchTests(unittest.IsolatedAsyncioTestCase):
    """v0.3: ユーザー回答の科目判定（連携先Claude）の待ち受け。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test4"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.relay = fake_relay()
        self.bot.get_cog = lambda name: self.relay if name == "RelayBridge" else None
        self.cog = Shiritori(self.bot, store=store)
        self.cog._groq_json = AsyncMock(return_value={"kana": "さんすう"})
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "JUDGE_POLL_SECONDS", 0.01)
        self._patch_poll.start()

    def tearDown(self):
        self._patch_poll.stop()
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def _setup_answer(self, raw_content):
        """「算数」の回答を送り、判定返信のrawを用意する。"""
        msg = fake_message("算数")
        placeholder = fake_placeholder()
        msg.reply = AsyncMock(return_value=placeholder)
        raw = SimpleNamespace(
            id=888, content=raw_content,
            delete=AsyncMock(return_value=None))
        msg.channel.fetch_message = AsyncMock(return_value=raw)
        return msg, placeholder, raw

    async def _answer_and_await_judgement(self, raw_content):
        msg, placeholder, raw = self._setup_answer(raw_content)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog.on_message(msg)
        self.assertEqual(len(self.cog._judge_tasks), 1)
        await self.cog._judge_tasks[0]
        return msg, placeholder, raw

    async def test_ok_edits_placeholder(self):
        msg, placeholder, raw = await self._answer_and_await_judgement(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算や図形を扱う学問"}')
        # 目印は判定中の形式（科目・意味だけ「判定中」）で出ていた
        self.assertEqual(msg.reply.await_args_list[0].args[0],
                         format_judging("算数", "う"))
        # 目印が判定結果（意味つき）に編集され、✅ が付く。
        # 変わるのは科目・意味の行だけで、次は「う」からは変わらない
        placeholder.edit.assert_awaited_once()
        edited = placeholder.edit.await_args.kwargs["content"]
        self.assertEqual(
            edited, "## 算数\n科目：数学（理系）\n意味：数の計算や図形を扱う学問\n\n"
                    "# 次は「う」から\n"
                    "-# このメッセージに「ダウト」と返信して意図的な嘘を告発する\n"
                    "-# チャージ：10")
        placeholder.add_reaction.assert_awaited_once_with("✅")
        raw.delete.assert_awaited_once()
        # 仮記録の科目が補完される
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"], "数学")
        summary = self.cog.store.daily_summary()
        self.assertEqual(summary["42"]["subjects"], ["数学"])
        # 判定依頼は shiritori_judge で、Groqは読み変換だけに使われる
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[1], JUDGE_KIND)
        self.assertIn("算数", args[2])
        self.assertIn("さんすう", args[2])

    async def test_ok_sends_mention_message(self):
        msg, placeholder, raw = await self._answer_and_await_judgement(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算や図形を扱う学問"}')
        # 目印の編集とは別に、投稿者へのメンション付きで合格を送る
        msg.channel.send.assert_awaited_once_with(
            "<@42> ✅判定に合格しました\n意味に嘘が含まれていればダウト！")

    async def test_ok_from_saved_result_without_post(self):
        # /relay/result 経由：判定JSONはチャンネルに投稿されず、
        # 項目に保存された result から直接判定が適用される
        msg, placeholder, raw = self._setup_answer(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算や図形を扱う学問"}')
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False,
            "result": {"verdict": "ok", "subject": "数学",
                       "meaning": "数の計算や図形を扱う学問"}})
        await self.cog.on_message(msg)
        await self.cog._judge_tasks[0]
        placeholder.edit.assert_awaited_once()
        edited = placeholder.edit.await_args.kwargs["content"]
        self.assertEqual(
            edited, "## 算数\n科目：数学（理系）\n意味：数の計算や図形を扱う学問\n\n"
                    "# 次は「う」から\n"
                    "-# このメッセージに「ダウト」と返信して意図的な嘘を告発する\n"
                    "-# チャージ：10")
        placeholder.add_reaction.assert_awaited_once_with("✅")
        # 生投稿の読み取り・削除は行われない
        msg.channel.fetch_message.assert_not_awaited()
        raw.delete.assert_not_awaited()
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"],
                         "数学")

    async def test_ng_from_saved_result_string(self):
        # result が文字列（JSON文字列）でも判定が適用される
        msg, placeholder, raw = self._setup_answer(
            '{"verdict": "ng", "reason": "受験に出てこない言葉です"}')
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False,
            "result": '{"verdict": "ng", "reason": "受験に出てこない言葉です"}'})
        await self.cog.on_message(msg)
        await self.cog._judge_tasks[0]
        placeholder.delete.assert_awaited_once()
        summary = self.cog.store.daily_summary()
        self.assertEqual(summary["42"]["penalties"],
                         [{"term": "さんすう", "reason": "受験に出てこない言葉です"}])
        msg.channel.fetch_message.assert_not_awaited()
        raw.delete.assert_not_awaited()

    async def test_ng_sends_new_message_and_records_penalty(self):
        msg, placeholder, raw = await self._answer_and_await_judgement(
            '{"verdict": "ng", "reason": "受験に出てこない言葉です"}')
        # 目印は消され、❌ のメッセージが新たに送られる
        placeholder.delete.assert_awaited_once()
        placeholder.edit.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 2)
        ng_text = msg.reply.await_args_list[1].args[0]
        self.assertIn('❌ 「さんすう」', ng_text)
        self.assertIn("受験に出てこない言葉です", ng_text)
        # 21時の減点対象として記録され、重複チェックの記録は残る
        summary = self.cog.store.daily_summary()
        self.assertEqual(summary["42"]["penalties"],
                         [{"term": "さんすう", "reason": "受験に出てこない言葉です"}])
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))
        # しりとりは進んだまま（巻き戻さない）
        self.assertEqual(self.cog.store.data["last_term"], "さんすう")

    async def test_ng_sends_no_mention_message(self):
        msg, placeholder, raw = await self._answer_and_await_judgement(
            '{"verdict": "ng", "reason": "受験に出てこない言葉です"}')
        msg.channel.send.assert_not_awaited()

    async def test_no_reply_leaves_placeholder(self):
        msg, placeholder, raw = self._setup_answer(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog.on_message(msg)
        task = self.cog._judge_tasks[0]
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        # 何もしない：目印はそのまま、判定文も ❌ も出ない
        placeholder.edit.assert_not_awaited()
        placeholder.delete.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 1)
        # 判定中の形式の目印がそのまま残る
        self.assertEqual(msg.reply.await_args_list[0].args[0],
                         format_judging("算数", "う"))
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))

    async def test_invalid_reply_does_nothing(self):
        msg, placeholder, raw = await self._answer_and_await_judgement(
            "判定できません")
        placeholder.edit.assert_not_awaited()
        placeholder.delete.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 1)

    async def test_relay_disabled_leaves_placeholder(self):
        self.relay.enabled = False
        msg, placeholder, raw = self._setup_answer(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        await self.cog.on_message(msg)
        self.relay.enqueue_task.assert_not_awaited()
        self.assertEqual(self.cog._judge_tasks, [])
        self.assertEqual(msg.reply.await_count, 1)

    async def test_enqueue_failure_leaves_placeholder(self):
        self.relay.enqueue_task = AsyncMock(return_value=False)
        msg, placeholder, raw = self._setup_answer(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        await self.cog.on_message(msg)
        self.assertEqual(self.cog._judge_tasks, [])
        self.assertEqual(msg.reply.await_count, 1)


class SelfJudgeWatchTests(unittest.IsolatedAsyncioTestCase):
    """Bot自身の用語の科目判定（連携先Claude）の待ち受け。

    ユーザー回答と同じ流れ。Groqは読み変換だけ、科目判定は
    連携先Claude。判定でダメでも減点はしない（Botに好感度はない）。
    """

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test5"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.relay = fake_relay()
        self.bot.get_cog = lambda name: self.relay if name == "RelayBridge" else None
        self.cog = Shiritori(self.bot, store=store)
        self.cog._groq_json = AsyncMock(return_value={"kana": "さんすう"})
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "JUDGE_POLL_SECONDS", 0.01)
        self._patch_poll.start()

    def tearDown(self):
        self._patch_poll.stop()
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def _setup_self_term(self, raw_content):
        """Bot名義で「算数」の用語を送り、判定返信のrawを用意する。"""
        msg = fake_message("算数", author_id=1)
        msg.author.bot = True
        placeholder = fake_placeholder()
        msg.reply = AsyncMock(return_value=placeholder)
        raw = SimpleNamespace(
            id=888, content=raw_content,
            delete=AsyncMock(return_value=None))
        msg.channel.fetch_message = AsyncMock(return_value=raw)
        return msg, placeholder, raw

    async def _self_term_and_await_judgement(self, raw_content):
        msg, placeholder, raw = self._setup_self_term(raw_content)
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": False, "result_message_id": "888"})
        await self.cog.on_message(msg)
        self.assertEqual(len(self.cog._judge_tasks), 1)
        await self.cog._judge_tasks[0]
        return msg, placeholder, raw

    async def test_ok_edits_placeholder_and_fills_subject(self):
        msg, placeholder, raw = await self._self_term_and_await_judgement(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算や図形を扱う学問"}')
        # 目印は判定中の形式（科目・意味だけ「判定中」）で出ていた
        self.assertEqual(msg.reply.await_args_list[0].args[0],
                         format_judging("算数", "う"))
        # 目印が判定結果（意味つき）に編集され、✅ が付く。
        # 変わるのは科目・意味の行だけで、次は「う」からは変わらない
        placeholder.edit.assert_awaited_once()
        edited = placeholder.edit.await_args.kwargs["content"]
        self.assertEqual(
            edited, "## 算数\n科目：数学（理系）\n意味：数の計算や図形を扱う学問\n\n"
                    "# 次は「う」から\n"
                    "-# このメッセージに「ダウト」と返信して意図的な嘘を告発する")
        placeholder.add_reaction.assert_awaited_once_with("✅")
        raw.delete.assert_awaited_once()
        # 仮記録の科目が補完される
        self.assertEqual(self.cog.store.data["words"]["さんすう"]["subject"], "数学")
        self.assertTrue(self.cog.store.data["last_by_bot"])
        # Botの用語は daily 記録に入らない（好感度判定の対象外）
        self.assertEqual(self.cog.store.daily_summary(), {})
        # 判定依頼は shiritori_judge で、分野は「Bot」
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[1], JUDGE_KIND)
        self.assertIn("算数", args[2])
        self.assertIn("さんすう", args[2])
        self.assertIn("Bot", args[2])
        self.assertIn("Bot自身の用語です", args[2])

    async def test_ok_sends_no_mention_message_for_bot_term(self):
        msg, placeholder, raw = await self._self_term_and_await_judgement(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算や図形を扱う学問"}')
        # Bot自身の用語では、投稿者（Bot自身）へのメンションは送らない
        msg.channel.send.assert_not_awaited()

    async def test_ok_mention_message_is_not_judged_as_answer(self):
        # PR #89 の合格メンション自体が Botの用語回答として判定されないこと。
        # 修正前は is_bot_output がこの文面を弾かず、_handle_self_term に
        # 入って読み解決・仮記録・判定依頼まで進んでいた。
        msg = fake_message(
            "<@42> ✅判定に合格しました\n意味に嘘が含まれていればダウト！",
            author_id=1)
        msg.author.bot = True
        await self.cog.on_message(msg)
        msg.add_reaction.assert_not_awaited()
        msg.reply.assert_not_awaited()
        self.assertEqual(self.cog._judge_tasks, [])
        self.assertIsNone(self.cog.store.data.get("last_term"))

    async def test_ng_sends_new_message_without_penalty(self):
        msg, placeholder, raw = await self._self_term_and_await_judgement(
            '{"verdict": "ng", "reason": "受験に出てこない言葉です"}')
        # 目印は消され、❌ のメッセージが新たに送られる
        placeholder.delete.assert_awaited_once()
        placeholder.edit.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 2)
        ng_text = msg.reply.await_args_list[1].args[0]
        self.assertIn('❌ 「さんすう」', ng_text)
        self.assertIn("受験に出てこない言葉です", ng_text)
        # Botの用語は減点しない。重複チェックの記録は残る
        self.assertEqual(self.cog.store.daily_summary(), {})
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))
        # しりとりは進んだまま（巻き戻さない）
        self.assertEqual(self.cog.store.data["last_term"], "さんすう")

    async def test_no_reply_leaves_placeholder(self):
        msg, placeholder, raw = self._setup_self_term(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        self.relay.queue.get = AsyncMock(return_value={"state": "pending"})
        await self.cog.on_message(msg)
        task = self.cog._judge_tasks[0]
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        # 何もしない：目印はそのまま、判定文も ❌ も出ない
        placeholder.edit.assert_not_awaited()
        placeholder.delete.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 1)
        # 判定中の形式の目印がそのまま残る
        self.assertEqual(msg.reply.await_args_list[0].args[0],
                         format_judging("算数", "う"))
        self.assertTrue(self.cog.store.is_duplicate("さんすう"))

    async def test_invalid_reply_does_nothing(self):
        msg, placeholder, raw = await self._self_term_and_await_judgement(
            "判定できません")
        placeholder.edit.assert_not_awaited()
        placeholder.delete.assert_not_awaited()
        self.assertEqual(msg.reply.await_count, 1)

    async def test_relay_disabled_leaves_placeholder(self):
        self.relay.enabled = False
        msg, placeholder, raw = self._setup_self_term(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        await self.cog.on_message(msg)
        self.relay.enqueue_task.assert_not_awaited()
        self.assertEqual(self.cog._judge_tasks, [])
        self.assertEqual(msg.reply.await_count, 1)

    async def test_enqueue_failure_leaves_placeholder(self):
        self.relay.enqueue_task = AsyncMock(return_value=False)
        msg, placeholder, raw = self._setup_self_term(
            '{"verdict": "ok", "subject": "数学", "meaning": "数の計算"}')
        await self.cog.on_message(msg)
        self.assertEqual(self.cog._judge_tasks, [])
        self.assertEqual(msg.reply.await_count, 1)


def fake_interaction(admin=True):
    perms = SimpleNamespace(administrator=admin)
    user = SimpleNamespace(id=99, guild_permissions=perms)
    response = SimpleNamespace(send_message=AsyncMock(return_value=None))
    return SimpleNamespace(user=user, response=response)


class DailyAffinityTests(unittest.IsolatedAsyncioTestCase):
    """毎日の好感度判定（21時・知人のMuse）の自動送信と管理者コマンド。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test6"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.channel = fake_channel()
        self.bot.get_channel = lambda channel_id: self.channel
        self.bot.fetch_channel = AsyncMock(return_value=self.channel)
        self.bot.wait_until_ready = AsyncMock(return_value=None)
        self.relay = fake_relay()
        self.bot.get_cog = lambda name: self.relay if name == "RelayBridge" else None
        self.cog = Shiritori(self.bot, store=store)
        self.cog._groq_json = AsyncMock(return_value={"kana": "さんすう"})
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "DAILY_WATCH_POLL_SECONDS", 0.01)
        self._patch_poll.start()
        self._patch_timeout = unittest.mock.patch.object(
            shiritori_mod, "DAILY_WATCH_TIMEOUT_SECONDS", 0.05)
        self._patch_timeout.start()

    def tearDown(self):
        self._patch_poll.stop()
        self._patch_timeout.stop()
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def _seed_day(self, day="2026-12-10"):
        """その日の送信記録を作る（文系ユーザーの数学用語＋ダメな用語1件）。"""
        when = datetime.fromisoformat(f"{day}T12:00:00+09:00")
        self.cog.store.set_field(42, "文系")
        self.cog.store.record_word("さんすう", "算数", "数学", 42, now=when)
        self.cog.store.record_penalty(42, "へんなことば",
                                      "受験に出てこない言葉です", now=when)

    async def _await_watch_tasks(self):
        for task in list(self.cog._daily_watch_tasks):
            await task

    def test_task_content_has_date_users_and_penalties(self):
        summary = {"42": {"field": "文系", "subjects": ["数学"],
                          "terms": ["さんすう"],
                          "penalties": [{"term": "へんなことば",
                                         "reason": "受験に出てこない言葉です"}]}}
        content = build_daily_affinity_task_content("2026-12-10", summary)
        self.assertIn("対象日: 2026-12-10", content)
        self.assertIn("<@42>", content)
        self.assertIn("文系", content)
        self.assertIn("数学", content)
        self.assertIn("さんすう", content)
        self.assertIn("へんなことば", content)
        self.assertIn("受験に出てこない言葉です", content)
        # 判定ルールと反映方法が本文自体に書かれている
        self.assertIn("しりとり 2026-12-10分", content)
        self.assertIn("±200", content)
        self.assertIn("/relay/affinity-adjust", content)
        self.assertIn("/relay/result", content)
        self.assertIn("/relay/silent", content)
        self.assertIn("/relay/reply は使わないでください", content)

    async def test_send_sends_and_marks_sent(self):
        self._seed_day()
        status = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="auto")
        self.assertEqual(status, "sent")
        self.channel.send.assert_awaited_once()
        self.assertIn("21時の好感度判定",
                      self.channel.send.await_args.args[0])
        self.relay.enqueue_task.assert_awaited_once()
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[0], self.channel._anchor)
        self.assertEqual(args[1], DAILY_KIND)
        self.assertIn("2026-12-10", args[2])
        self.assertIn("<@42>", args[2])
        self.assertTrue(
            self.cog.store.is_daily_affinity_sent("2026-12-10"))
        # 待ち受けはタイムアウトでアンカーを消し、遅れてきた増減を止める
        await self._await_watch_tasks()
        self.relay.mark_fallback_done.assert_awaited_once_with(777)
        self.channel._anchor.delete.assert_awaited_once()

    async def test_send_empty_day_sends_nothing(self):
        status = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="auto")
        self.assertEqual(status, "empty")
        self.channel.send.assert_not_awaited()
        self.relay.enqueue_task.assert_not_awaited()
        self.assertFalse(
            self.cog.store.is_daily_affinity_sent("2026-12-10"))

    async def test_send_twice_is_blocked(self):
        self._seed_day()
        first = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="auto")
        second = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="command")
        self.assertEqual(first, "sent")
        self.assertEqual(second, "already_sent")
        self.assertEqual(self.relay.enqueue_task.await_count, 1)
        await self._await_watch_tasks()

    async def test_send_no_relay_sends_nothing(self):
        self._seed_day()
        self.relay.enabled = False
        status = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="auto")
        self.assertEqual(status, "no_relay")
        self.channel.send.assert_not_awaited()
        self.relay.enqueue_task.assert_not_awaited()
        self.assertFalse(
            self.cog.store.is_daily_affinity_sent("2026-12-10"))

    async def test_send_enqueue_failure_is_not_marked(self):
        self._seed_day()
        self.relay.enqueue_task = AsyncMock(return_value=False)
        status = await self.cog._send_daily_affinity(
            date(2026, 12, 10), via="auto")
        self.assertEqual(status, "failed")
        self.channel._anchor.delete.assert_awaited_once()
        self.assertFalse(
            self.cog.store.is_daily_affinity_sent("2026-12-10"))
        self.assertEqual(self.cog._daily_watch_tasks, [])

    async def test_watch_done_deletes_anchor_without_fallback(self):
        self._seed_day()
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "result": {"adjusted": ["42"]}})
        await self.cog._send_daily_affinity(date(2026, 12, 10), via="auto")
        await self._await_watch_tasks()
        self.channel._anchor.delete.assert_awaited_once()
        self.relay.mark_fallback_done.assert_not_awaited()

    async def test_watch_silent_deletes_anchor_without_fallback(self):
        self._seed_day()
        self.relay.queue.get = AsyncMock(return_value={
            "state": "done", "silent": True})
        await self.cog._send_daily_affinity(date(2026, 12, 10), via="auto")
        await self._await_watch_tasks()
        self.channel._anchor.delete.assert_awaited_once()
        self.relay.mark_fallback_done.assert_not_awaited()

    async def _call_command(self, interaction, day=None):
        await self.cog.shiritori_daily_affinity.callback(
            self.cog, interaction, day=day)

    async def test_command_non_admin_sends_nothing(self):
        self._seed_day()
        interaction = fake_interaction(admin=False)
        await self._call_command(interaction, day="2026-12-10")
        self.relay.enqueue_task.assert_not_awaited()
        interaction.response.send_message.assert_awaited_once()
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("管理者だけが使えます", args[0])
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_command_admin_sends_today(self):
        self._seed_day()
        interaction = fake_interaction(admin=True)
        await self._call_command(interaction, day="2026-12-10")
        self.relay.enqueue_task.assert_awaited_once()
        args = self.relay.enqueue_task.await_args.args
        self.assertEqual(args[1], DAILY_KIND)
        interaction.response.send_message.assert_awaited_once()
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("送りました", args[0])
        self.assertTrue(kwargs.get("ephemeral"))
        await self._await_watch_tasks()

    async def test_command_admin_already_sent_is_not_resent(self):
        self._seed_day()
        first = fake_interaction(admin=True)
        await self._call_command(first, day="2026-12-10")
        second = fake_interaction(admin=True)
        await self._call_command(second, day="2026-12-10")
        self.assertEqual(self.relay.enqueue_task.await_count, 1)
        args, kwargs = second.response.send_message.await_args
        self.assertIn("すでに送信済みです", args[0])
        self.assertTrue(kwargs.get("ephemeral"))
        await self._await_watch_tasks()

    async def test_command_admin_empty_day(self):
        interaction = fake_interaction(admin=True)
        await self._call_command(interaction, day="2026-12-10")
        self.relay.enqueue_task.assert_not_awaited()
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("送信記録がないため送りませんでした", args[0])
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_command_admin_bad_date(self):
        self._seed_day()
        interaction = fake_interaction(admin=True)
        await self._call_command(interaction, day="12/10")
        self.relay.enqueue_task.assert_not_awaited()
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("YYYY-MM-DD", args[0])
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_command_admin_past_day(self):
        self._seed_day(day="2026-12-09")
        interaction = fake_interaction(admin=True)
        await self._call_command(interaction, day="2026-12-09")
        self.relay.enqueue_task.assert_awaited_once()
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("2026-12-09分の好感度判定を送りました", args[0])
        await self._await_watch_tasks()



class BunriCommandTests(unittest.IsolatedAsyncioTestCase):
    """/shiritori bunri で文系／理系を選択・変更できる。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test7"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.cog = Shiritori(fake_bot(), store=store)

    def tearDown(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    async def _call(self, interaction, field=None):
        choice = (None if field is None
                  else SimpleNamespace(name=field, value=field))
        await self.cog.shiritori_bunri.callback(
            self.cog, interaction, field=choice)

    async def test_register_unregistered_user(self):
        interaction = fake_interaction()
        await self._call(interaction, field="理系")
        self.assertEqual(self.cog.store.field_of_user(99), "理系")
        self.assertFalse(self.cog.store.needs_survey(99))
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("理系で登録しました", args[0])
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_change_field(self):
        self.cog.store.set_field(99, "文系")
        interaction = fake_interaction()
        await self._call(interaction, field="理系")
        self.assertEqual(self.cog.store.field_of_user(99), "理系")
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("文系から理系に変更しました", args[0])
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_same_field_keeps_registration(self):
        self.cog.store.set_field(99, "文系")
        interaction = fake_interaction()
        await self._call(interaction, field="文系")
        args, _ = interaction.response.send_message.await_args
        self.assertIn("文系のままです", args[0])

    async def test_no_field_shows_current(self):
        interaction = fake_interaction()
        await self._call(interaction)
        args, kwargs = interaction.response.send_message.await_args
        self.assertIn("まだ未登録です", args[0])
        self.assertTrue(kwargs.get("ephemeral"))
        self.cog.store.set_field(99, "文系")
        interaction = fake_interaction()
        await self._call(interaction)
        args, _ = interaction.response.send_message.await_args
        self.assertIn("現在の登録は文系です", args[0])

    async def test_registered_field_reflects_in_daily_summary(self):
        interaction = fake_interaction()
        await self._call(interaction, field="文系")
        when = datetime.fromisoformat("2026-12-10T12:00:00+09:00")
        self.cog.store.record_word("さんすう", "算数", "数学", 99, now=when)
        summary = self.cog.store.daily_summary("2026-12-10")
        self.assertEqual(summary["99"]["field"], "文系")



class AllinParseTests(unittest.TestCase):
    """オールイン発動の検知と科目の略称・表記ゆれ。"""

    def test_subject_aliases(self):
        cases = {
            "オールイン 数学": "数学", "オールイン数": "数学",
            "数でオールベット": "数学", "オールイン 物": "物理",
            "オールベット化学": "化学", "化でオールイン": "化学",
            "オールイン 生": "生物", "オールイン 地学": "地学",
            "オールイン 地理": "地理", "オールイン 国": "国語",
            "英でオールイン": "英語", "オールイン 日史": "日本史",
            "オールイン世界史": "世界史", "世史でオールベット": "世界史",
            "オールイン 公民": "公民", "オールイン 政経": "公民",
            "オールイン 情報": "情報", "情報Iでオールベット": "情報",
            "オールイン 音楽": "音楽", "オールイン美術": "美術",
            "書道でオールベット": "書道", "オールイン 工芸": "工芸",
            "オールイン 芸術": "芸術", "オールイン 保健体育": "保健体育",
            "保体でオールイン": "保健体育", "オールイン 保健": "保健",
            "オールイン 体育": "体育", "オールイン 家庭科": "家庭",
            "技術でオールベット": "技術",
        }
        for text, subject in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_allin_request(text),
                                 {"subject": subject, "ambiguous": False})

    def test_subject_unspecified_or_ambiguous(self):
        self.assertEqual(parse_allin_request("オールイン"),
                         {"subject": None, "ambiguous": False})
        # 「地」だけでは地学／地理のどちらか特定できない
        self.assertEqual(parse_allin_request("オールイン 地"),
                         {"subject": None, "ambiguous": True})
        self.assertEqual(parse_allin_request("オールイン 数学と物理"),
                         {"subject": None, "ambiguous": True})

    def test_allin_task_content_thinking_and_strict(self):
        gen = build_allin_task_content(build_allin_payload(
            1, "音楽", "お", 50, "文系", []))
        self.assertIn("思考問題", gen)
        self.assertIn("定義や意味をそのまま答えさせるのではなく", gen)
        ans = build_allin_answer_task_content(build_allin_answer_payload(
            {"user_id": 1, "subject": "数学", "term": "微分係数",
             "reading": "びぶんけいすう", "meaning": "意味",
             "question": "問題", "charge": 50}, "回答"))
        self.assertIn("厳しく採点", ans)
        self.assertIn("結論だけで理由が無い回答は最大 0.8", ans)

    def test_not_allin_post(self):
        self.assertIsNone(parse_allin_request("さんすう"))
        self.assertIsNone(parse_allin_request("数学"))
        # 長い説明文の中の言及では発動しない
        self.assertIsNone(parse_allin_request(
            "オールインはチャージを全て賭けて数学の代打用語に挑む"
            "仕組みらしいけど、みんなはどう思う？自分は面白いと思う"))


class AllinChargeTests(unittest.TestCase):
    def test_charge_by_difficulty(self):
        self.assertEqual(charge_for_difficulty("basic"), 5)
        self.assertEqual(charge_for_difficulty("standard"), 10)
        self.assertEqual(charge_for_difficulty("hard"), 20)
        self.assertEqual(charge_for_difficulty("基礎"), 5)
        self.assertEqual(charge_for_difficulty("難問"), 20)
        # difficulty が無い旧判定・知らない値は標準扱い
        self.assertEqual(charge_for_difficulty(None), 10)
        self.assertEqual(charge_for_difficulty(""), 10)
        self.assertEqual(charge_for_difficulty("unknown"), 10)

    def test_parse_judge_reply_difficulty(self):
        r = parse_judge_reply(
            '{"verdict": "ok", "subject": "数学", "difficulty": "hard"}')
        self.assertEqual(r["difficulty"], "hard")
        r = parse_judge_reply('{"verdict": "ok", "subject": "数学"}')
        self.assertEqual(r["difficulty"], "standard")

    def test_delta_from_score(self):
        self.assertEqual(allin_delta(35, {"score": 2.0}), 70)
        self.assertEqual(allin_delta(35, {"score": -1.5}), -53)  # 四捨五入
        self.assertEqual(allin_delta(10, {"score": 0.5}), 5)
        self.assertEqual(allin_delta(10, {"score": 0}), 0)
        # 範囲外の score は切り取る
        self.assertEqual(allin_delta(10, {"score": 99}), 20)
        self.assertEqual(allin_delta(10, {"score": -99}), -15)

    def test_delta_from_delta(self):
        self.assertEqual(allin_delta(35, {"delta": 12}), 12)
        self.assertEqual(allin_delta(35, {"delta": 999}), 70)
        self.assertEqual(allin_delta(35, {"delta": -999}), -53)
        # score があればそちらを優先する
        self.assertEqual(allin_delta(10, {"score": 1.0, "delta": -5}), 10)
        self.assertIsNone(allin_delta(10, {"comment": "だけ"}))
        self.assertIsNone(allin_delta(10, {}))

    def test_max_and_expiry(self):
        self.assertEqual(allin_max_plus(35), 70)
        self.assertEqual(allin_max_minus(35), 53)
        self.assertEqual(allin_expiry_penalty(35), 18)
        self.assertEqual(allin_expiry_penalty(10), 5)


class AllinFormatTests(unittest.TestCase):
    def test_start(self):
        self.assertEqual(format_allin_start(42, 35, "数学"),
                         "# ALL IN\n<@42> がチャージ35を全て賭けた！\n科目：数学")

    def test_judged_hides_meaning(self):
        text = format_allin_judged("渦", "数学", "ず", "渦とは何か説明せよ", 35)
        self.assertEqual(
            text, "## 渦\n科目：数学\n意味：？？？\n次は「ず」から\n"
                  "-# オールイン問題：渦とは何か説明せよ"
                  "（30分以内にリプライで回答）\n"
                  "-# 正解で最大+70、不正解で最大-53")
        self.assertNotIn("ダウト", text)

    def test_result(self):
        self.assertEqual(
            format_allin_result(42, 70, "回転する流れ", "完璧"),
            "# ALL IN SUCCEEDED\n<@42> 正解！好感度+70\n"
            "意味：回転する流れ\n完璧")
        self.assertEqual(
            format_allin_result(42, -53, "回転する流れ"),
            "# ALL IN FAILED\n<@42> 不正解…好感度-53\n意味：回転する流れ")
        self.assertIn("好感度±0", format_allin_result(42, 0, "意味"))

    def test_expired_and_refund(self):
        self.assertEqual(
            format_allin_expired(42, 18, "回転する流れ"),
            "# ALL IN FAILED\n<@42> 時間切れ…好感度-18\n意味：回転する流れ")
        self.assertIn("チャージ35を返還しました",
                      format_allin_refund(42, 35, "不成立です。"))

    def test_judged_with_charge(self):
        text = format_judged_with_meaning(
            "算数", "数学", "数の計算", "う", charge=25)
        self.assertTrue(text.endswith("-# チャージ：25"))


class AllinRelayFormatTests(unittest.TestCase):
    def test_payload_and_content(self):
        payload = build_allin_payload(42, "数学", "う", 35, "文系",
                                      ["さんすう"])
        self.assertEqual(payload["user_id"], "42")
        self.assertEqual(payload["start_kana"], "う")
        self.assertEqual(payload["charge"], 35)
        content = build_allin_task_content(payload)
        self.assertIn("数学", content)
        self.assertIn("POST /relay/result", content)
        self.assertIn('"term"', content)
        self.assertIn('"question"', content)
        self.assertIn("さんすう", content)

    def test_parse_reply(self):
        r = parse_allin_reply(
            '{"term": "渦", "reading": "うず", "subject": "数学", '
            '"meaning": "回転する流れ", "question": "渦を説明せよ"}')
        self.assertEqual(r["term"], "渦")
        self.assertEqual(r["reading"], "うず")
        self.assertEqual(parse_allin_reply('{"term": "渦"}'), {})
        self.assertEqual(parse_allin_reply("渦"), {})

    def test_answer_payload_and_parse(self):
        state = {"user_id": "42", "subject": "数学", "term": "渦",
                 "reading": "うず", "meaning": "回転する流れ",
                 "question": "渦を説明せよ", "charge": 35}
        payload = build_allin_answer_payload(state, "回る流れ")
        self.assertEqual(payload["max_plus"], 70)
        self.assertEqual(payload["max_minus"], 53)
        content = build_allin_answer_task_content(payload)
        self.assertIn("回る流れ", content)
        self.assertIn('"score"', content)
        self.assertEqual(parse_allin_answer_reply(
            '{"score": 1.8, "comment": "よい"}'),
            {"score": 1.8, "comment": "よい"})
        self.assertEqual(parse_allin_answer_reply('{"comment": "だけ"}'), {})


class AllinStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test8"
        self.tmp.mkdir(exist_ok=True)
        self.store = ShiritoriStore(self.tmp / "state.json",
                                    self.tmp / "state_backup.json")

    def tearDown(self):
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def test_charge_add_and_spend(self):
        self.assertEqual(self.store.charge_of(42), 0)
        self.assertEqual(self.store.add_charge(42, 10), 10)
        self.assertEqual(self.store.add_charge(42, 20), 30)
        self.assertEqual(self.store.spend_all_charge(42), 30)
        self.assertEqual(self.store.charge_of(42), 0)

    def test_set_field_keeps_charge(self):
        self.store.add_charge(42, 15)
        self.store.set_field(42, "文系")
        self.assertEqual(self.store.charge_of(42), 15)
        self.assertEqual(self.store.field_of_user(42), "文系")

    def test_allin_state_persists(self):
        state = {"user_id": "42", "subject": "数学", "charge": 35,
                 "stage": "waiting_answer"}
        self.store.set_allin_state(state)
        reloaded = ShiritoriStore(self.tmp / "state.json",
                                  self.tmp / "state_backup.json")
        self.assertEqual(reloaded.allin_state()["charge"], 35)
        reloaded.set_allin_state(None)
        self.assertIsNone(reloaded.allin_state())


class AllinFlowTests(unittest.IsolatedAsyncioTestCase):
    """発動→代打判定文→回答→採点の通しと境界ケース。"""

    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / "tmp_shiritori_test9"
        self.tmp.mkdir(exist_ok=True)
        store = ShiritoriStore(self.tmp / "state.json",
                               self.tmp / "state_backup.json")
        self.bot = fake_bot()
        self.relay = fake_relay()
        self.affinity = SimpleNamespace(
            adjust_by_relay=unittest.mock.Mock(return_value=(0, 0)))
        self.bot.get_cog = lambda name: (
            self.relay if name == "RelayBridge"
            else self.affinity if name == "Affinity" else None)
        self.cog = Shiritori(self.bot, store=store)
        self._patch_poll = unittest.mock.patch.object(
            shiritori_mod, "ALLIN_POLL_SECONDS", 0.01)
        self._patch_poll.start()
        self.queue_items = {}

        async def queue_get(event_id):
            return self.queue_items.get(str(event_id))
        self.relay.queue.get = queue_get
        self.sent = []

        async def channel_send(text, **kwargs):
            anchor = SimpleNamespace(
                id=900 + len(self.sent), content=text,
                delete=AsyncMock(return_value=None),
                add_reaction=AsyncMock(return_value=None))
            self.sent.append(anchor)
            return anchor
        self.channel_send = channel_send

    async def asyncTearDown(self):
        for task in self.cog._allin_tasks:
            task.cancel()
        await asyncio.gather(*self.cog._allin_tasks,
                             return_exceptions=True)
        self._patch_poll.stop()
        for p in self.tmp.iterdir():
            p.unlink()
        self.tmp.rmdir()

    def _trigger_message(self, text="オールイン 数", author_id=42):
        msg = fake_message(text, author_id=author_id)
        msg.id = 100
        msg.channel.send = self.channel_send
        return msg

    async def _start_allin(self, charge=35):
        self.cog.store.set_field(42, "文系")
        self.cog.store.add_charge(42, charge)
        self.cog.store.data["last_term"] = "さんすう"  # 次は「う」から
        msg = self._trigger_message()
        await self.cog.on_message(msg)
        return msg

    def _generation_result(self, **overrides):
        result = {"term": "渦", "reading": "うず", "subject": "数学",
                  "meaning": "回転する流れ", "question": "渦とは何か説明せよ"}
        result.update(overrides)
        return {"state": "done", "silent": False, "result": result}

    async def _await_generation(self):
        await self.cog._allin_tasks[0]

    async def test_full_flow_success(self):
        await self._start_allin()
        # チャージ全消費、生成依頼は shiritori_allin + payload
        self.assertEqual(self.cog.store.charge_of(42), 0)
        args, kwargs = self.relay.enqueue_task.await_args
        self.assertEqual(args[1], ALLIN_KIND)
        self.assertEqual(kwargs["payload"]["subject"], "数学")
        self.assertEqual(kwargs["payload"]["start_kana"], "う")
        self.assertEqual(kwargs["payload"]["charge"], 35)
        self.assertEqual(kwargs["payload"]["field"], "文系")
        self.assertEqual(self.sent[0].content,
                         "# ALL IN\n<@42> がチャージ35を全て賭けた！\n科目：数学")
        self.queue_items[str(self.sent[0].id)] = self._generation_result()
        await self._await_generation()
        judged = self.sent[1]
        self.assertIn("## 渦", judged.content)
        self.assertIn("意味：？？？", judged.content)
        self.assertIn("次は「ず」から", judged.content)
        self.assertIn("正解で最大+70、不正解で最大-53", judged.content)
        self.assertTrue(self.cog.store.is_duplicate("うず"))
        self.assertEqual(self.cog.store.data["last_term"], "うず")
        # 代打用語は21時の好感度判定に入れない
        self.assertEqual(self.cog.store.daily_summary(), {})
        state = self.cog.store.allin_state()
        self.assertEqual(state["stage"], "waiting_answer")

        # 他人の回答と本人のダウトは無効
        other = fake_message("回る流れ", author_id=43)
        other.id = 1001
        other.reference = SimpleNamespace(message_id=judged.id)
        other.channel.send = self.channel_send
        await self.cog.on_message(other)
        doubt = fake_message("ダウト", author_id=42)
        doubt.id = 1002
        doubt.reference = SimpleNamespace(message_id=judged.id)
        doubt.channel.send = self.channel_send
        await self.cog.on_message(doubt)
        self.assertEqual(self.cog.store.allin_state()["stage"],
                         "waiting_answer")
        self.assertEqual(self.relay.enqueue_task.await_count, 1)

        # 本人の回答で採点依頼（shiritori_allin_answer）
        answer = fake_message("回転する流れのこと", author_id=42)
        answer.id = 1003
        answer.reference = SimpleNamespace(message_id=judged.id)
        answer.channel.send = self.channel_send
        answer.created_at = datetime.now(JST)
        await self.cog.on_message(answer)
        args, kwargs = self.relay.enqueue_task.await_args
        self.assertEqual(args[1], ALLIN_ANSWER_KIND)
        self.assertEqual(kwargs["payload"]["answer"], "回転する流れのこと")
        self.assertEqual(kwargs["payload"]["charge"], 35)
        self.queue_items["1003"] = {
            "state": "done", "silent": False,
            "result": {"score": 2.0, "comment": "完璧"}}
        await self.cog._allin_tasks[-1]
        self.affinity.adjust_by_relay.assert_called_once()
        self.assertEqual(
            self.affinity.adjust_by_relay.call_args.args[1], 70)
        self.assertIn("# ALL IN SUCCEEDED", self.sent[-1].content)
        self.assertIn("好感度+70", self.sent[-1].content)
        self.assertIn("意味：回転する流れ", self.sent[-1].content)
        self.assertIsNone(self.cog.store.allin_state())

    async def test_full_flow_failure(self):
        await self._start_allin(charge=10)
        self.queue_items[str(self.sent[0].id)] = self._generation_result()
        await self._await_generation()
        judged = self.sent[1]
        answer = fake_message("分からない", author_id=42)
        answer.id = 1003
        answer.reference = SimpleNamespace(message_id=judged.id)
        answer.channel.send = self.channel_send
        answer.created_at = datetime.now(JST)
        await self.cog.on_message(answer)
        self.queue_items["1003"] = {
            "state": "done", "silent": False,
            "result": {"score": -1.5, "comment": "残念"}}
        await self.cog._allin_tasks[-1]
        self.assertEqual(
            self.affinity.adjust_by_relay.call_args.args[1], -15)
        self.assertIn("# ALL IN FAILED", self.sent[-1].content)
        self.assertIn("好感度-15", self.sent[-1].content)

    async def test_no_charge_and_no_subject(self):
        msg = self._trigger_message()
        await self.cog.on_message(msg)
        self.assertIn("チャージがありません",
                      msg.reply.await_args.args[0])
        self.relay.enqueue_task.assert_not_awaited()
        self.cog.store.add_charge(42, 10)
        msg = self._trigger_message("オールイン")
        await self.cog.on_message(msg)
        self.assertIn("科目が特定できません", msg.reply.await_args.args[0])
        self.assertEqual(self.cog.store.charge_of(42), 10)

    async def test_second_trigger_while_active(self):
        await self._start_allin()
        self.cog.store.add_charge(43, 10)
        msg = self._trigger_message("オールイン 物理", author_id=43)
        await self.cog.on_message(msg)
        self.assertIn("進行中です", msg.reply.await_args.args[0])
        self.assertEqual(self.cog.store.charge_of(43), 10)

    async def test_generation_retry_then_success(self):
        await self._start_allin()
        # 開始文字不一致は再依頼される
        self.queue_items[str(self.sent[0].id)] = self._generation_result(
            term="算数", reading="さんすう")
        async def later_valid():
            await asyncio.sleep(0.05)
            for anchor in self.sent:
                if str(anchor.id) not in self.queue_items:
                    self.queue_items[str(anchor.id)] = \
                        self._generation_result()
        task = asyncio.create_task(later_valid())
        await self._await_generation()
        await task
        self.assertEqual(self.relay.enqueue_task.await_count, 2)
        self.assertIn("## 渦", self.sent[-1].content)
        self.assertEqual(self.cog.store.allin_state()["stage"],
                         "waiting_answer")

    async def test_generation_silent_refunds(self):
        await self._start_allin()
        self.queue_items[str(self.sent[0].id)] = {
            "state": "done", "silent": True}
        await self._await_generation()
        self.assertEqual(self.cog.store.charge_of(42), 35)
        self.assertIsNone(self.cog.store.allin_state())
        self.assertIn("返還しました", self.sent[-1].content)

    async def test_generation_invalid_three_times_refunds(self):
        await self._start_allin()
        async def always_invalid():
            for _ in range(50):
                for anchor in list(self.sent):
                    if str(anchor.id) not in self.queue_items:
                        self.queue_items[str(anchor.id)] = \
                            self._generation_result(
                                term="算数", reading="さんすう")
                await asyncio.sleep(0.01)
        task = asyncio.create_task(always_invalid())
        await self._await_generation()
        task.cancel()
        self.assertEqual(self.relay.enqueue_task.await_count, 3)
        self.assertEqual(self.cog.store.charge_of(42), 35)
        self.assertIsNone(self.cog.store.allin_state())

    async def test_expiry_penalty(self):
        await self._start_allin()
        self.queue_items[str(self.sent[0].id)] = self._generation_result()
        await self._await_generation()
        state = self.cog.store.allin_state()
        state["deadline"] = (datetime.now(JST)
                             - timedelta(seconds=1)).isoformat()
        self.cog.store.set_allin_state(state)
        channel = SimpleNamespace(send=self.channel_send)
        await self.cog._watch_allin_expiry(channel)
        self.assertEqual(
            self.affinity.adjust_by_relay.call_args.args[1], -18)
        self.assertIn("時間切れ", self.sent[-1].content)
        self.assertIsNone(self.cog.store.allin_state())

    async def test_answer_silent_refunds(self):
        await self._start_allin()
        self.queue_items[str(self.sent[0].id)] = self._generation_result()
        await self._await_generation()
        judged = self.sent[1]
        answer = fake_message("回る流れ", author_id=42)
        answer.id = 1003
        answer.reference = SimpleNamespace(message_id=judged.id)
        answer.channel.send = self.channel_send
        answer.created_at = datetime.now(JST)
        await self.cog.on_message(answer)
        self.queue_items["1003"] = {"state": "done", "silent": True}
        await self.cog._allin_tasks[-1]
        self.assertEqual(self.cog.store.charge_of(42), 35)
        self.assertIn("返還しました", self.sent[-1].content)
        self.affinity.adjust_by_relay.assert_not_called()

    async def test_allin_post_is_not_judged_as_term(self):
        # チャージ0でも用語判定には回らない（読み解決・仮記録なし）
        msg = self._trigger_message("オールイン 数学")
        await self.cog.on_message(msg)
        self.assertEqual(self.cog.store.data["words"], {})
        msg.add_reaction.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
