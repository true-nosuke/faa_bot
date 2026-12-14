"""分野限定しりとり（文系は理系科目、理系は文系科目の用語だけを出す）。

仕様: ~/workspace/your_files/faa-shiritori/bunkei-rikei-shiritori-spec-v0.2.md
対象チャンネル: 1582034092491284511

- チャンネルのひらがな／カタカナの用語を回答として受け付け、Groq が
  漢字に直して科目を判定する。理科・社会にカタカナ用語としてある場合は
  その科目を優先する。判定に失敗したときは可能性のある科目を複数挙げる。
- んで終わる語は1つ前の文字から続ける。重複は日付を超えても不可。
  前の語の末尾と合わない・ひらがな／カタカナ以外はエラー。
- 通った回答に ✅、エラーに ❌ のリアクションを付ける。
- ターン制ではない。Botは気まぐれでたまに参加し、30分ほど止まったら
  用語を出して再開する。Botは連続では出さない。
- Botの出す用語はGroqではなく連携先Claudeがリレー経由で考える。
  10分返信がなければ出さない（Groqへのフォールバックなし）。
- 初回回答時にDMでボタン付きアンケート（文系／理系）を送る。
- 重複チェックはJSONに保存し、バックアップにも保存する。
- 毎日の好感度判定（21時・知人のMuse）はこのPRの対象外。
  daily_summary() がその日の送信記録を返すフックだけ用意する。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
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

# Botが気まぐれで参加する確率（ユーザーの回答1件あたり）。30分停止時の
# 再開出しとは別。連続では出さない。
BOT_JOIN_CHANCE = 0.2
IDLE_MINUTES = 30
IDLE_CHECK_SECONDS = 300

# Botの自発的な用語出しは連携先Claudeにリレーで依頼する（Groqは使わない）。
# 返信はJSONのみ。10分返信がなければ出さない。
BOT_TURN_KIND = "shiritori_bot_turn"
BOT_TURN_TIMEOUT_SECONDS = 600
BOT_TURN_POLL_SECONDS = 20
BOT_TURN_MAX_USED_TERMS = 200

# 科目と文理の対応。Groqの判定結果をこの表で文理に分ける。
SUBJECT_FIELD = {
    "数学": "理系", "理科": "理系", "物理": "理系", "化学": "理系",
    "生物": "理系", "地学": "理系", "算数": "理系",
    "国語": "文系", "社会": "文系", "地理": "文系", "歴史": "文系",
    "公民": "文系", "英語": "文系",
}

HIRAGANA_RE = re.compile(r"^[\u3040-\u309fー]+$")
KATAKANA_RE = re.compile(r"^[\u30a0-\u30ffー]+$")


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


def effective_last_kana(term: str) -> str:
    """しりとりのつなぎに使う末尾の文字。んで終わる語は1つ前の文字。"""
    t = normalize_term(term)
    if not t:
        return ""
    if t.endswith("ん") and len(t) >= 2:
        return t[-2]
    return t[-1]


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


def build_judge_prompt(term: str) -> str:
    """Groqへ送る漢字変換＋科目判定のプロンプト。短くし、JSONだけ返させる。"""
    return (
        "次のひらがな・カタカナの用語を漢字（英語の場合は元の表記）に直し、"
        "学校の科目を判定してください。\n"
        f"用語: {term}\n"
        "理科か社会にカタカナ用語としてある場合は、その科目を優先してください。\n"
        "科目は次の中から選んでください: 国語・社会・地理・歴史・公民・"
        "数学・理科・物理・化学・生物・地学・英語。\n"
        "判定が難しいときは subjects に可能性のある科目を複数入れてください。\n"
        '出力はJSONのみ: {"kanji": "漢字", "subject": "科目", "subjects": ["科目", ...]}'
    )


def parse_judge_response(text: str) -> dict:
    """Groq応答JSONを {kanji, subject, subjects} にする。不正なら空 dict。"""
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    kanji = str(data.get("kanji") or "").strip()
    subject = str(data.get("subject") or "").strip()
    subjects = [str(s).strip() for s in (data.get("subjects") or []) if str(s).strip()]
    if subject and subject not in subjects:
        subjects.insert(0, subject)
    return {"kanji": kanji, "subject": subject, "subjects": subjects}


def build_bot_turn_task_content(start_kana: str,
                                used_terms: list[str]) -> str:
    """連携先ClaudeへのBot用語の依頼文。返信はJSONのみと指定する。"""
    used = list(used_terms or [])[:BOT_TURN_MAX_USED_TERMS]
    lines = [
        "分野限定しりとりで、Botの番の用語を1つ考えてください。",
        f"「{start_kana}」から始まる学校の科目の用語を1つだけ挙げてください。",
        "科目は次の中から選んでください: 国語・社会・地理・歴史・公民・"
        "数学・理科・物理・化学・生物・地学・英語。",
        "理科か社会にカタカナ用語としてある場合は、その科目を優先してください。",
    ]
    if used:
        extra = ""
        if len(used_terms or []) > BOT_TURN_MAX_USED_TERMS:
            extra = f"（他 {len(used_terms) - BOT_TURN_MAX_USED_TERMS}件）"
        lines.append(f"次の用語はすでに出ているので使えません: {'、'.join(used)}{extra}")
    lines.append("返信はJSONのみで、余計な文は書かないでください。")
    lines.append('返信の形式: {"kana": "ひらがなの用語", "kanji": "漢字", "subject": "科目"}')
    lines.append("kana はひらがなだけで書いてください。")
    return "\n".join(lines)


def parse_bot_turn_reply(text: str) -> dict:
    """連携先Claudeの返信JSONを {kana, kanji, subject} にする。不正なら空 dict。"""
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


def validate_bot_term(term: dict, start_kana: str,
                      store: "ShiritoriStore") -> dict | None:
    """連携先Claudeの用語が使えるか確かめる。ダメなら None（黙って出さない）。

    条件: ひらがなだけ・指定の文字から始まる・重複していない。
    んで終わる語はそのままでよい（つなぎは1つ前の文字から続けるため）。
    """
    kana = (term or {}).get("kana") or ""
    if not is_kana_only(kana):
        return None
    if normalize_term(kana)[0] != start_kana:
        return None
    if store.is_duplicate(kana):
        return None
    return term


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


def format_unknown(term: str, kanji: str, subjects: list[str]) -> str:
    shown = kanji or term
    candidates = "／".join(subjects) if subjects else "不明"
    return (f"❓ 科目がはっきりしません\n"
            f"「{term} → {shown}」の可能性：{candidates}")


def format_duplicate(first_date: str, next_kana: str) -> str:
    return (f"⚠️ その用語はすでに出ています（{first_date}）\n"
            f"別の用語で頑張って！\n\n"
            f"# 次は「{next_kana}」から")


def format_mismatch(expected: str) -> str:
    return (f"❌ 前の語の末尾と合いません\n"
            f"前は「{expected}」からです")


def format_not_kana() -> str:
    return "❌ ひらがなかカタカナで送ってください"


def format_bot_term(kana: str, kanji: str, subject: str, next_kana: str,
                    *, idle: bool = False) -> str:
    """Botの用語。用語は知人Museが送るので、判定だけをユーザー回答と
    同じ文章で行う。見出しは付けない。"""
    return format_judged(kanji, subject, next_kana)


SURVEY_TEXT = ("こんにちは！\n"
               "あなたは文系・理系のどちらですか？\n"
               "(希望でも可)")


# ---------- 保存（JSON＋バックアップ） ----------

class ShiritoriStore:
    """重複チェック・進行状態・文理アンケート結果の保存。

    data の形:
    {"words": {正規化した用語: {"kanji", "subject", "date", "user_id"}},
     "last_term": str|None, "last_by_bot": bool, "last_activity": ISO時刻|None,
     "users": {user_id: {"field": "文系"|"理系"|None, "surveyed": bool}},
     "daily": {日付: {user_id: [{"term", "subject", "field"}]}}}
    daily は21時の好感度判定（知人のMuse）のための記録。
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
                "last_activity": None, "users": {}, "daily": {}}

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
                    *, by_bot: bool = False, now: datetime | None = None):
        now = now or datetime.now(JST)
        key = normalize_term(term)
        self.data["words"][key] = {
            "kanji": kanji, "subject": subject,
            "date": now.strftime("%m/%d"), "user_id": user_id,
        }
        self.data["last_term"] = term
        self.data["last_by_bot"] = by_bot
        self.data["last_activity"] = now.isoformat()
        if not by_bot:
            day = now.date().isoformat()
            daily = self.data["daily"].setdefault(day, {})
            daily.setdefault(str(user_id), []).append({
                "term": term, "subject": subject,
                "field": field_of(subject) or "",
            })
        self.save()

    def set_field(self, user_id: int, field: str):
        self.data["users"][str(user_id)] = {"field": field, "surveyed": True}
        self.save()

    def field_of_user(self, user_id: int) -> str | None:
        return (self.data["users"].get(str(user_id)) or {}).get("field")

    def needs_survey(self, user_id: int) -> bool:
        return not (self.data["users"].get(str(user_id)) or {}).get("surveyed", False)

    def daily_summary(self, day: str | None = None) -> dict:
        """21時の好感度判定（知人のMuse）へのフック。

        指定日の送信記録を {user_id: {"field", "subjects": [...]}} で返す。
        判定・反映は知人側で行う。ここでは集計だけする。
        """
        day = day or datetime.now(JST).date().isoformat()
        out = {}
        for user_id, entries in (self.data["daily"].get(day) or {}).items():
            out[user_id] = {
                "field": self.field_of_user(int(user_id)),
                "subjects": [e.get("subject", "") for e in entries],
                "terms": [e.get("term", "") for e in entries],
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

    def __init__(self, bot: commands.Bot, store: ShiritoriStore | None = None,
                 *, rng: random.Random | None = None):
        self.bot = bot
        config = getattr(bot, "config", {}) or {}
        self.api_key = config.get("GROQ_API") or config.get("GROQ_API_KEY") or ""
        self.model = config.get("GROQ_MODEL") or GROQ_MODEL
        self.base_url = (config.get("GROQ_BASE_URL") or GROQ_BASE_URL).rstrip("/")
        state_path = config.get("SHIRITORI_STATE_PATH") or STATE_FILE
        backup_path = config.get("SHIRITORI_BACKUP_PATH") or BACKUP_FILE
        self.store = store or ShiritoriStore(state_path, backup_path)
        self._rng = rng or random.Random()
        self._session: aiohttp.ClientSession | None = None
        self._bot_turn_pending = False
        self._bot_turn_task: asyncio.Task | None = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS))
        self._idle_loop.start()

    async def cog_unload(self):
        self._idle_loop.cancel()
        if self.session:
            await self.session.close()

    # ---------- Groq ----------

    async def _groq_json(self, prompt: str) -> dict:
        """Groqに短いJSON返答を求める。429は retry-after を待って再試行。"""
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
            return parse_judge_response(text)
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

    async def _request_bot_term(self, channel, start_kana: str, *, idle: bool):
        """Botの用語を連携先Claudeにリレーで依頼する。Groqでは考えない。

        考え中の目印メッセージを投稿し、それをアンカーにしてタスクを
        キューへ入れる。返信が10分以内に来なければ黙ってやめる
        （Groqへのフォールバックなし）。待ち受けは _watch_bot_turn が行う。
        """
        if self._bot_turn_pending:
            return
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return
        anchor_text = ("🤖 30分止まったので、ぼくが出します（考え中…）" if idle
                       else "🤔 ぼく、考えるね…")
        try:
            anchor = await channel.send(anchor_text)
        except discord.HTTPException:
            return
        used = list(self.store.data.get("words", {}).keys())
        content = build_bot_turn_task_content(start_kana, used)
        try:
            ok = await relay.enqueue_task(anchor, BOT_TURN_KIND, content,
                                          author="しりとり")
        except Exception:
            LOGGER.exception("しりとりのBot用語の依頼に失敗")
            ok = False
        if not ok:
            await self._delete_quietly(anchor)
            return
        self._bot_turn_pending = True
        self._bot_turn_task = asyncio.create_task(
            self._watch_bot_turn(channel, anchor, start_kana, idle=idle))

    async def _watch_bot_turn(self, channel, anchor, start_kana: str,
                              *, idle: bool):
        """連携先ClaudeのBot用語の返信を待つ（message_rank._watch_final と同じ形）。

        返信は /relay/reply でアンカーへの返信としてそのまま投稿される
        ため、内容を確かめてから生の返信と目印を消し、使える場合だけ
        整えたBotの用語を投稿する。無言・タイムアウト・不正な返信の
        ときは黙ってやめる（Groqでは考えない）。
        """
        relay = self._relay_cog()
        try:
            waited = 0
            silent = False
            while waited < BOT_TURN_TIMEOUT_SECONDS:
                await asyncio.sleep(BOT_TURN_POLL_SECONDS)
                waited += BOT_TURN_POLL_SECONDS
                item = await relay.queue.get(str(anchor.id)) if relay else None
                if item is not None and item.get("state") == "done" \
                        and not item.get("silent"):
                    raw = None
                    term = None
                    result_id = item.get("result_message_id")
                    if result_id:
                        try:
                            raw = await channel.fetch_message(int(result_id))
                            term = validate_bot_term(
                                parse_bot_turn_reply(raw.content),
                                start_kana, self.store)
                        except (ValueError, discord.HTTPException):
                            term = None
                    # 生の返信（JSON）はチャンネルに残さない
                    if raw is not None:
                        await self._delete_quietly(raw)
                    await self._delete_quietly(anchor)
                    if term is not None:
                        next_kana = effective_last_kana(term["kana"])
                        try:
                            sent = await channel.send(format_bot_term(
                                term["kana"], term["kanji"], term["subject"],
                                next_kana, idle=idle))
                            await self._react(sent, "✅")
                        except discord.HTTPException:
                            return
                        self.store.record_word(
                            term["kana"], term["kanji"], term["subject"],
                            self.bot.user.id if self.bot.user else 0,
                            by_bot=True)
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
            await self._request_bot_term(channel, start, idle=True)

    @_idle_loop.before_loop
    async def _before_idle_loop(self):
        await self.bot.wait_until_ready()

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
        if message.guild is None or message.author.bot:
            return
        if message.channel.id != CHANNEL_ID:
            return
        if message.content.startswith("!"):
            return  # Botコマンドはしりとりの回答ではない
        text = (message.content or "").strip()
        if not text:
            return

        # ひらがな／カタカナ以外はエラー
        if not is_kana_only(text):
            await self._react(message, "❌")
            await message.reply(format_not_kana(), mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
            return

        # 前の語の末尾と合わなければエラー
        expected = expected_start(self.store.data.get("last_term"))
        if expected is not None and normalize_term(text)[0] != expected:
            await self._react(message, "❌")
            await message.reply(format_mismatch(expected), mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
            return

        # 重複はエラー
        if self.store.is_duplicate(text):
            await self._react(message, "❌")
            await message.reply(
                format_duplicate(self.store.first_date(text),
                                 expected_start(self.store.data.get("last_term")) or ""),
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none())
            return

        # Groqで漢字変換＋科目判定
        judged = await self._groq_json(build_judge_prompt(text))
        kanji = judged.get("kanji") or text
        subject = judged.get("subject") or ""
        subjects = judged.get("subjects") or []
        next_kana = effective_last_kana(text)
        ended_with_n = normalize_term(text).endswith("ん")

        await self._react(message, "✅")
        if not subject:
            # 判定失敗：可能性のある科目を複数挙げる
            await message.reply(format_unknown(text, kanji, subjects),
                                mention_author=False,
                                allowed_mentions=discord.AllowedMentions.none())
        else:
            await message.reply(
                format_judged(kanji, subject, next_kana,
                              ended_with_n=ended_with_n,
                              prev_kana=normalize_term(text)[-2] if ended_with_n else ""),
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none())
        self.store.record_word(text, kanji, subject, message.author.id)

        # 初回回答のユーザーに文系／理系アンケートをDMで送る。
        # DMが送れたときだけ送信済みにする（送れなければ次回また試す）。
        # 実際の文理の記録はボタンの回答時に set_field で行う。
        if self.store.needs_survey(message.author.id):
            if await self._send_survey(message.author):
                self.store.data["users"].setdefault(
                    str(message.author.id), {})["surveyed"] = True
                self.store.save()

        # Botは気まぐれでたまに参加する（連続では出さない）。
        # 用語は連携先Claudeにリレーで依頼する（Groqでは考えない）。
        if (not self.store.data.get("last_by_bot")
                and self._rng.random() < BOT_JOIN_CHANCE):
            await self._request_bot_term(message.channel, next_kana, idle=False)


async def setup(bot: commands.Bot):
    await bot.add_cog(Shiritori(bot))
