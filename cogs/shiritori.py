"""分野限定しりとり（文系は理系科目、理系は文系科目の用語だけを出す）。

仕様: ~/workspace/your_files/faa-shiritori/bunkei-rikei-shiritori-spec-v0.3.md
対象チャンネル: 1582034092491284511

- 用語は漢字か英語で送る（ひらがな入力も可）。Groq は読みをひらがなに
  直すところまで担当する。科目判定は連携先Claudeがリレー経由で行う。
- 読みで末尾・重複をチェックし、通れば仮に記録してしりとりは判定を
  待たずに続く。判定結果が出たら目印メッセージを編集して出す。
  判定がダメなら ❌ のメッセージを送り直し、21時の好感度減点に記録する。
  判定が来ないときは何もしない（タイムアウト・Groqへの代替なし）。
- んで終わる語と長音ーで終わる語は1つ前の文字から続ける。
  小書き仮名（ゃ・ゅ・ょ・っ等）で終わる語は、対応する大文字
  （や・ゆ・よ・つ等）から続ける。
  重複は日付を超えても不可。
  前の語の末尾と合わない・読みが取れない場合はエラー。
- 通った回答に ✅、エラーに ❌ のリアクションを付ける。
- ターン制ではない。Botの自発投稿のタイミングは連携先Claudeが決める。
  30分ほど止まったらBotが「出すかどうか」をリレーで聞き（kind:
  shiritori_bot_turn_decide）、出す場合は連携先Claudeが用語を返し、
  出さない場合は無言。Bot側の気まぐれ参加（20%）はない。
  決める依頼は前回から30分以上あけて送る。
- Botの出す用語はGroqではなく連携先Claudeがリレー経由で考える。
  10分返信がなければ出さない（Groqへのフォールバックなし）。
  Bot自身の投稿もユーザー回答と同じく判定する。Groqは読みを
  ひらがなに直すだけ、科目判定は連携先Claudeがリレー経由で行う。
  Botの用語に好感度の減点はない（Botに好感度はない）。
- 初回回答時にDMでボタン付きアンケート（文系／理系）を送る。
  /shiritori bunri でも文系／理系を選択・変更できる（省略時は現在の登録を表示）。
- 重複チェックはJSONに保存し、バックアップにも保存する。
- 毎日の好感度判定（21時・知人のMuse）はBotが自動で送る。
  毎日21:00 JSTにその日の daily_summary() をリレーで送る
  （kind: shiritori_daily_affinity）。送信記録が空の日は送らない。
  送信済みの日は store に記録し、再起動・再読込でも二重送信しない。
  21:00にBotが落ちていて後から起動した場合は、当日中であれば
  遅れて送る。管理者は /shiritori daily-affinity でも送れる。
  知人Museは POST /relay/affinity-adjust で1人ずつ増減し、
  終わったら POST /relay/result でタスクを閉じる。
  増減する人がいなければ POST /relay/silent で閉じる。
- オールイン（2026-12-23追加）: 正解ごとに難易度でチャージが溜まる
  （基礎+5／標準+10／難問+20。判定JSONの difficulty を使う。無ければ
  標準扱い）。「オールイン 数学」のように科目名と一緒に投稿すると
  チャージを全て賭け、連携先Claudeがその科目・開始文字の代打用語と
  記述問題を作る（kind: shiritori_allin）。代打判定文では意味を伏せ、
  本人が30分以内にリプライで答えると採点を依頼する
  （kind: shiritori_allin_answer）。好感度は正解で最大チャージ×2、
  不正解で最大チャージ×1.5、時間切れでチャージ×0.5のマイナス
  （いずれも四捨五入）。全体で同時に1問まで。代打用語が条件に
  合わなければ最大3回まで再依頼し、ダメならチャージを全額返還する。
  代打判定文へのダウト／チャレンジは対象外（意味が伏せられているため）。
  問題は知識の暗記ではなく思考問題（具体例への適用・理由の導出・
  比較・反例の検討）とし、採点は厳しめ（結論だけで理由が無い回答や
  キーワードの羅列は上限付き）。科目は情報・音楽・美術・書道・工芸・
  芸術・保健・体育・保健体育・家庭・技術などの副教科にも対応する。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

LOGGER = logging.getLogger(__name__)
JST = ZoneInfo("Asia/Tokyo")

CHANNEL_ID = 1582034092491284511
GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
REQUEST_TIMEOUT_SECONDS = 30
JUDGE_MAX_RETRIES = 3

STATE_FILE = Path(__file__).parent.parent / "shiritori_state.json"
BACKUP_FILE = Path(__file__).parent.parent / "shiritori_state_backup.json"

# Botの自発投稿のタイミングは連携先Claudeが決める（Bot側の気まぐれ参加なし）。
# 30分以上止まったら「出すかどうか」を聞く。決める依頼は前回から
# 30分以上あけて送り、待ち受け中の依頼がある間は送らない。
IDLE_MINUTES = 30
IDLE_CHECK_SECONDS = 300
DECIDE_MIN_INTERVAL_MINUTES = 30

# ユーザー回答の科目判定は連携先Claudeにリレーで依頼する（Groqは使わない）。
# 返信はJSONのみ。判定が来ないときは何もしない（タイムアウトなし）。
JUDGE_KIND = "shiritori_judge"
JUDGE_POLL_SECONDS = 20

# 毎日の好感度判定は21:00 JSTにその日の送信記録を連携先Claudeへ送る。
# 知人Museは POST /relay/affinity-adjust で1人ずつ増減し、終わったら
# POST /relay/result でタスクを閉じる（増減する人がいなければ
# POST /relay/silent）。BotはDiscordへの返信を待たない。待ち受けは
# 完了・タイムアウトの監視だけで、タイムアウトしたら
# mark_fallback_done で遅れてきた増減を止める。
DAILY_KIND = "shiritori_daily_affinity"
DAILY_TIME = time(21, 0, tzinfo=JST)
DAILY_ANCHOR_TEXT = "📊 しりとり 21時の好感度判定（知人Muse用）"
DAILY_WATCH_POLL_SECONDS = 20
DAILY_WATCH_TIMEOUT_SECONDS = 3600

# Botの自発投稿は連携先Claudeが決める。Botは「出すかどうか」をリレーで
# 聞くだけで、用語は連携先Claudeが返す（Groqは使わない）。
# 返信はひらがなか漢字の用語そのまま。10分返信がなければ出さない。
BOT_DECIDE_KIND = "shiritori_bot_turn_decide"
BOT_DECIDE_TIMEOUT_SECONDS = 600
BOT_DECIDE_POLL_SECONDS = 20
BOT_DECIDE_MAX_USED_TERMS = 200

# オールイン: チャージを全て賭けて代打用語＋記述問題に挑む。
# 生成・採点とも連携先Claudeにリレーで依頼し、返信は /relay/result の
# JSONで受け取る（チャンネルには投稿されない）。
ALLIN_KIND = "shiritori_allin"
ALLIN_ANSWER_KIND = "shiritori_allin_answer"
ALLIN_POLL_SECONDS = 10
ALLIN_GENERATE_TIMEOUT_SECONDS = 600   # 代打用語の生成待ち（超えたら返還）
ALLIN_ANSWER_TIMEOUT_SECONDS = 1800    # 本人の回答期限（30分）
ALLIN_SCORE_TIMEOUT_SECONDS = 600      # 採点待ち（超えたら返還）
ALLIN_MAX_ATTEMPTS = 3                 # 代打用語の生成は最大3回まで再依頼
ALLIN_MAX_USED_TERMS = 1000
# 正解で溜まるチャージ。判定JSONの difficulty（basic/standard/hard）で決まる。
CHARGE_BY_DIFFICULTY = {"basic": 5, "standard": 10, "hard": 20}
DIFFICULTY_ALIASES = {
    "basic": "basic", "easy": "basic", "基礎": "basic", "基本": "basic",
    "standard": "standard", "normal": "standard", "medium": "standard",
    "標準": "standard", "普通": "standard",
    "hard": "hard", "difficult": "hard", "難問": "hard", "難しい": "hard",
}

# 科目と文理の対応。Groqの判定結果をこの表で文理に分ける。
SUBJECT_FIELD = {
    "数学": "理系", "理科": "理系", "物理": "理系", "化学": "理系",
    "生物": "理系", "地学": "理系", "算数": "理系", "情報": "理系",
    "国語": "文系", "社会": "文系", "地理": "文系", "歴史": "文系",
    "日本史": "文系", "世界史": "文系",
    "公民": "文系", "英語": "文系",
}

HIRAGANA_RE = re.compile(r"^[\u3040-\u309fー]+$")
KATAKANA_RE = re.compile(r"^[\u30a0-\u30ffー]+$")


# ダウト／チャレンジの返信は用語回答ではないので判定対象から外す。
# 「ダウト」は「ダウト」だけ（前後の空白・句読点程度は可）の厳密な形。
# 「チャレンジ」は文面に含まれていればチャレンジ判定にする
# （「チャレンジしたい」「チャレンジだと思う」のような文も含む）。
DOUBT_RE = re.compile(r"^ダウト[\s。．.!！?？]*$")


def is_doubt_or_challenge(text: str) -> bool:
    """ダウト／チャレンジの返信なら True（用語判定の対象外）。"""
    t = (text or "").strip()
    return bool(DOUBT_RE.match(t) or "チャレンジ" in t)


def is_reply_message(message) -> bool:
    """何かのメッセージへのリプライなら True（用語判定の対象外）。

    メンションの有無は関係ない。ダウト／チャレンジもリプライで
    来るため、この除外が上位で効く。
    """
    return getattr(message, "reference", None) is not None


def is_kana_only(text: str) -> bool:
    """ひらがなだけ、またはカタカナだけ（長音ー可）なら True。混在・他文字は False。"""
    t = (text or "").strip()
    if not t:
        return False
    return bool(HIRAGANA_RE.match(t) or KATAKANA_RE.match(t))


def kata_to_hira(text: str) -> str:
    """カタカナをひらがなに直す（重複チェック・つなぎ判定の正規化用）。"""
    out = []
    for ch in text:
        code = ord(ch)
        if 0x30A1 <= code <= 0x30F6:
            out.append(chr(code - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def normalize_term(text: str) -> str:
    """重複チェック用のキー。空白を除きカタカナをひらがな化する。"""
    return kata_to_hira("".join((text or "").split()))


SMALL_KANA_TO_LARGE = str.maketrans(
    "ぁぃぅぇぉっゃゅょゎ", "あいうえおつやゆよわ")


def effective_last_kana(term: str) -> str:
    """しりとりのつなぎに使う末尾の文字。

    んで終わる語と長音ーで終わる語は、直前の文字から続ける
    （例: こんぴゅーたー -> た、すきー -> き）。
    末尾にん・ーが連続する場合は、実在の文字に届くまで遡る。
    語全体がん・ーだけの場合はそのまま返す。
    小書き仮名で終わる語は、対応する大文字から続ける
    （例: うじのちょうじゃ -> や。次に「ゃ」から始まる語は
    存在しないため、そのまま要求すると続けられなくなる）。
    """
    t = normalize_term(term)
    if not t:
        return ""
    while len(t) >= 2 and t[-1] in "んー":
        t = t[:-1]
    return t[-1].translate(SMALL_KANA_TO_LARGE)


def expected_start(last_term: str | None) -> str | None:
    """次の回答が始まるべき文字。まだ語がなければ None（何でも可）。"""
    if not last_term:
        return None
    return effective_last_kana(last_term)


def field_of(subject: str | None) -> str | None:
    """科目名から文理を返す。分からなければ None。"""
    if not subject:
        return None
    return SUBJECT_FIELD.get(subject.strip())


_kakasi = None
_kakasi_failed = False


def _get_kakasi():
    """pykakasiの変換器を遅延初期化して返す。使えなければ None。

    辞書の読み込みは初回だけ。インポートに失敗したら以後は試さない。
    """
    global _kakasi, _kakasi_failed
    if _kakasi is None and not _kakasi_failed:
        try:
            from pykakasi import kakasi
            _kakasi = kakasi()
        except Exception:
            _kakasi_failed = True
    return _kakasi


_e2k = None
_e2k_failed = False


def _get_e2k():
    """e2kの変換器（C2K, NGram）を遅延初期化して返す。使えなければ (None, None)。

    モデルの読み込みは初回だけ。インポートや初期化に失敗したら以後は試さない。
    """
    global _e2k, _e2k_failed
    if _e2k is None and not _e2k_failed:
        try:
            from e2k import C2K, NGram
            _e2k = (C2K(), NGram())
        except Exception:
            _e2k_failed = True
    return _e2k if _e2k is not None else (None, None)


# アルファベットの読み（略語を1文字ずつ読む用）。DNA -> でぃーえぬえー。
LETTER_READING = {
    "A": "えー", "B": "びー", "C": "しー", "D": "でぃー", "E": "いー",
    "F": "えふ", "G": "じー", "H": "えいち", "I": "あい", "J": "じぇー",
    "K": "けー", "L": "える", "M": "えむ", "N": "えぬ", "O": "おー",
    "P": "ぴー", "Q": "きゅー", "R": "あーる", "S": "えす", "T": "てぃー",
    "U": "ゆー", "V": "ぶい", "W": "だぶりゅー", "X": "えっくす",
    "Y": "わい", "Z": "ぜっと",
}


def english_reading(term: str) -> str:
    """e2kで英語をひらがな読みに直す。読めなければ "" を返す。

    英字だけの用語が対象。略語（NGramがカタカナ化に不向きと判定）は
    1文字ずつ読む（DNA -> でぃーえぬえー）。それ以外はC2Kでカタカナ化
    してひらがなにする。結果がかなだけのときだけ採用する。
    """
    if not term or not re.fullmatch(r"[A-Za-z]+", term):
        return ""
    try:
        c2k, ngram = _get_e2k()
        if c2k is None:
            return ""
        if ngram is not None and not ngram(term):
            return "".join(LETTER_READING[ch] for ch in term.upper())
        kata = c2k(term)
    except Exception:
        return ""
    hira = normalize_term(kata)
    return hira if hira and is_kana_only(hira) else ""


def dictionary_reading(term: str) -> str:
    """pykakasiで用語をひらがなに直す。読めなければ "" を返す。

    辞書は漢字・かな・カタカナを扱う。英語など辞書で読めない文字は
    そのまま残るため、結果がかなだけのときだけ採用する。
    """
    try:
        converter = _get_kakasi()
        if converter is None:
            return ""
        hira = "".join(part.get("hira", "")
                       for part in converter.convert(term))
    except Exception:
        return ""
    hira = normalize_term(hira)
    return hira if hira and is_kana_only(hira) else ""


def build_reading_prompt(term: str) -> str:
    """Groqへ送る読み変換のプロンプト。短くし、JSONだけ返させる。

    v0.3ではGroqの担当は読みをひらがなに直すところまで。科目判定はしない。
    """
    return (
        "次の用語の読みをひらがなで返してください。\n"
        f"用語: {term}\n"
        "高校の教科書に出る用語として、最も一般的な読みを返してください。\n"
        "漢字ならその読みを、英語ならカタカナ読みをひらがなで書いてください。\n"
        "ひらがな・カタカナで書かれている用語は、そのままひらがなで返してください。\n"
        '出力はJSONのみ: {"kana": "ひらがなの読み"}'
    )


def parse_reading_response(text: str) -> dict:
    """Groq応答JSONを {kana} にする。読みがひらがなだけなければ空 dict。"""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    kana = str(data.get("kana") or "").strip()
    if not kana or not is_kana_only(kana):
        return {}
    return {"kana": normalize_term(kana)}


def build_judge_task_content(term: str, reading: str,
                             field: str | None, *, is_bot: bool = False) -> str:
    """連携先Claudeへの科目判定の依頼文。返信はJSONのみと指定する。

    Bot自身の用語の場合は is_bot=True。Botには文系／理系の区別が
    ないことを依頼文に明記する。
    """
    if is_bot:
        field_text = "Bot（文系／理系の区別なし）"
        who = "これはBot自身の用語です（ユーザーの回答ではありません）。\n"
    else:
        field_text = field or "未回答"
        who = ""
    return (
        "分野限定しりとりで、用語の科目判定をしてください。\n"
        + who +
        f"用語: {term}\n"
        f"読み: {reading}\n"
        f"送った人の分野: {field_text}（文系の人は理系科目、理系の人は文系科目の用語だけを出すルールです）\n"
        "読みは辞書で機械変換したもので、誤っていることがあります"
        "（例: ヨウ素デンプン反応→ようもとでんぷんはんのう）。"
        "判定は用語そのもので行い、読みが用語の正しい読みと違うことだけを"
        "理由に不適切にしないでください。用語がひらがなだけで書かれている"
        "場合は、その表記自体が読みです。\n"
        "対象となる言葉は、高校生の教科書や大学入試に出るような言葉のみです。\n"
        "誤った言葉、存在しない言葉、受験に出てこないような適さない言葉、"
        "さすがに簡単すぎる言葉は不適切としてください。\n"
        "科目は次の中から選んでください: 国語・社会・地理・歴史・公民・"
        "数学・理科・物理・化学・生物・地学・英語・情報・音楽・美術・書道・工芸・芸術・保健・体育・保健体育・家庭・技術。\n"
        "理科か社会にカタカナ用語としてある場合は、その科目を優先してください。\n"
        "返信はJSONのみで、余計な文は書かないでください。\n"
        "適切な言葉の場合: "
        '{"verdict": "ok", "subject": "科目", "meaning": "簡潔な意味を1文で", '
        '"reading": "用語の正しい読み（ひらがな）", '
        '"difficulty": "basic|standard|hard"}。\n'
        "difficulty は用語の難易度です。教科書の基礎用語は basic、"
        "標準的な入試用語は standard、難関大レベルの難問は hard "
        "としてください（オールインのチャージ量に使います）。\n"
        "不適切な言葉の場合: "
        '{"verdict": "ng", "reason": "不適切な理由（例: 受験に出てこない言葉です）"}。'
    )


def parse_judge_reply(text: str) -> dict:
    """連携先Claudeの判定返信JSONを確かめる。不正なら空 dict。

    ok なら {"verdict": "ok", "subject": ..., "meaning": ...}、
    ng なら {"verdict": "ng", "reason": ...} を返す。
    ok で正しい読み（reading）がかなで付いていれば、それも返す
    （辞書の誤読を記録側で直すため）。不正な reading は無視する。
    """
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    verdict = str(data.get("verdict") or "").strip()
    if verdict == "ok":
        subject = str(data.get("subject") or "").strip()
        if not subject:
            return {}
        result = {"verdict": "ok", "subject": subject,
                  "meaning": str(data.get("meaning") or "").strip(),
                  "difficulty": normalize_difficulty(data.get("difficulty"))}
        corrected = str(data.get("reading") or "").strip()
        if corrected and is_kana_only(corrected):
            result["reading"] = normalize_term(corrected)
        return result
    if verdict == "ng":
        return {"verdict": "ng",
                "reason": str(data.get("reason") or "").strip()}
    return {}


def build_daily_affinity_task_content(day: str, summary: dict) -> str:
    """連携先Claudeへの1日の好感度判定の依頼文。

    summary は ShiritoriStore.daily_summary(day) の返り値
    {user_id: {"field", "subjects", "terms", "penalties"}}。
    判定ルールとタスクの閉じ方（/relay/result か /relay/silent）を
    本文自体に書く。返信はDiscordに投稿されない。
    """
    lines = [
        "分野限定しりとりの1日の好感度判定をしてください。",
        f"対象日: {day}",
        "",
        "【判定ルール】",
        "- 下の一覧にいるユーザーだけが対象です。その日に用語を送っていないユーザーには何もしません。",
        "- 文系の人が理系科目の用語を送っていたらボーナス、理系の人が文系科目の用語を送っていたらボーナスにしてください。",
        "- 分野が合わなくても、送信自体で少しは増やしてください。",
        "- 判定でダメだった用語（penalties）があったユーザーは、その分を減点してください。減点の幅はあなたが決めてください。",
        "- ユーザーの文系／理系は下の field を使ってください（Botが初回回答時にDMで聞いたボタンアンケートの結果です）。field が空のユーザーは分野ボーナスの判定ができないので、送信自体での増加だけにしてください。",
        "",
        "【反映方法】",
        "- POST /relay/affinity-adjust で1人ずつ増減してください。",
        "- URL: https://faa.wispbyte.app/relay/affinity-adjust、ヘッダー: X-Relay-Key。",
        "- 本文: {\"user_id\": <ユーザーID>, \"amount\": <増減量>, "
        "\"reason\": \"しりとり " + day + "分\"}。",
        "- 1回の呼び出しは±200までです。1人の合計が±200を超える場合は、複数回に分けて送ってください。",
        "- 対象はサーバーメンバーのみです。サーバーメンバーでないユーザーには送らないでください。",
        "",
        "【終わり方】",
        "- 全員分の affinity-adjust が終わったら、POST /relay/result でこのタスクを閉じてください。",
        "- URL: https://faa.wispbyte.app/relay/result、ヘッダー: X-Relay-Key。",
        "- 本文: {\"event_id\": <タスクのevent_id>, "
        "\"result\": {\"adjusted\": [<ユーザーIDの文字列>, ...]}}。",
        "- 調整する人が誰もいない場合は、POST /relay/silent に "
        "{\"event_id\": <タスクのevent_id>} を送って閉じてください。",
        "- /relay/reply は使わないでください（チャンネルに投稿されてしまいます）。",
        "- このタスクは1回だけ処理してください。受け取ったら15分以内に終えてください（それ以上かかると再取得され、二重に増減される恐れがあります）。",
        "",
        "【その日の送信記録】",
    ]
    for user_id, entry in summary.items():
        subjects = ", ".join(entry.get("subjects") or []) or "なし"
        terms = ", ".join(entry.get("terms") or []) or "なし"
        penalties = entry.get("penalties") or []
        if penalties:
            penalty_text = ", ".join(
                f"{p.get('term', '')}（理由: {p.get('reason', '')}）"
                for p in penalties)
        else:
            penalty_text = "なし"
        lines.append(f"ユーザー <@{user_id}>（field: {entry.get('field') or '不明'}）")
        lines.append(f"  科目: {subjects}")
        lines.append(f"  用語: {terms}")
        lines.append(f"  ダメだった用語: {penalty_text}")
    return "\n".join(lines)


def build_bot_decide_task_content(start_kana: str,
                                  used_terms: list[str]) -> str:
    """連携先Claudeへの「Botが今、用語を出すかどうか」の依頼文。

    用語を出す場合はひらがなか漢字の用語そのままを返してもらい、
    出さない場合は無言でかまわない。JSONは使わない。
    """
    used = list(used_terms or [])[:BOT_DECIDE_MAX_USED_TERMS]
    lines = [
        "分野限定しりとりで、Botが今、用語を出すかどうか決めてください。",
        "しりとりが30分以上止まっています。",
        f"出す場合は「{start_kana}」から始まる学校の科目の用語を1つだけ、"
        "ひらがなか漢字でそのまま返信してください。",
        "科目は次の中から選んでください: 国語・社会・地理・歴史・公民・"
        "数学・理科・物理・化学・生物・地学・英語・情報・音楽・美術・書道・工芸・芸術・保健・体育・保健体育・家庭・技術。",
        "理科か社会にカタカナ用語としてある場合は、その科目を優先してください。",
        "出さない場合は、無言でかまいません。",
    ]
    if used:
        extra = ""
        if len(used_terms or []) > BOT_DECIDE_MAX_USED_TERMS:
            extra = f"（他 {len(used_terms) - BOT_DECIDE_MAX_USED_TERMS}件）"
        lines.append(f"次の用語はすでに出ているので使えません: {'、'.join(used)}{extra}")
    return "\n".join(lines)


def parse_bot_turn_reply(text: str) -> dict:
    """連携先Claudeの返信JSONを {kana, kanji, subject} にする。不正なら空 dict。

    旧 kind（shiritori_bot_turn）のJSON返信が来た場合の互換用。
    決める依頼（shiritori_bot_turn_decide）の返信は素の用語のはずだが、
    JSONで返ってきた場合、ここで用語だけを取り出して投稿し直す。
    """
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    kana = str(data.get("kana") or "").strip()
    if not kana:
        return {}
    kanji = str(data.get("kanji") or "").strip()
    subject = str(data.get("subject") or "").strip()
    return {"kana": kana, "kanji": kanji or kana, "subject": subject}


# ---------- オールイン（チャージ・科目解析・採点計算） ----------

def normalize_difficulty(value) -> str:
    """判定JSONの difficulty を basic/standard/hard に正規化する。

    無い・知らない値は標準（standard）扱いにする（旧判定への防御）。
    """
    return DIFFICULTY_ALIASES.get(str(value or "").strip().lower(),
                                  "standard")


def charge_for_difficulty(value) -> int:
    """難易度で溜まるチャージ量（基礎+5／標準+10／難問+20）。"""
    return CHARGE_BY_DIFFICULTY[normalize_difficulty(value)]


# オールイン発動の検知。「オールイン」「オールベット」（かな表記・
# ALL IN も可）と科目名を含む短い投稿だけを発動として扱う。
# 長い説明文の中の言及で誤発動しないよう、50文字を超える投稿は対象外。
ALLIN_TRIGGER_RE = re.compile(
    r"オール\s*[・ー-]?\s*(イン|ベット)|おーる(いん|べっと)"
    r"|all\s*-?\s*in", re.IGNORECASE)
ALLIN_MAX_POST_CHARS = 50

# 科目名の略称・表記ゆれ。正式名をキーに、認める表記を並べる。
# 「地」だけでは地学／地理のどちらか特定できないため入れない。
ALLIN_SUBJECT_ALIASES = {
    "数学": ("数学", "すうがく", "math", "数"),
    "物理": ("物理", "ぶつり", "physics", "物"),
    "化学": ("化学", "かがく", "chemistry", "化"),
    "生物": ("生物", "せいぶつ", "biology", "生"),
    "地学": ("地学", "ちがく"),
    "地理": ("地理", "ちり", "geography"),
    "国語": ("国語", "こくご", "現代文", "古文", "漢文", "国"),
    "英語": ("英語", "えいご", "english", "英"),
    "日本史": ("日本史", "にほんし", "日史"),
    "世界史": ("世界史", "せかいし", "世史"),
    "公民": ("公民", "こうみん", "政治経済", "政経", "倫理", "公共"),
    "理科": ("理科", "りか"),
    "社会": ("社会", "しゃかい"),
    "歴史": ("歴史", "れきし"),
    "算数": ("算数", "さんすう"),
    "情報": ("情報", "じょうほう", "情報i", "情報ⅰ", "informatics"),
    # 副教科（文系／理系のどちらでもないため SUBJECT_FIELD には入れず、
    # 逆分野ボーナスの対象にはならない）
    "音楽": ("音楽", "おんがく", "music"),
    "美術": ("美術", "びじゅつ", "art"),
    "書道": ("書道", "しょどう"),
    "工芸": ("工芸", "こうげい"),
    "芸術": ("芸術", "げいじゅつ"),
    "保健体育": ("保健体育", "ほけんたいいく", "保体"),
    "保健": ("保健", "ほけん"),
    "体育": ("体育", "たいいく"),
    "家庭": ("家庭科", "家庭", "かてい"),
    "技術": ("技術", "ぎじゅつ"),
}


def parse_allin_request(text: str) -> dict | None:
    """オールイン発動の投稿なら {"subject", "ambiguous"} を返す。

    オールイン投稿でなければ None。科目が一意に特定できれば subject に
    正式名、特定できなければ subject=None（ambiguous は複数科目・
    「地」だけのように候補が絞れない場合 True）。
    """
    t = (text or "").strip()
    if not t or len(t) > ALLIN_MAX_POST_CHARS:
        return None
    if not ALLIN_TRIGGER_RE.search(t):
        return None
    compact = "".join(t.split()).lower()
    found: list[str] = []
    # 長い表記から先に当てて取り除く（「日本史」の中の「史」等の
    # 短い表記で二重に数えないため）。
    aliases = sorted(
        ((alias, subject) for subject, names in ALLIN_SUBJECT_ALIASES.items()
         for alias in names),
        key=lambda pair: len(pair[0]), reverse=True)
    rest = compact
    for alias, subject in aliases:
        if alias in rest:
            if subject not in found:
                found.append(subject)
            rest = rest.replace(alias, "")
    if len(found) == 1:
        return {"subject": found[0], "ambiguous": False}
    if len(found) > 1:
        return {"subject": None, "ambiguous": True}
    # 「地」だけは地学／地理のどちらか分からない
    return {"subject": None, "ambiguous": "地" in rest}


def is_allin_post(text: str) -> bool:
    """オールイン発動の投稿なら True（用語判定の対象外）。"""
    return parse_allin_request(text) is not None


def _round_half_away(value: float) -> int:
    """四捨五入（0.5は0から遠い方へ）。"""
    if value >= 0:
        return math.floor(value + 0.5)
    return math.ceil(value - 0.5)


def allin_max_plus(charge: int) -> int:
    """正解時の好感度増加の上限（チャージ×2）。"""
    return int(charge) * 2


def allin_max_minus(charge: int) -> int:
    """不正解時の好感度減少の上限の大きさ（チャージ×1.5、四捨五入）。"""
    return _round_half_away(int(charge) * 1.5)


def allin_expiry_penalty(charge: int) -> int:
    """時間切れ時の好感度減少の大きさ（チャージ×0.5、四捨五入）。"""
    return _round_half_away(int(charge) * 0.5)


def allin_delta(charge: int, result: dict) -> int | None:
    """採点結果から好感度の増減を決める。決められなければ None。

    result の score（-1.5〜2.0 の率）を優先し、delta =
    四捨五入（チャージ×score）。score が無ければ delta（整数）を
    そのまま使う。どちらも上限（+チャージ×2／-チャージ×1.5）で
    切り取る。
    """
    if not isinstance(result, dict):
        return None
    charge = int(charge)
    score = result.get("score")
    if isinstance(score, (int, float)) and not isinstance(score, bool) \
            and math.isfinite(score):
        score = max(-1.5, min(2.0, float(score)))
        return _round_half_away(charge * score)
    delta = result.get("delta")
    if isinstance(delta, (int, float)) and not isinstance(delta, bool) \
            and math.isfinite(delta):
        delta = _round_half_away(float(delta))
        return max(-allin_max_minus(charge),
                   min(allin_max_plus(charge), delta))
    return None


def build_allin_payload(user_id: int, subject: str, start_kana: str | None,
                        charge: int, field: str | None,
                        used_terms: list[str], attempt: int = 1,
                        rejected: list[dict] | None = None) -> dict:
    """代打用語＋記述問題の生成依頼（kind: shiritori_allin）の payload。"""
    used = list(used_terms or [])[:ALLIN_MAX_USED_TERMS]
    return {
        "user_id": str(user_id),
        "subject": subject,
        "start_kana": start_kana,
        "charge": int(charge),
        "field": field,
        "used_terms": used,
        "used_count": len(used_terms or []),
        "attempt": attempt,
        "rejected": list(rejected or []),
    }


def build_allin_task_content(payload: dict) -> str:
    """連携先Claudeへの代打用語＋記述問題の生成依頼文。

    返信は POST /relay/result の result JSON
    {term, reading, subject, meaning, question} のみ。
    """
    start = payload.get("start_kana")
    start_text = (f"「{start}」から始まる" if start
                  else "開始文字の指定はないので、どの文字から始まってもよい")
    lines = [
        "分野限定しりとりのオールインで、代打用語と記述問題を作ってください。",
        f"科目: {payload.get('subject')}",
        f"開始文字: {start_text}用語にしてください。",
        f"賭けたチャージ: {payload.get('charge')}"
        f"（本人の分野: {payload.get('field') or '未回答'}）",
        "対象は高校生の教科書や大学入試に出る用語のみです"
        "（情報・音楽・美術・書道・工芸・芸術・保健・体育・保健体育・"
        "家庭・技術などの副教科は、高校の教科書・授業で扱う水準で"
        "構いません）。簡単すぎる用語は避けてください。",
        "question は知識の暗記を問う問題ではなく、思考問題にしてください。"
        "用語の定義や意味をそのまま答えさせるのではなく、具体的な場面・"
        "数値・事例を与えて、その用語の考え方を使って判断・導出・比較・"
        "反例の検討をさせる問いにしてください（例: 条件を変えたら結果は"
        "どうなるか、なぜそう言えるか、似た概念とどう使い分けるか）。"
        "前提知識は最小限にし、問題文に必要な条件は与えてください。"
        "問題文に用語の意味や答えそのものを書かないでください。"
        "本人が30分以内にリプライで答え、核心の要点が2〜3個に絞れて"
        "厳しく採点できる明確な問いにしてください（2〜4文程度）。",
        "meaning は簡潔な意味を1〜2文で書いてください"
        "（判定文では伏せられ、結果発表で公開されます）。",
        "返信はDiscordに投稿せず、POST /relay/result で返してください。",
        "URL: https://faa.wispbyte.app/relay/result、ヘッダー: X-Relay-Key。",
        '本文: {"event_id": <タスクのevent_id>, "result": '
        '{"term": "用語（漢字・英語・カタカナ表記）", '
        '"reading": "読み（ひらがな）", "subject": "科目", '
        '"meaning": "簡潔な意味", "question": "記述問題"}}。',
        "作れない場合は POST /relay/silent で閉じてください"
        "（チャージは返還されます）。",
        "/relay/reply は使わないでください。10分以内に返してください。",
    ]
    rejected = payload.get("rejected") or []
    if rejected:
        lines.append("前回の候補は条件に合わず弾かれました。別の用語にしてください:")
        for item in rejected:
            lines.append(f"- {item.get('term', '')}"
                         f"（{item.get('reading', '')}）: {item.get('reason', '')}")
    used = payload.get("used_terms") or []
    if used:
        shown = used[:200]
        extra = ""
        if (payload.get("used_count") or 0) > len(shown):
            extra = (f"（他 {payload['used_count'] - len(shown)}件。"
                     "全件は payload の used_terms を見てください）")
        lines.append(
            f"次の用語（読み）はすでに出ているので使えません: "
            f"{'、'.join(shown)}{extra}")
    return "\n".join(lines)


def parse_allin_reply(text: str) -> dict:
    """代打用語の生成返信JSONを確かめる。不正なら空 dict。

    {term, reading, subject, meaning, question} を返す。reading は
    ひらがなに正規化する。term/kanji、reading/kana の別名も受ける。
    subject が無ければ ""（依頼した科目で補うのは呼び出し側）。
    """
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    term = str(data.get("term") or data.get("kanji") or "").strip()
    reading = str(data.get("reading") or data.get("kana") or "").strip()
    meaning = str(data.get("meaning") or "").strip()
    question = str(data.get("question") or "").strip()
    if not term or not meaning or not question:
        return {}
    if not reading or not is_kana_only(reading):
        return {}
    return {"term": term, "reading": normalize_term(reading),
            "subject": str(data.get("subject") or "").strip(),
            "meaning": meaning, "question": question}


def build_allin_answer_payload(state: dict, answer: str) -> dict:
    """回答の採点依頼（kind: shiritori_allin_answer）の payload。"""
    charge = int(state.get("charge") or 0)
    return {
        "user_id": str(state.get("user_id")),
        "subject": state.get("subject"),
        "term": state.get("term"),
        "reading": state.get("reading"),
        "meaning": state.get("meaning"),
        "question": state.get("question"),
        "answer": answer,
        "charge": charge,
        "max_plus": allin_max_plus(charge),
        "max_minus": allin_max_minus(charge),
    }


def build_allin_answer_task_content(payload: dict) -> str:
    """連携先Claudeへのオールイン回答の採点依頼文。

    返信は POST /relay/result の result JSON {score, comment} のみ。
    score は -1.5〜2.0 の率で、好感度の増減は Bot が
    四捨五入（チャージ×score）で計算する。
    """
    return "\n".join([
        "分野限定しりとりのオールインで、本人の回答を採点してください。",
        f"科目: {payload.get('subject')}",
        f"用語: {payload.get('term')}（{payload.get('reading')}）",
        f"意味: {payload.get('meaning')}",
        f"問題: {payload.get('question')}",
        f"本人の回答: {payload.get('answer')}",
        f"賭けたチャージ: {payload.get('charge')}"
        f"（正解で最大+{payload.get('max_plus')}、"
        f"不正解で最大-{payload.get('max_minus')}）",
        "score は -1.5〜2.0 の率で、厳しく採点してください。"
        "思考の過程（理由・条件・導出）まで正しく揃った完全な回答だけが"
        "2.0 です。核心は合っているが副次的な条件や理由が欠ける場合は"
        "1.2〜1.6、核心の半分程度なら 0.6〜1.0、正しい断片だけなら"
        "0〜0.4、的外れは -0.5〜-1.0、完全に間違い・無関係は -1.5 です。"
        "上限: 結論だけで理由が無い回答は最大 0.8、用語の説明だけで"
        "問いに答えていない回答は最大 0.5、キーワードの羅列は最大 0.3。"
        "核心と矛盾する誤りが混ざればその分下げてください。"
        "comment には、足りなかった要点を具体的に一言で書いてください。",
        "好感度の増減は Bot が四捨五入（チャージ×score）で計算します。",
        "返信はDiscordに投稿せず、POST /relay/result で返してください。",
        "URL: https://faa.wispbyte.app/relay/result、ヘッダー: X-Relay-Key。",
        '本文: {"event_id": <タスクのevent_id>, "result": '
        '{"score": 1.8, "comment": "採点コメントを一言"}}。',
        "score の代わりに delta（好感度の増減そのもの、整数）でもかまいません。",
        "採点できない場合は POST /relay/silent で閉じてください"
        "（賭けは不成立でチャージは返還されます）。",
        "/relay/reply は使わないでください。10分以内に返してください。",
    ])


def parse_allin_answer_reply(text: str) -> dict:
    """採点返信JSONを確かめる。不正なら空 dict。

    {score または delta, comment} を返す。どちらも数値でなければ不正。
    """
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    result = {"comment": str(data.get("comment") or "").strip()}
    for key in ("score", "delta"):
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and math.isfinite(value):
            result[key] = value
    if "score" not in result and "delta" not in result:
        return {}
    return result


def is_bot_output(text: str) -> bool:
    """Bot自身の判定文・エラー文・考え中表示など、判定対象外の投稿なら True。

    Botの用語そのもの（ひらがな・漢字・英語）は False。判定文は
    「## 用語」から始まるか「科目：」を含むので、ここで弾いて
    自分の出力でループしないようにする。
    """
    t = (text or "").strip()
    if not t:
        return True
    if t.startswith("##"):
        return True
    if "科目：" in t:
        return True
    if t.startswith(("❌", "⚠️", "❓", "🤔", "🤖")):
        return True
    # PR #89 の合格メンション（<@id> ✅判定に合格しました…）と
    # 21時の好感度判定アンカーは Bot自身の通常投稿として送られるため、
    # ここで弾かないと on_message が _handle_self_term で用語回答として
    # 判定してしまう（追加メッセージ自体が回答判定になる）。
    if "判定に合格しました" in t:
        return True
    if t.startswith(DAILY_ANCHOR_TEXT):
        return True
    # オールインの発動・結果・返還の投稿も Bot の出力。用語ではない。
    if t.startswith("# ALL IN") or "オールイン" in t:
        return True
    return False


# ---------- メッセージフォーマット（仕様書の文言そのまま） ----------

def format_judged(kanji: str, subject: str, next_kana: str,
                  ended_with_n: bool = False, prev_kana: str = "") -> str:
    field = field_of(subject) or ""
    label = f"科目：{subject}" + (f"（{field}）" if field else "")
    lines = [f"## {kanji}", label]
    if ended_with_n:
        lines.append(f"「ん」で終わるので、1つ前の「{prev_kana}」から続けます")
    lines.append("")
    lines.append(f"# 次は「{next_kana}」から")
    return "\n".join(lines)


def format_judged_with_meaning(kanji: str, subject: str, meaning: str,
                               next_kana: str, ended_with_n: bool = False,
                               prev_kana: str = "",
                               charge: int | None = None) -> str:
    """判定結果の表示。format_judged に簡潔な意味の1行を入れる。

    charge があれば末尾に現在のチャージを表示する（ユーザー回答のみ。
    Bot自身の用語では None）。
    """
    field = field_of(subject) or ""
    label = f"科目：{subject}" + (f"（{field}）" if field else "")
    lines = [f"## {kanji}", label]
    if ended_with_n:
        lines.append(f"「ん」で終わるので、1つ前の「{prev_kana}」から続けます")
    if meaning:
        lines.append(f"意味：{meaning}")
    lines.append("")
    lines.append(f"# 次は「{next_kana}」から")
    if meaning:
        # ダウトルール：意味には意図的な嘘が混ざることがあるため、
        # 告発の案内を一番最後に入れる（嘘の有無によらず常に入れる）
        lines.append("-# このメッセージに「ダウト」と返信して意図的な嘘を告発する")
    if charge is not None:
        lines.append(f"-# チャージ：{charge}")
    return "\n".join(lines)


def format_judging(kanji: str, next_kana: str,
                   ended_with_n: bool = False, prev_kana: str = "") -> str:
    """判定中の目印メッセージ。判定結果と同じ形で、科目と意味だけ「判定中」。

    okの判定が来たら、このメッセージを編集して科目と意味を埋める
    （次は「う」からの部分は変わらない）。
    """
    lines = [f"## {kanji}", "科目：判定中"]
    if ended_with_n:
        lines.append(f"「ん」で終わるので、1つ前の「{prev_kana}」から続けます")
    lines.append("意味：判定中")
    lines.append("")
    lines.append(f"# 次は「{next_kana}」から")
    return "\n".join(lines)


def format_ng(reading: str, reason: str) -> str:
    """判定でダメだった場合のメッセージ（新規投稿）。

    チャレンジルール：意図しない間違い（誤判定）を告発できるよう、
    一番最後にチャレンジ案内の行を入れる。
    """
    reason = reason or "不適切な言葉です"
    return (f"❌ 「{reading}」\n理由：{reason}\n"
            "-# このメッセージにチャレンジと返信して意図しない間違いを告発する")


def format_no_reading() -> str:
    return "❌ 読みが取れませんでした。漢字か英語で送ってください"


def format_duplicate(first_date: str, next_kana: str) -> str:
    return (f"⚠️ その用語はすでに出ています（{first_date}）\n"
            f"別の用語で頑張って！\n\n"
            f"# 次は「{next_kana}」から")


def format_mismatch(expected: str) -> str:
    return (f"❌ 前の語の末尾と合いません\n"
            f"前は「{expected}」からです")


def format_not_kana() -> str:
    return "❌ ひらがなかカタカナで送ってください"


def format_allin_start(user_id: int, charge: int, subject: str) -> str:
    """オールイン発動の投稿。"""
    return (f"# ALL IN\n<@{user_id}> がチャージ{charge}を全て賭けた！\n"
            f"科目：{subject}")


def format_allin_judged(term: str, subject: str, next_kana: str,
                        question: str, charge: int,
                        deadline_unix: int | None = None) -> str:
    """代打判定文。意味は伏せ、記述問題と増減の上限を表示する。

    ダウトの案内は入れない（意味が伏せられているため対象外）。
    """
    deadline = f"、<t:{deadline_unix}:R>まで" if deadline_unix else ""
    return "\n".join([
        f"## {term}",
        f"科目：{subject}",
        "意味：？？？",
        f"次は「{next_kana}」から",
        f"-# オールイン問題：{question}"
        f"（30分以内{deadline}にリプライで回答）",
        f"-# 正解で最大+{allin_max_plus(charge)}、"
        f"不正解で最大-{allin_max_minus(charge)}",
    ])


def _signed(delta: int) -> str:
    if delta > 0:
        return f"+{delta}"
    if delta < 0:
        return f"{delta}"
    return "±0"


def format_allin_result(user_id: int, delta: int, meaning: str,
                        comment: str = "") -> str:
    """採点結果の投稿。delta が正なら成功、それ以外は失敗。"""
    if delta > 0:
        lines = ["# ALL IN SUCCEEDED",
                 f"<@{user_id}> 正解！好感度{_signed(delta)}"]
    else:
        lines = ["# ALL IN FAILED",
                 f"<@{user_id}> 不正解…好感度{_signed(delta)}"]
    if meaning:
        lines.append(f"意味：{meaning}")
    if comment:
        lines.append(comment)
    return "\n".join(lines)


def format_allin_expired(user_id: int, penalty: int, meaning: str) -> str:
    """時間切れの投稿。不正解扱いでチャージ×0.5のマイナス。"""
    lines = ["# ALL IN FAILED",
             f"<@{user_id}> 時間切れ…好感度-{penalty}"]
    if meaning:
        lines.append(f"意味：{meaning}")
    return "\n".join(lines)


def format_allin_refund(user_id: int, charge: int, reason: str) -> str:
    """生成・採点ができず賭けが不成立になったときの投稿。"""
    return (f"# ALL IN\n<@{user_id}> {reason}\n"
            f"チャージ{charge}を返還しました。")


SURVEY_TEXT = ("こんにちは！\n"
               "あなたは文系・理系のどちらですか？\n"
               "(希望でも可)")


# ---------- 保存（JSON＋バックアップ） ----------

class ShiritoriStore:
    """重複チェック・進行状態・文理アンケート結果の保存。

    data の形:
    {"words": {正規化した用語: {"kanji", "subject", "date", "user_id"}},
     "last_term": str|None, "last_by_bot": bool, "last_activity": ISO時刻|None,
     "users": {user_id: {"field": "文系"|"理系"|None, "surveyed": bool,
                         "charge": int}},
     "daily": {日付: {user_id: [{"term", "subject", "field"}]}},
     "allin": None | {進行中のオールイン1問分}}
    daily は21時の好感度判定（知人のMuse）のための記録。
    charge はオールイン用のチャージ、allin は全体で同時に1問までの
    進行中オールイン（再起動後も回答期限・採点を継続するため保存する）。
    """

    def __init__(self, path: Path = STATE_FILE, backup_path: Path = BACKUP_FILE):
        self.path = Path(path)
        self.backup_path = Path(backup_path)
        self.data = self._load()

    def _load(self) -> dict:
        for path in (self.path, self.backup_path):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                continue
        return {"words": {}, "last_term": None, "last_by_bot": False,
                "last_activity": None, "users": {}, "daily": {},
                "daily_affinity_sent": {}, "allin": None}

    def is_daily_affinity_sent(self, day: str) -> bool:
        """その日の好感度判定を送信済みかどうか（送信済み日付の記録）。"""
        return day in (self.data.get("daily_affinity_sent") or {})

    def mark_daily_affinity_sent(self, day: str, anchor_id: int,
                                 via: str) -> None:
        """その日の好感度判定を送信済みとして記録する（永続化する）。"""
        sent = self.data.setdefault("daily_affinity_sent", {})
        sent[day] = {"sent_at": datetime.now(JST).isoformat(),
                     "anchor_id": str(anchor_id), "via": via}
        self.save()

    def save(self):
        """本体JSONに保存し、同じ内容をバックアップにも保存する。"""
        text = json.dumps(self.data, ensure_ascii=False)
        for path in (self.path, self.backup_path):
            try:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                LOGGER.warning("しりとりの保存に失敗しました: %s", path)

    def is_duplicate(self, term: str) -> bool:
        return normalize_term(term) in self.data["words"]

    def first_date(self, term: str) -> str:
        entry = self.data["words"].get(normalize_term(term)) or {}
        return entry.get("date", "")

    def record_word(self, term: str, kanji: str, subject: str, user_id: int,
                    *, by_bot: bool = False, record_daily: bool = True,
                    now: datetime | None = None):
        now = now or datetime.now(JST)
        key = normalize_term(term)
        self.data["words"][key] = {
            "kanji": kanji, "subject": subject,
            "date": now.strftime("%m/%d"), "user_id": user_id,
        }
        self.data["last_term"] = term
        self.data["last_by_bot"] = by_bot
        self.data["last_activity"] = now.isoformat()
        if not by_bot and record_daily:
            day = now.date().isoformat()
            daily = self.data["daily"].setdefault(day, {})
            daily.setdefault(str(user_id), []).append({
                "term": term, "subject": subject,
                "field": field_of(subject) or "",
            })
        self.save()

    def update_word_subject(self, term: str, subject: str, user_id: int):
        """判定で科目が決まった用語の記録を更新する（仮記録の補完）。

        words の科目と、その日の daily 記録の同じ用語の科目・文理を入れる。
        """
        key = normalize_term(term)
        entry = self.data["words"].get(key)
        if entry is not None:
            entry["subject"] = subject
        for day_entries in (self.data["daily"] or {}).values():
            for e in day_entries.get(str(user_id), []):
                if normalize_term(e.get("term", "")) == key and not e.get("penalty"):
                    e["subject"] = subject
                    e["field"] = field_of(subject) or ""
        self.save()

    def correct_word_reading(self, old_reading: str, new_reading: str,
                             user_id: int) -> bool:
        """辞書の誤読で仮記録した用語を、正しい読みへ付け替える。

        words のキーと、その日の daily 記録の用語を直す。まだ最新の語なら
        last_term も直し、次の開始文字が正しい読みの末尾になるようにする
        （しりとりが先へ進んでいる場合は last_term には触らない）。
        正しい読みが既出として記録済みなら、そちらの記録を残して
        誤読側の記録だけを消す。直したら True。
        """
        old_key = normalize_term(old_reading)
        new_key = normalize_term(new_reading)
        if not old_key or not new_key or old_key == new_key:
            return False
        entry = self.data["words"].pop(old_key, None)
        if entry is not None and new_key not in self.data["words"]:
            self.data["words"][new_key] = entry
        for day_entries in (self.data["daily"] or {}).values():
            for e in day_entries.get(str(user_id), []):
                if (normalize_term(e.get("term", "")) == old_key
                        and not e.get("penalty")):
                    e["term"] = new_key
        if normalize_term(self.data.get("last_term") or "") == old_key:
            self.data["last_term"] = new_key
        self.save()
        return True

    def record_penalty(self, user_id: int, term: str, reason: str,
                       now: datetime | None = None):
        """判定でダメだった用語を、21時の好感度減点の対象として記録する。

        用語自体は重複チェックの記録に残したままにする（ここでは消さない）。
        """
        now = now or datetime.now(JST)
        day = now.date().isoformat()
        daily = self.data["daily"].setdefault(day, {})
        daily.setdefault(str(user_id), []).append({
            "term": term, "reason": reason, "penalty": True,
            "subject": "", "field": "",
        })
        self.save()

    def correct_ng(self, term: str, reading: str, subject: str,
                   user_id: int, *, now: datetime | None = None) -> dict:
        """ng判定へのチャレンジが認められた用語を是正する。

        仮記録済みの words の表記・科目・回答者を正しい値へ更新し
        （無ければ作る。既存の date は保持する）、daily の通常記録の
        科目・文理も更新して、同じ用語の penalty 記録（全日付分）を
        取り消す。あわせて last_term をこの用語の読みへ上書きする。
        チャレンジの再確認中にしりとりが先へ進んでいても、割り込み
        投稿で示す次の開始文字と Bot 内部の開始文字を一致させるため
        で、last_by_bot は False、last_activity は現在時刻にする。
        削除した penalty 件数と次の開始文字を返す。
        """
        now = now or datetime.now(JST)
        key = normalize_term(reading)
        # daily の記録は読みで入っているが、表記で入っていた分も拾う
        keys = {key, normalize_term(term)} - {""}
        words = self.data.setdefault("words", {})
        entry = words.get(key)
        if entry is None:
            entry = {"date": now.strftime("%m/%d")}
            words[key] = entry
        entry["kanji"] = term
        entry["subject"] = subject
        entry["user_id"] = user_id
        entry.setdefault("date", now.strftime("%m/%d"))
        removed = 0
        for day_entries in (self.data.get("daily") or {}).values():
            entries = day_entries.get(str(user_id))
            if not entries:
                continue
            kept = []
            for e in entries:
                if normalize_term(e.get("term", "")) not in keys:
                    kept.append(e)
                elif e.get("penalty"):
                    removed += 1
                else:
                    e["subject"] = subject
                    e["field"] = field_of(subject) or ""
                    kept.append(e)
            day_entries[str(user_id)] = kept
        self.data["last_term"] = key
        self.data["last_by_bot"] = False
        self.data["last_activity"] = now.isoformat()
        self.save()
        return {"removed_penalties": removed,
                "next_kana": effective_last_kana(key)}

    def set_field(self, user_id: int, field: str):
        user = self.data.setdefault("users", {}).setdefault(str(user_id), {})
        user["field"] = field
        user["surveyed"] = True
        self.save()

    # ---------- オールインのチャージと進行状態 ----------

    def charge_of(self, user_id: int) -> int:
        """ユーザーの現在のチャージ。未登録・不正値は0。"""
        user = (self.data.get("users") or {}).get(str(user_id)) or {}
        try:
            return max(0, int(user.get("charge") or 0))
        except (TypeError, ValueError):
            return 0

    def add_charge(self, user_id: int, amount: int) -> int:
        """チャージを増減して新しい合計を返す（0未満にはならない）。"""
        user = self.data.setdefault("users", {}).setdefault(str(user_id), {})
        total = max(0, self.charge_of(user_id) + int(amount))
        user["charge"] = total
        self.save()
        return total

    def spend_all_charge(self, user_id: int) -> int:
        """チャージを全て消費し、消費した量を返す（オールイン発動）。"""
        amount = self.charge_of(user_id)
        if amount:
            user = self.data.setdefault("users", {}).setdefault(
                str(user_id), {})
            user["charge"] = 0
            self.save()
        return amount

    def allin_state(self) -> dict | None:
        """進行中のオールイン（全体で同時に1問まで）。無ければ None。"""
        state = self.data.get("allin")
        return state if isinstance(state, dict) and state else None

    def set_allin_state(self, state: dict | None):
        self.data["allin"] = state
        self.save()

    def field_of_user(self, user_id: int) -> str | None:
        return (self.data["users"].get(str(user_id)) or {}).get("field")

    def needs_survey(self, user_id: int) -> bool:
        return not (self.data["users"].get(str(user_id)) or {}).get("surveyed", False)

    def daily_summary(self, day: str | None = None) -> dict:
        """21時の好感度判定（知人のMuse）へのフック。

        指定日の送信記録を {user_id: {"field", "subjects": [...],
        "terms": [...], "penalties": [{"term", "reason"}]}} で返す。
        penalties は判定でダメだった用語で、21時の減点対象になる。
        判定・反映は知人側で行う。ここでは集計だけする。
        """
        day = day or datetime.now(JST).date().isoformat()
        out = {}
        for user_id, entries in (self.data["daily"].get(day) or {}).items():
            normal = [e for e in entries if not e.get("penalty")]
            out[user_id] = {
                "field": self.field_of_user(int(user_id)),
                "subjects": [e.get("subject", "") for e in normal],
                "terms": [e.get("term", "") for e in normal],
                "penalties": [{"term": e.get("term", ""), "reason": e.get("reason", "")}
                              for e in entries if e.get("penalty")],
            }
        return out


class FieldSurveyView(discord.ui.View):
    """初回回答時にDMで送る文系／理系アンケート。"""

    def __init__(self, store: ShiritoriStore, user_id: int):
        super().__init__(timeout=None)
        self.store = store
        self.user_id = user_id

    async def _answer(self, interaction: discord.Interaction, field: str):
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                "このアンケートはあなた宛ではありません。", ephemeral=True)
            return
        self.store.set_field(self.user_id, field)
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content=f"{SURVEY_TEXT}\n\n{field}ですね！ありがとうございます。",
            view=self)

    @discord.ui.button(label="文系", style=discord.ButtonStyle.primary)
    async def bunkei(self, interaction: discord.Interaction,
                     button: discord.ui.Button):
        await self._answer(interaction, "文系")

    @discord.ui.button(label="理系", style=discord.ButtonStyle.success)
    async def rikei(self, interaction: discord.Interaction,
                    button: discord.ui.Button):
        await self._answer(interaction, "理系")


class Shiritori(commands.Cog):
    """分野限定しりとり。"""

    shiritori = app_commands.Group(name="shiritori", description="分野限定しりとり",
                                    guild_only=True)

    def __init__(self, bot: commands.Bot, store: ShiritoriStore | None = None):
        self.bot = bot
        config = getattr(bot, "config", {}) or {}
        self.api_key = config.get("GROQ_API") or config.get("GROQ_API_KEY") or ""
        self.model = config.get("GROQ_MODEL") or GROQ_MODEL
        self.base_url = (config.get("GROQ_BASE_URL") or GROQ_BASE_URL).rstrip("/")
        state_path = config.get("SHIRITORI_STATE_PATH") or STATE_FILE
        backup_path = config.get("SHIRITORI_BACKUP_PATH") or BACKUP_FILE
        self.store = store or ShiritoriStore(state_path, backup_path)
        self._session: aiohttp.ClientSession | None = None
        self._bot_turn_pending = False
        self._bot_turn_task: asyncio.Task | None = None
        self._last_decide_request: datetime | None = None
        self._judge_tasks: list[asyncio.Task] = []
        self._daily_watch_tasks: list[asyncio.Task] = []
        self._daily_catch_up_task: asyncio.Task | None = None
        self._allin_tasks: list[asyncio.Task] = []
        self._allin_resume_task: asyncio.Task | None = None
        # オールインの発動・回答・判定文投稿を直列化するロック
        # （全体で同時に1問まで、最初の回答だけ有効、を守るため）。
        self._allin_lock = asyncio.Lock()
        # 同時回答の競合を防ぐロック。チェック→記録→目印までを
        # 1つの回答ずつ直列化する（読みの解決はロックの外）。
        self._answer_lock = asyncio.Lock()

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS))
        self._idle_loop.start()
        self._daily_affinity_loop.start()
        self._daily_catch_up_task = asyncio.create_task(
            self._catch_up_daily_affinity())
        self._allin_resume_task = asyncio.create_task(self._resume_allin())

    async def cog_unload(self):
        self._idle_loop.cancel()
        self._daily_affinity_loop.cancel()
        if self._daily_catch_up_task is not None:
            self._daily_catch_up_task.cancel()
            self._daily_catch_up_task = None
        for task in self._daily_watch_tasks:
            task.cancel()
        self._daily_watch_tasks = []
        if self._allin_resume_task is not None:
            self._allin_resume_task.cancel()
            self._allin_resume_task = None
        for task in self._allin_tasks:
            task.cancel()
        self._allin_tasks = []
        if self.session:
            await self.session.close()

    # ---------- 読みの解決（辞書 → Groq） ----------

    async def _resolve_reading(self, text: str) -> str:
        """用語のひらがな読みを決める。読めなければ "" を返す。

        かな入力ならそのまま。漢字・カタカナは辞書（pykakasi）を先に試し、
        辞書で読めたらGroqは呼ばない。辞書で読めない英語はe2kで読み、
        e2kでも読めないものだけGroqに回す。
        """
        if is_kana_only(text):
            return normalize_term(text)
        reading = dictionary_reading(text)
        if reading:
            return reading
        reading = english_reading(text)
        if reading:
            return reading
        data = await self._groq_json(build_reading_prompt(text),
                                     parser=parse_reading_response)
        reading = (data.get("kana") or "").strip()
        return reading if is_kana_only(reading) else ""

    # ---------- Groq ----------

    async def _groq_json(self, prompt: str,
                         parser=parse_reading_response) -> dict:
        """Groqに短いJSON返答を求める。429は retry-after を待って再試行。

        v0.3ではGroqは読み変換だけを担当する（既定の parser は
        parse_reading_response）。
        """
        if not self.api_key:
            return {}
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_completion_tokens": 200,
        }
        if self.model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        last_error: Exception | None = None
        for attempt in range(JUDGE_MAX_RETRIES + 1):
            try:
                async with self.session.post(
                        f"{self.base_url}/chat/completions",
                        json=payload, headers=headers) as resp:
                    if resp.status == 429:
                        try:
                            wait = float(resp.headers.get("retry-after", "10"))
                        except ValueError:
                            wait = 10.0
                        last_error = RuntimeError("Groq HTTP 429")
                        LOGGER.info("しりとり Groq 429: %.0f秒待って再試行 (%d/%d)",
                                    wait, attempt + 1, JUDGE_MAX_RETRIES)
                        await asyncio.sleep(min(wait, 30) + 1)
                        continue
                    if resp.status >= 500:
                        last_error = RuntimeError(f"Groq HTTP {resp.status}")
                        await asyncio.sleep(2)
                        continue
                    if resp.status != 200:
                        body = await resp.text()
                        raise RuntimeError(f"Groq HTTP {resp.status}: {body[:200]}")
                    data = await resp.json()
            except (aiohttp.ClientError, asyncio.TimeoutError) as error:
                last_error = error
                await asyncio.sleep(2)
                continue
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            return parser(text)
        LOGGER.warning("しりとりのGroq判定に失敗しました: %s", last_error)
        return {}

    def _relay_cog(self):
        """リレーCog（cogs/relay_bridge.py）を返す。未登録・取得失敗なら None。"""
        try:
            return self.bot.get_cog("RelayBridge")
        except Exception:
            return None

    async def _delete_quietly(self, message):
        try:
            await message.delete()
        except Exception:
            pass

    async def _request_bot_decide(self, channel, start_kana: str):
        """Botが今、用語を出すかどうかを連携先Claudeにリレーで聞く。

        出すかどうかは連携先Claudeが決める（Bot側の気まぐれ参加はない）。
        考え中の目印メッセージを投稿し、それをアンカーにしてタスクを
        キューへ入れる。返信が10分以内に来なければ黙ってやめる
        （Groqへのフォールバックなし）。待ち受けは _watch_bot_decide が行う。
        前回の依頼から30分未満のときと、待ち受け中の依頼があるときは送らない。
        """
        if self._bot_turn_pending:
            return
        if self._last_decide_request is not None and (
                datetime.now(JST) - self._last_decide_request
                < timedelta(minutes=DECIDE_MIN_INTERVAL_MINUTES)):
            return
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return
        anchor_text = "🤔 しりとりが30分止まってるけど、出すか考え中…"
        try:
            anchor = await channel.send(anchor_text)
        except discord.HTTPException:
            return
        used = list(self.store.data.get("words", {}).keys())
        content = build_bot_decide_task_content(start_kana, used)
        try:
            ok = await relay.enqueue_task(anchor, BOT_DECIDE_KIND, content,
                                          author="しりとり")
        except Exception:
            LOGGER.exception("しりとりのBot用語の依頼に失敗")
            ok = False
        if not ok:
            await self._delete_quietly(anchor)
            return
        self._last_decide_request = datetime.now(JST)
        self._bot_turn_pending = True
        self._bot_turn_task = asyncio.create_task(
            self._watch_bot_decide(channel, anchor, start_kana))

    async def _watch_bot_decide(self, channel, anchor, start_kana: str):
        """連携先Claudeの「出すかどうか」の返信を待つ。

        返信は /relay/reply でアンカーへの返信としてそのまま投稿される。
        リプライ形式の投稿は on_message の判定対象外のため、素の用語
        （ひらがな・漢字・英語）でも消して通常投稿として出し直し、
        on_messageの自分投稿の判定に任せる。目印も消して終わる。
        JSONで返ってきた場合は、用語だけを取り出してBotの用語として
        新たに投稿し直す（旧 kind の返信形式への互換。判定文を直接
        投稿するのではなく、on_messageの判定を通すため）。JSONから
        用語が取れなければ、黙ってやめる。
        無言・タイムアウト・不正な返信のときは黙ってやめる
        （Groqでは考えない）。
        """
        relay = self._relay_cog()
        try:
            waited = 0
            silent = False
            while waited < BOT_DECIDE_TIMEOUT_SECONDS:
                await asyncio.sleep(BOT_DECIDE_POLL_SECONDS)
                waited += BOT_DECIDE_POLL_SECONDS
                item = await relay.queue.get(str(anchor.id)) if relay else None
                if item is not None and item.get("state") == "done" \
                        and not item.get("silent"):
                    raw = None
                    result_id = item.get("result_message_id")
                    if result_id:
                        try:
                            raw = await channel.fetch_message(int(result_id))
                        except (ValueError, discord.HTTPException):
                            raw = None
                    if raw is None:
                        await self._delete_quietly(anchor)
                        return
                    raw_text = (raw.content or "").strip()
                    if is_bot_output(raw_text):
                        # Botの出力に似た返信（判定文など）は用語ではない
                        await self._delete_quietly(raw)
                        await self._delete_quietly(anchor)
                        return
                    term = parse_bot_turn_reply(raw_text)
                    if term:
                        # JSON返信：用語だけをBotの用語として投稿し直す
                        await self._delete_quietly(raw)
                        try:
                            await channel.send(term["kana"])
                        except discord.HTTPException:
                            pass
                        await self._delete_quietly(anchor)
                        return
                    if "{" in raw_text:
                        # JSONの形だが用語が取れない返信は用語ではない
                        await self._delete_quietly(raw)
                        await self._delete_quietly(anchor)
                        return
                    # 素の用語：リプライ形式のままでは判定対象外になる
                    # ため、消して通常投稿として出し直し、on_messageの
                    # 判定に任せる。
                    await self._delete_quietly(raw)
                    try:
                        await channel.send(raw_text)
                    except discord.HTTPException:
                        pass
                    await self._delete_quietly(anchor)
                    return
                if item is not None and item.get("silent"):
                    silent = True
                    break  # 無言＝出さない。黙ってやめる
            # タイムアウト：遅れてきた返信を止め、目印を消す
            # （無言のときは項目は既に閉じているので止める必要はない）
            if not silent and relay is not None:
                await relay.mark_fallback_done(anchor.id)
            await self._delete_quietly(anchor)
        except Exception:
            LOGGER.exception("しりとりのBot用語の待ち受けに失敗")
            await self._delete_quietly(anchor)
        finally:
            self._bot_turn_pending = False

    # ---------- ユーザー回答の科目判定（連携先Claude） ----------

    async def _request_judgement(self, user_message, placeholder,
                                 term: str, reading: str, next_kana: str,
                                 *, by_bot: bool = False):
        """回答の科目判定を連携先Claudeにリレーで依頼する。

        ユーザー回答とBot自身の用語で共通。Bot自身の用語の場合は
        by_bot=True（分野は「Bot」で、文系／理系の区別なし）。
        判定の待ち受けは _watch_judgement が行う。リレー無効・依頼失敗の
        ときは何もしない（目印メッセージはそのまま残る）。
        """
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return
        if by_bot:
            content = build_judge_task_content(term, reading, "Bot",
                                               is_bot=True)
        else:
            field = self.store.field_of_user(user_message.author.id)
            content = build_judge_task_content(term, reading, field)
        try:
            ok = await relay.enqueue_task(placeholder, JUDGE_KIND, content,
                                          author="しりとり")
        except Exception:
            LOGGER.exception("しりとりの科目判定の依頼に失敗")
            ok = False
        if not ok:
            return
        task = asyncio.create_task(self._watch_judgement(
            user_message.channel, placeholder, user_message,
            term, reading, next_kana, by_bot=by_bot))
        self._judge_tasks.append(task)

    async def _watch_judgement(self, channel, placeholder, user_message,
                               term: str, reading: str, next_kana: str,
                               *, by_bot: bool = False):
        """連携先Claudeの科目判定の返信を待つ。

        ok なら目印メッセージを編集して判定結果（意味つき）を出し、✅ を付ける。
        さらに投稿者へのメンション付きで合格メッセージを別途送る。
        Bot自身の用語のときは送らない。
        ng なら目印を消し、❌ のメッセージを新たに送る。ユーザー回答の
        ときは21時の減点に記録するが、Bot自身の用語のときは減点しない
        （Botに好感度はない）。用語は重複チェックの記録に残したまま。
        判定が来ないときは何もしない（タイムアウト・Groqへの代替なし）。
        無言・不正な返信のときも何もしない（目印はそのまま残る）。

        判定JSONは /relay/result で項目に保存された result を直接読む
        （チャンネルに投稿されない）。result が無く result_message_id が
        ある場合は、従来通り投稿を読み取って削除する（移行期互換）。
        """
        relay = self._relay_cog()
        if relay is None:
            return
        ended_with_n = normalize_term(reading).endswith("ん")
        prev_kana = normalize_term(reading)[-2] if ended_with_n else ""
        try:
            while True:
                await asyncio.sleep(JUDGE_POLL_SECONDS)
                item = await relay.queue.get(str(placeholder.id)) if relay else None
                if item is None:
                    continue
                if item.get("silent"):
                    return  # 無言＝判定なし。何もしない
                if item.get("state") != "done":
                    continue
                result = item.get("result")
                if result is not None:
                    # /relay/result 経由。チャンネルには投稿されていない
                    judged = parse_judge_reply(
                        result if isinstance(result, str)
                        else json.dumps(result, ensure_ascii=False))
                else:
                    result_id = item.get("result_message_id")
                    if not result_id:
                        return
                    try:
                        raw = await channel.fetch_message(int(result_id))
                    except (ValueError, discord.HTTPException):
                        return
                    judged = parse_judge_reply(raw.content)
                    # 生の返信（JSON）はチャンネルに残さない
                    await self._delete_quietly(raw)
                if not judged:
                    return  # 不正な返信は何もしない
                if judged["verdict"] == "ok":
                    subject = judged["subject"]
                    # 判定が正しい読みを返したら、辞書の誤読で仮記録した
                    # 分を付け替える。表示する次の文字も正しい読みから出す。
                    corrected = judged.get("reading") or reading
                    if normalize_term(corrected) != normalize_term(reading):
                        self.store.correct_word_reading(
                            reading, corrected, user_message.author.id)
                        next_kana = effective_last_kana(corrected)
                        ended_with_n = normalize_term(corrected).endswith("ん")
                        prev_kana = (normalize_term(corrected)[-2]
                                     if ended_with_n and len(normalize_term(corrected)) >= 2
                                     else "")
                    self.store.update_word_subject(
                        corrected, subject, user_message.author.id)
                    charge = None
                    if not by_bot:
                        charge = self.store.add_charge(
                            user_message.author.id,
                            charge_for_difficulty(judged.get("difficulty")))
                    try:
                        await placeholder.edit(content=format_judged_with_meaning(
                            term, subject, judged.get("meaning", ""),
                            next_kana, ended_with_n=ended_with_n,
                            prev_kana=prev_kana, charge=charge))
                    except discord.HTTPException:
                        pass
                    if not by_bot:
                        try:
                            await channel.send(
                                f"<@{user_message.author.id}> ✅判定に合格しました\n"
                                "意味に嘘が含まれていればダウト！")
                        except discord.HTTPException:
                            pass
                    await self._react(placeholder, "✅")
                    return
                if judged["verdict"] == "ng":
                    reason = judged.get("reason", "")
                    if not by_bot:
                        self.store.record_penalty(
                            user_message.author.id, reading, reason)
                    await self._delete_quietly(placeholder)
                    try:
                        await user_message.reply(
                            format_ng(reading, reason), mention_author=False,
                            allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass
                    return
                return
        except Exception:
            LOGGER.exception("しりとりの科目判定の待ち受けに失敗")

    # ---------- オールイン ----------

    async def _reply_notice(self, message, text: str):
        """本人への短い知らせをリプライで送る（メンションは本文分だけ）。"""
        try:
            await message.reply(
                text, mention_author=False,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=True, roles=False))
        except discord.HTTPException:
            pass

    async def _send_allin_text(self, channel, text: str):
        """オールインの投稿を送る。失敗したら None。"""
        try:
            return await channel.send(
                text, allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=True, roles=False))
        except discord.HTTPException:
            return None

    def _apply_affinity(self, user_id: int, delta: int, reason: str) -> bool:
        """好感度へ増減を反映する。±200を超える分は分割して送る。

        Affinity Cog が無い・失敗した場合は False（呼び出し側で知らせる）。
        """
        if delta == 0:
            return True
        try:
            affinity = self.bot.get_cog("Affinity")
        except Exception:
            affinity = None
        if affinity is None:
            LOGGER.warning("オールインの好感度反映先がありません")
            return False
        remaining = int(delta)
        try:
            while remaining:
                chunk = max(-200, min(200, remaining))
                affinity.adjust_by_relay(user_id, chunk, reason,
                                         datetime.now(JST))
                remaining -= chunk
        except Exception:
            LOGGER.exception("オールインの好感度反映に失敗")
            return False
        return True

    def _claim_allin(self, state: dict, stage: str | None = None) -> bool:
        """進行中オールインの終了権を取る（返還・結果の二重処理防止）。

        保存中の状態が渡された state と同じ（本人・発動時刻が一致）
        ときだけ消して True を返す。
        """
        current = self.store.allin_state()
        if current is None:
            return False
        if str(current.get("user_id")) != str(state.get("user_id")) \
                or current.get("created_at") != state.get("created_at"):
            return False
        if stage is not None and current.get("stage") != stage:
            return False
        self.store.set_allin_state(None)
        return True

    async def _finish_allin_refund(self, channel, state: dict, reason: str,
                                   stage: str | None = None):
        """賭け不成立としてチャージを全額返還し、知らせる。"""
        if not self._claim_allin(state, stage=stage):
            return
        charge = int(state.get("charge") or 0)
        self.store.add_charge(int(state["user_id"]), charge)
        await self._send_allin_text(
            channel, format_allin_refund(int(state["user_id"]), charge,
                                         reason))

    async def _handle_allin_trigger(self, message, parsed: dict):
        """「オールイン 科目」の発動。チャージ全消費で生成を依頼する。"""
        user_id = message.author.id
        async with self._allin_lock:
            if self.store.allin_state() is not None:
                await self._reply_notice(
                    message,
                    f"<@{user_id}> オールイン問題が進行中です。"
                    "終わるまで待ってください（全体で同時に1問まで）。")
                return
            subject = parsed.get("subject")
            if not subject:
                hint = ("「地」は地学と地理のどちらですか？"
                        if parsed.get("ambiguous") else
                        "科目名も一緒に書いてください"
                        "（例: オールイン 数学、オールベット物理）。")
                await self._reply_notice(
                    message, f"<@{user_id}> 科目が特定できません。{hint}")
                return
            charge = self.store.charge_of(user_id)
            if charge <= 0:
                await self._reply_notice(
                    message,
                    f"<@{user_id}> チャージがありません。"
                    "しりとりに正解すると溜まります"
                    "（基礎+5／標準+10／難問+20）。")
                return
            relay = self._relay_cog()
            if relay is None or not relay.enabled:
                await self._reply_notice(
                    message,
                    f"<@{user_id}> 今はオールインを受け付けられません。"
                    "チャージは減っていません。")
                return
            # ここから発動確定。チャージを全て消費し、状態を保存する。
            self.store.spend_all_charge(user_id)
            state = {
                "user_id": str(user_id),
                "subject": subject,
                "charge": charge,
                "start_kana": expected_start(
                    self.store.data.get("last_term")),
                "stage": "generating",
                "attempt": 1,
                "rejected": [],
                "created_at": datetime.now(JST).isoformat(),
            }
            self.store.set_allin_state(state)
            anchor = await self._send_allin_text(
                message.channel,
                format_allin_start(user_id, charge, subject))
            if anchor is None:
                await self._finish_allin_refund(
                    message.channel, state, "投稿に失敗したため不成立です。")
                return
            state["anchor_message_id"] = str(anchor.id)
            self.store.set_allin_state(state)
            ok = await self._enqueue_allin_generation(anchor, state)
            if not ok:
                await self._finish_allin_refund(
                    message.channel, state,
                    "代打用語の依頼に失敗したため不成立です。")
                return
            self._allin_tasks.append(asyncio.create_task(
                self._watch_allin_generation(message.channel, anchor.id)))

    async def _enqueue_allin_generation(self, anchor, state: dict) -> bool:
        """代打用語＋記述問題の生成を連携先Claudeへ依頼する。"""
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return False
        payload = build_allin_payload(
            int(state["user_id"]), state["subject"],
            state.get("start_kana"), int(state["charge"]),
            self.store.field_of_user(int(state["user_id"])),
            list(self.store.data.get("words", {}).keys()),
            attempt=int(state.get("attempt") or 1),
            rejected=state.get("rejected") or [])
        try:
            return bool(await relay.enqueue_task(
                anchor, ALLIN_KIND, build_allin_task_content(payload),
                author="しりとり", payload=payload,
                author_id=str(state["user_id"])))
        except Exception:
            LOGGER.exception("オールインの生成依頼に失敗")
            return False

    async def _relay_result_text(self, channel, item: dict) -> str | None:
        """リレー項目の result を文字列で返す。無ければ None。

        result が無く result_message_id がある場合は投稿を読み取って
        削除する（判定と同じ移行期互換）。
        """
        result = item.get("result")
        if result is not None:
            return result if isinstance(result, str) else json.dumps(
                result, ensure_ascii=False)
        result_id = item.get("result_message_id")
        if not result_id:
            return None
        try:
            raw = await channel.fetch_message(int(result_id))
        except (ValueError, discord.HTTPException):
            return None
        text = raw.content
        await self._delete_quietly(raw)
        return text

    def _validate_allin_term(self, state: dict, term_data: dict) -> str:
        """代打用語が条件に合うか確かめる。合えば ""、ダメなら理由。"""
        if not term_data:
            return "返信の形式が不正です"
        subject = term_data.get("subject") or state["subject"]
        if subject != state["subject"]:
            return f"科目が違います（{subject}）"
        start = state.get("start_kana")
        if start and term_data["reading"][0] != start:
            return f"開始文字「{start}」と合いません"
        if self.store.is_duplicate(term_data["reading"]) \
                or self.store.is_duplicate(term_data["term"]):
            return "すでに出ている用語です"
        return ""

    async def _watch_allin_generation(self, channel, anchor_id: int):
        """代打用語の生成を待つ。条件に合わなければ最大3回まで再依頼し、
        ダメならチャージを全額返還する。無言・タイムアウトも返還。
        """
        relay = self._relay_cog()
        if relay is None:
            return
        waited = 0.0
        try:
            while True:
                state = self.store.allin_state()
                if state is None or state.get("stage") != "generating":
                    return
                if waited >= ALLIN_GENERATE_TIMEOUT_SECONDS:
                    await relay.mark_fallback_done(anchor_id)
                    await self._finish_allin_refund(
                        channel, state,
                        "代打用語の生成が間に合わなかったため不成立です。")
                    return
                await asyncio.sleep(ALLIN_POLL_SECONDS)
                waited += ALLIN_POLL_SECONDS
                item = await relay.queue.get(str(anchor_id))
                if item is None:
                    continue
                if item.get("silent") \
                        or item.get("state") == "fallback_done":
                    await self._finish_allin_refund(
                        channel, state,
                        "代打用語を作れなかったため不成立です。")
                    return
                if item.get("state") != "done":
                    continue
                text = await self._relay_result_text(channel, item)
                term_data = parse_allin_reply(text or "")
                reason = self._validate_allin_term(state, term_data)
                if reason:
                    rejected = list(state.get("rejected") or [])
                    rejected.append({
                        "term": term_data.get("term", ""),
                        "reading": term_data.get("reading", ""),
                        "reason": reason})
                    state["rejected"] = rejected
                    if int(state.get("attempt") or 1) >= ALLIN_MAX_ATTEMPTS:
                        await self._finish_allin_refund(
                            channel, state,
                            "条件に合う代打用語を作れなかったため不成立です。")
                        return
                    state["attempt"] = int(state.get("attempt") or 1) + 1
                    self.store.set_allin_state(state)
                    anchor = await self._send_allin_text(
                        channel,
                        "-# オールインの代打用語が条件に合わなかったので、"
                        "もう一度考えています…")
                    if anchor is None or not await \
                            self._enqueue_allin_generation(anchor, state):
                        await self._finish_allin_refund(
                            channel, state,
                            "代打用語の再依頼に失敗したため不成立です。")
                        return
                    state["anchor_message_id"] = str(anchor.id)
                    self.store.set_allin_state(state)
                    anchor_id = anchor.id
                    waited = 0.0
                    continue
                await self._post_allin_judged(channel, state, term_data)
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("オールインの生成待ち受けに失敗")

    async def _post_allin_judged(self, channel, state: dict,
                                 term_data: dict):
        """代打用語を記録し、意味を伏せた判定文＋記述問題を投稿する。

        代打用語はしりとりの割り込みとして記録する（生成中に通常回答で
        先へ進んでいても、次は代打用語の末尾から続ける）。21時の
        好感度判定とチャージには入れない。
        """
        async with self._allin_lock:
            current = self.store.allin_state()
            if current is None or current.get("stage") != "generating" \
                    or current.get("created_at") != state.get("created_at"):
                return
            subject = term_data.get("subject") or state["subject"]
            self.store.record_word(term_data["reading"], term_data["term"],
                                   subject, int(state["user_id"]),
                                   record_daily=False)
            next_kana = effective_last_kana(term_data["reading"])
            deadline = datetime.now(JST) + timedelta(
                seconds=ALLIN_ANSWER_TIMEOUT_SECONDS)
            state.update({
                "stage": "waiting_answer",
                "term": term_data["term"],
                "reading": term_data["reading"],
                "subject": subject,
                "meaning": term_data["meaning"],
                "question": term_data["question"],
                "next_kana": next_kana,
                "deadline": deadline.isoformat(),
            })
            judged = await self._send_allin_text(
                channel, format_allin_judged(
                    term_data["term"], subject, next_kana,
                    term_data["question"], int(state["charge"]),
                    deadline_unix=int(deadline.timestamp())))
            if judged is None:
                await self._finish_allin_refund(
                    channel, state, "問題の投稿に失敗したため不成立です。")
                return
            state["judged_message_id"] = str(judged.id)
            self.store.set_allin_state(state)
        self._allin_tasks.append(asyncio.create_task(
            self._watch_allin_expiry(channel)))

    async def _watch_allin_expiry(self, channel):
        """回答期限（30分）を監視し、時間切れなら不正解扱いにする。"""
        try:
            while True:
                state = self.store.allin_state()
                if state is None or state.get("stage") != "waiting_answer":
                    return
                try:
                    deadline = datetime.fromisoformat(state["deadline"])
                except (KeyError, TypeError, ValueError):
                    return
                if datetime.now(JST) >= deadline:
                    await self._expire_allin(channel, state)
                    return
                await asyncio.sleep(ALLIN_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("オールインの期限監視に失敗")

    async def _expire_allin(self, channel, state: dict):
        """時間切れ: チャージ×0.5（四捨五入）のマイナスで終了する。"""
        if not self._claim_allin(state, stage="waiting_answer"):
            return
        charge = int(state.get("charge") or 0)
        penalty = allin_expiry_penalty(charge)
        applied = self._apply_affinity(
            int(state["user_id"]), -penalty,
            f"しりとり オールイン時間切れ（{state.get('subject')}）")
        text = format_allin_expired(int(state["user_id"]), penalty,
                                    state.get("meaning", ""))
        if not applied:
            text += "\n-# 好感度への反映に失敗しました"
        await self._send_allin_text(channel, text)

    async def _handle_allin_answer(self, message, text: str):
        """代打判定文へのリプライを本人の回答として受け付ける。

        他人の回答・ダウト／チャレンジ・オールイン発動の形は無効。
        本人の最初の回答だけが有効で、採点を連携先Claudeへ依頼する。
        """
        state = self.store.allin_state()
        if state is None or state.get("stage") != "waiting_answer":
            return
        reference = getattr(message, "reference", None)
        if reference is None or str(getattr(reference, "message_id", "")) \
                != str(state.get("judged_message_id")):
            return
        if str(message.author.id) != str(state.get("user_id")):
            return  # 他人の回答は無効
        if is_doubt_or_challenge(text) or is_allin_post(text):
            return  # ダウト／チャレンジは対象外、発動の形も回答にしない
        created = getattr(message, "created_at", None)
        try:
            deadline = datetime.fromisoformat(state["deadline"])
        except (KeyError, TypeError, ValueError):
            deadline = None
        if deadline is not None and isinstance(created, datetime) \
                and created.astimezone(JST) > deadline:
            return  # 期限を過ぎた回答は無効（時間切れ処理に任せる）
        async with self._allin_lock:
            current = self.store.allin_state()
            if current is None or current.get("stage") != "waiting_answer" \
                    or current.get("created_at") != state.get("created_at"):
                return
            state = current
            state["stage"] = "scoring"
            state["answer"] = text
            state["answer_message_id"] = str(message.id)
            self.store.set_allin_state(state)
            relay = self._relay_cog()
            payload = build_allin_answer_payload(state, text)
            ok = False
            if relay is not None and relay.enabled:
                try:
                    ok = bool(await relay.enqueue_task(
                        message, ALLIN_ANSWER_KIND,
                        build_allin_answer_task_content(payload),
                        author="しりとり", payload=payload,
                        author_id=str(state["user_id"])))
                except Exception:
                    LOGGER.exception("オールインの採点依頼に失敗")
            if not ok:
                await self._finish_allin_refund(
                    message.channel, state,
                    "採点の依頼に失敗したため不成立です。")
                return
            self._allin_tasks.append(asyncio.create_task(
                self._watch_allin_answer(message.channel, message.id)))

    async def _watch_allin_answer(self, channel, anchor_id: int):
        """採点結果を待つ。無言・不正・タイムアウトは賭け不成立で返還。"""
        relay = self._relay_cog()
        if relay is None:
            return
        waited = 0.0
        try:
            while True:
                state = self.store.allin_state()
                if state is None or state.get("stage") != "scoring":
                    return
                if waited >= ALLIN_SCORE_TIMEOUT_SECONDS:
                    await relay.mark_fallback_done(anchor_id)
                    await self._finish_allin_refund(
                        channel, state,
                        "採点が間に合わなかったため不成立です。")
                    return
                await asyncio.sleep(ALLIN_POLL_SECONDS)
                waited += ALLIN_POLL_SECONDS
                item = await relay.queue.get(str(anchor_id))
                if item is None:
                    continue
                if item.get("silent") \
                        or item.get("state") == "fallback_done":
                    await self._finish_allin_refund(
                        channel, state, "採点できなかったため不成立です。")
                    return
                if item.get("state") != "done":
                    continue
                text = await self._relay_result_text(channel, item)
                result = parse_allin_answer_reply(text or "")
                delta = allin_delta(int(state.get("charge") or 0), result)
                if delta is None:
                    await self._finish_allin_refund(
                        channel, state, "採点結果が不正なため不成立です。")
                    return
                if not self._claim_allin(state, stage="scoring"):
                    return
                applied = self._apply_affinity(
                    int(state["user_id"]), delta,
                    f"しりとり オールイン（{state.get('subject')}）")
                text_out = format_allin_result(
                    int(state["user_id"]), delta,
                    state.get("meaning", ""), result.get("comment", ""))
                if not applied:
                    text_out += "\n-# 好感度への反映に失敗しました"
                await self._send_allin_text(channel, text_out)
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("オールインの採点待ち受けに失敗")

    async def _resume_allin(self):
        """再起動時に進行中のオールインの待ち受けを再開する。"""
        try:
            await self.bot.wait_until_ready()
            state = self.store.allin_state()
            if state is None:
                return
            channel = self.bot.get_channel(CHANNEL_ID)
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(CHANNEL_ID)
                except Exception:
                    return
            stage = state.get("stage")
            if stage == "generating" and state.get("anchor_message_id"):
                self._allin_tasks.append(asyncio.create_task(
                    self._watch_allin_generation(
                        channel, int(state["anchor_message_id"]))))
            elif stage == "waiting_answer":
                self._allin_tasks.append(asyncio.create_task(
                    self._watch_allin_expiry(channel)))
            elif stage == "scoring" and state.get("answer_message_id"):
                self._allin_tasks.append(asyncio.create_task(
                    self._watch_allin_answer(
                        channel, int(state["answer_message_id"]))))
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("オールインの再開に失敗")

    # ---------- 30分停止時の再開 ----------

    @tasks.loop(seconds=IDLE_CHECK_SECONDS)
    async def _idle_loop(self):
        last = self.store.data.get("last_activity")
        if not last or self.store.data.get("last_by_bot"):
            return
        try:
            last_dt = datetime.fromisoformat(last)
        except ValueError:
            return
        if datetime.now(JST) - last_dt < timedelta(minutes=IDLE_MINUTES):
            return
        channel = self.bot.get_channel(CHANNEL_ID)
        if channel is None:
            return
        start = expected_start(self.store.data.get("last_term"))
        if start:
            await self._request_bot_decide(channel, start)

    @_idle_loop.before_loop
    async def _before_idle_loop(self):
        await self.bot.wait_until_ready()

    # ---------- 毎日の好感度判定（21時・知人のMuse） ----------

    async def _send_daily_affinity(self, day: date, *, via: str) -> str:
        """その日の好感度判定を連携先Claudeへ送る（自動送信と管理者コマンドの共通処理）。

        戻り値: "sent" | "empty" | "already_sent" | "no_channel" |
        "no_relay" | "failed"。送信記録が空の日は送らない。送信済みの日は
        送らない。送信に成功したら送信済み日付を永続化する。
        """
        day_str = day.isoformat()
        if self.store.is_daily_affinity_sent(day_str):
            return "already_sent"
        summary = self.store.daily_summary(day_str)
        if not summary:
            return "empty"
        channel = self.bot.get_channel(CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(CHANNEL_ID)
            except Exception:
                return "no_channel"
            if channel is None:
                return "no_channel"
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return "no_relay"
        try:
            anchor = await channel.send(DAILY_ANCHOR_TEXT)
        except discord.HTTPException:
            return "failed"
        content = build_daily_affinity_task_content(day_str, summary)
        try:
            ok = await relay.enqueue_task(anchor, DAILY_KIND, content,
                                          author="しりとり")
        except Exception:
            LOGGER.exception("しりとりの好感度判定の依頼に失敗")
            ok = False
        if not ok:
            await self._delete_quietly(anchor)
            return "failed"
        self.store.mark_daily_affinity_sent(day_str, anchor.id, via)
        self._daily_watch_tasks.append(asyncio.create_task(
            self._watch_daily_affinity(channel, anchor)))
        return "sent"

    async def _watch_daily_affinity(self, channel, anchor):
        """好感度判定タスクの完了・タイムアウトだけを監視する。

        増減は POST /relay/affinity-adjust 経由のため、BotはDiscordへの
        返信を待たない。知人Museが /relay/result か /relay/silent で
        タスクを閉じたらアンカーを消す。タイムアウトしたら
        mark_fallback_done で遅れてきた増減を止め、アンカーを消す。
        """
        relay = self._relay_cog()
        try:
            waited = 0
            while waited < DAILY_WATCH_TIMEOUT_SECONDS:
                await asyncio.sleep(DAILY_WATCH_POLL_SECONDS)
                waited += DAILY_WATCH_POLL_SECONDS
                item = await relay.queue.get(str(anchor.id)) if relay else None
                if item is not None and item.get("state") in ("done", "fallback_done"):
                    await self._delete_quietly(anchor)
                    return
            if relay is not None:
                await relay.mark_fallback_done(anchor.id)
            await self._delete_quietly(anchor)
        except asyncio.CancelledError:
            await self._delete_quietly(anchor)
            raise
        except Exception:
            LOGGER.exception("しりとりの好感度判定の待ち受けに失敗")
            await self._delete_quietly(anchor)

    async def _catch_up_daily_affinity(self):
        """21:00にBotが落ちていて後から起動した場合の遅れ送信。

        起動時に当日21:00を過ぎていて、その日の分が未送信なら当日中に
        遅れて送る。前の日以前の分は送らない（翌日に回さない）。
        """
        try:
            await self.bot.wait_until_ready()
            now = datetime.now(JST)
            if now.hour >= 21:
                await self._send_daily_affinity(now.date(), via="catch-up")
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("しりとりの好感度判定の遅れ送信に失敗")

    @tasks.loop(time=DAILY_TIME)
    async def _daily_affinity_loop(self):
        await self._send_daily_affinity(datetime.now(JST).date(), via="auto")

    @_daily_affinity_loop.before_loop
    async def _before_daily_affinity_loop(self):
        await self.bot.wait_until_ready()

    @shiritori.command(name="daily-affinity",
                       description="今日分のしりとり好感度判定を知人Museへ送る（管理者だけ）")
    @app_commands.describe(day="対象日（YYYY-MM-DD、省略時は今日）")
    async def shiritori_daily_affinity(self, interaction: discord.Interaction,
                                       day: str | None = None):
        is_admin = bool(getattr(
            getattr(interaction.user, "guild_permissions", None),
            "administrator", False))
        if not is_admin:
            await interaction.response.send_message(
                "管理者だけが使えます。", ephemeral=True)
            return
        if day is None:
            target = datetime.now(JST).date()
        else:
            try:
                target = date.fromisoformat(day.strip())
            except ValueError:
                await interaction.response.send_message(
                    "日付は YYYY-MM-DD で指定してください。", ephemeral=True)
                return
        status = await self._send_daily_affinity(target, via="command")
        messages = {
            "sent": f"{target.isoformat()}分の好感度判定を送りました。",
            "empty": f"{target.isoformat()}分の送信記録がないため送りませんでした。",
            "already_sent": f"{target.isoformat()}分はすでに送信済みです。",
            "no_channel": "しりとりチャンネルが見つかりません。",
            "no_relay": "リレーが無効なため送れませんでした。",
            "failed": "送信に失敗しました。",
        }
        await interaction.response.send_message(
            messages.get(status, "送信に失敗しました。"), ephemeral=True)

    @shiritori.command(name="bunri",
                       description="しりとりの文系／理系を選択・変更する")
    @app_commands.describe(field="文系か理系か（省略すると現在の登録を表示）")
    @app_commands.choices(field=[
        app_commands.Choice(name="文系", value="文系"),
        app_commands.Choice(name="理系", value="理系"),
    ])
    async def shiritori_bunri(self, interaction: discord.Interaction,
                              field: app_commands.Choice[str] | None = None):
        current = self.store.field_of_user(interaction.user.id)
        if field is None:
            if current:
                text = (f"現在の登録は{current}です。\n"
                        "変更するには /shiritori bunri で文系／理系を選んでください。")
            else:
                text = ("文系／理系はまだ未登録です。\n"
                        "/shiritori bunri で文系／理系を選んでください。")
            await interaction.response.send_message(text, ephemeral=True)
            return
        self.store.set_field(interaction.user.id, field.value)
        opposite = "理系" if field.value == "文系" else "文系"
        if current == field.value:
            text = f"登録は{field.value}のままです。"
        elif current:
            text = f"登録を{current}から{field.value}に変更しました。"
        else:
            text = f"{field.value}で登録しました。"
        text += f"\n{field.value}の人は{opposite}科目の用語を出してください。"
        await interaction.response.send_message(text, ephemeral=True)

    # ---------- 回答の受付 ----------

    async def _react(self, message: discord.Message, emoji: str):
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            pass

    async def _send_survey(self, user: discord.abc.User) -> bool:
        """初回回答のユーザーにDMで文系／理系アンケートを送る。送れたら True。"""
        try:
            await user.send(SURVEY_TEXT,
                            view=FieldSurveyView(self.store, user.id))
            return True
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.info("しりとりのアンケートDMを送れませんでした: user=%s", user.id)
            return False

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None:
            return
        if message.channel.id != CHANNEL_ID:
            return
        text = (message.content or "").strip()
        if not text:
            return
        # 自分（Bot）名義の用語が投稿された場合も、ユーザーの回答と
        # 同じ流れで受付ける（読みを決め、仮記録して科目判定を
        # 連携先Claudeにリレーで依頼する。手動投稿分も含む）。
        # 判定結果・エラー・考え中表示など、Botの出力そのものは対象外なので、
        # 判定の返信でループすることはない。
        # 他のBotの投稿は従来どおり無視する。
        is_self = (self.bot.user is not None
                   and message.author.id == self.bot.user.id)
        if message.author.bot and not is_self:
            return
        # 何かのメッセージへのリプライは、メンションの有無に関係なく
        # 用語回答ではないので判定しない（ダウト／チャレンジ含む）。
        # 例外はオールインの代打判定文への本人の回答だけ。
        # Bot自身の用語投稿は通常投稿（リプライ形式ではない）なので
        # 影響しない。リレー返信で来たBot用語は _watch_bot_decide が
        # 通常投稿として出し直す。
        if is_reply_message(message):
            if not is_self and not message.author.bot:
                await self._handle_allin_answer(message, text)
            return
        if message.content.startswith("!"):
            return  # Botコマンドはしりとりの回答ではない
        # オールイン発動（「オールイン 数学」等）は用語判定の対象外。
        # Bot自身の投稿では発動しない。
        if not is_self:
            parsed_allin = parse_allin_request(text)
            if parsed_allin is not None:
                await self._handle_allin_trigger(message, parsed_allin)
                return
        # ダウト／チャレンジの返信は用語回答ではないので判定しない
        if is_doubt_or_challenge(text):
            return
        # ハイフン・ハッシュを含む回答は回答として見なさず無視する
        if any(c in text for c in ("-", "#", "－", "＃")):
            return
        if is_self and is_bot_output(text):
            return
        if is_self:
            await self._handle_self_term(message, text)
        else:
            await self._handle_user_answer(message, text)

    async def _handle_self_term(self, message: discord.Message, text: str):
        """Bot自身の用語（ひらがな・漢字・英語）の受付。

        ユーザー回答と同じ流れ。読みは辞書（pykakasi）を先に試し、辞書で読めない英語はe2kで読み、
        e2kでも読めないものだけGroqで読む。
        読みで末尾・重複をチェックし、通れば仮に記録して判定を
        待たずにしりとりを続ける。科目判定は連携先Claudeにリレーで
        依頼し、結果が出たら目印を編集する。判定でダメでも減点は
        しない（Botに好感度はない）。アンケートはしない。
        """
        # 読みを決める（かな入力はそのまま、漢字は辞書、英語はe2k、残りはGroq）
        reading = await self._resolve_reading(text)
        if not reading:
            await self._react(message, "❌")
            await message.reply(format_no_reading(), mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
            return

        # チェック→記録→目印までをロックで囲む。同時回答が同じ
        # last_term でチェックを通るのを防ぐ。判定の依頼はロックの外。
        placeholder = None
        async with self._answer_lock:
            # 前の語の末尾と合わなければエラー
            expected = expected_start(self.store.data.get("last_term"))
            if expected is not None and normalize_term(reading)[0] != expected:
                await self._react(message, "❌")
                await message.reply(format_mismatch(expected), mention_author=False,
                                    allowed_mentions=discord.AllowedMentions.none())
                return

            # 重複はエラー
            if self.store.is_duplicate(reading):
                await self._react(message, "❌")
                await message.reply(
                    format_duplicate(self.store.first_date(reading),
                                     expected_start(self.store.data.get("last_term")) or ""),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none())
                return

            next_kana = effective_last_kana(reading)
            ended_with_n = normalize_term(reading).endswith("ん")

            # 仮に記録する（科目は判定が出たら update_word_subject で入れる）。
            # しりとりは判定を待たずにここから続く。
            await self._react(message, "✅")
            self.store.record_word(reading, text, "", message.author.id,
                                   by_bot=True)

            # 判定中の目印メッセージを出す。
            # 目印は判定結果と同じ形で、科目と意味だけ「判定中」。
            try:
                placeholder = await message.reply(
                    format_judging(text, next_kana, ended_with_n=ended_with_n,
                                   prev_kana=normalize_term(reading)[-2] if ended_with_n else ""),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                placeholder = None
        if placeholder is not None:
            await self._request_judgement(message, placeholder, text,
                                          reading, next_kana, by_bot=True)

    async def _handle_user_answer(self, message: discord.Message, text: str):
        """ユーザー回答の受付（v0.3）。

        Groqは読みをひらがなに直すだけ。辞書（pykakasi）で読めた漢字と
        e2kで読めた英語はGroqを呼ばない。読みで末尾・重複をチェックし、
        通れば仮に記録して判定を待たずにしりとりを続ける。科目判定は
        連携先Claudeにリレーで依頼し、結果が出たら目印を編集する。
        """
        # 読みを決める（かな入力はそのまま、漢字は辞書、英語はe2k、残りはGroq）
        reading = await self._resolve_reading(text)
        if not reading:
            await self._react(message, "❌")
            await message.reply(format_no_reading(), mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
            return

        # チェック→記録→目印までをロックで囲む。同時回答が同じ
        # last_term でチェックを通るのを防ぐ。判定の依頼と
        # アンケートはロックの外。
        placeholder = None
        async with self._answer_lock:
            # 前の語の末尾と合わなければエラー
            expected = expected_start(self.store.data.get("last_term"))
            if expected is not None and normalize_term(reading)[0] != expected:
                await self._react(message, "❌")
                await message.reply(format_mismatch(expected), mention_author=False,
                                    allowed_mentions=discord.AllowedMentions.none())
                return

            # 重複はエラー
            if self.store.is_duplicate(reading):
                await self._react(message, "❌")
                await message.reply(
                    format_duplicate(self.store.first_date(reading),
                                     expected_start(self.store.data.get("last_term")) or ""),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none())
                return

            next_kana = effective_last_kana(reading)
            ended_with_n = normalize_term(reading).endswith("ん")

            # 仮に記録する（科目は判定が出たら update_word_subject で入れる）。
            # しりとりは判定を待たずにここから続く。
            await self._react(message, "✅")
            self.store.record_word(reading, text, "", message.author.id)

            # 判定中の目印メッセージを出す。
            # 目印は判定結果と同じ形で、科目と意味だけ「判定中」。
            try:
                placeholder = await message.reply(
                    format_judging(text, next_kana, ended_with_n=ended_with_n,
                                   prev_kana=normalize_term(reading)[-2] if ended_with_n else ""),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                placeholder = None
        if placeholder is not None:
            await self._request_judgement(message, placeholder, text,
                                          reading, next_kana)

        # 初回回答のユーザーに文系／理系アンケートをDMで送る。
        # DMが送れたときだけ送信済みにする（送れなければ次回また試す）。
        # 実際の文理の記録はボタンの回答時に set_field で行う。
        if self.store.needs_survey(message.author.id):
            if await self._send_survey(message.author):
                self.store.data["users"].setdefault(
                    str(message.author.id), {})["surveyed"] = True
                self.store.save()


async def setup(bot: commands.Bot):
    await bot.add_cog(Shiritori(bot))
