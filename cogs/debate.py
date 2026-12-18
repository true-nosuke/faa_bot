"""英語限定ディベートバトル。

仕様: ~/workspace/your_files/faa-debate/english-debate-battle-spec-v0.9.md
対象チャンネル: 既定 1582992330380541983（.env の DEBATE_CHANNEL_ID で上書き可）

- テーマについて英語で自由に発言する。立場は決めない。
- 1セクションは 5〜8回（ランダム）の有効回答。回数は最初から表記しない。
- 有効回答には ✅ を付け、返信で「✅セクションX」と
  「-# 採点はセクション終了後送られます」を送る。残り2回・1回の
  ときだけ残り回数を括弧で付ける。
- リプライ・ハイフンを含むものは数えないだけ（❌なし）。
  日本語が多いもの・添付だけ・空メッセージには ❌ を付ける。
- 有効回答が届いたらすぐ採点タスクを連携先Claudeにリレーで送る
  （kind: debate_score）。タスクにはテーマ・対象メッセージ1件・
  直前の発言（最大3件）・その人のそのセクションでのこれまでの
  発言（最大3件）・採点ポイント一覧を入れる。
- 採点結果は20秒ごとに確認し、10分以内に返ってこなければ
  Groq が代わりに採点する。
- セクションが終わったらすぐ「# セクションX終了　採点中」を投稿する。
  セクション終了から採点投稿までの間は回答を受け付けない
  （届いたものには ❌ を付ける）。
- セクション終了時、ためた採点を一気に投稿し、delta をそのまま
  好感度に加算する（上限・下限なし）。投稿から3秒後に次の
  セクションを開始する。全セクション終了後は全員分の合計好感度
  増減を投稿して対戦終了。キューに次の対戦があれば自動で開始する。
- `/debate say` で Bot 自身に回答させることもできる（開始者か管理者だけ）。
  Bot の回答もユーザーと同じように受け付けて採点するが、好感度は変えない。
- 対戦中は知人Museへの Bot 回答の依頼（kind: debate_bot_answer）を
  常に1件だけ待機させる。ユーザーが知人Museに「回答して」と言った
  ときだけ返信が来て、Bot の投稿として出し直して採点する。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

LOGGER = logging.getLogger(__name__)
JST = ZoneInfo("Asia/Tokyo")

GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
REQUEST_TIMEOUT_SECONDS = 30
JUDGE_MAX_RETRIES = 3

STATE_FILE = Path(__file__).parent.parent / "debate_state.json"
BACKUP_FILE = Path(__file__).parent.parent / "debate_state_backup.json"

SCORE_KIND = "debate_score"
SCORE_POLL_SECONDS = 20
SCORE_TIMEOUT_SECONDS = 600
SECTION_WAIT_BUFFER_SECONDS = 60
NEXT_SECTION_DELAY_SECONDS = 3
DEFAULT_DEBATE_CHANNEL_ID = 1582992330380541983
BOT_ANSWER_KIND = "debate_bot_answer"
BOT_ANSWER_POLL_SECONDS = 20
BOT_ANSWER_ANCHOR_TEXT = "💬 Botの回答待ち（知人Muse用）"

SECTION_MIN_COUNT = 5
SECTION_MAX_COUNT = 8
JAPANESE_RATIO_THRESHOLD = 0.3
CONTEXT_MESSAGES = 3
OWN_MESSAGES = 3
MAX_MESSAGE_CHARS = 2000
GROQ_SCORE_CONCURRENCY = 2

MAX_SECTIONS = 10
MAX_THEME_CHARS = 200

TOPICS = [
    "Should school uniforms be abolished?",
    "Should smartphones be banned in schools?",
    "Is AI good for education?",
    "Should homework be abolished?",
    "Is social media harmful to teenagers?",
    "Should the voting age be lowered to 16?",
    "Is remote learning better than classroom learning?",
    "Should zoos be banned?",
]

# 採点ポイント一覧（仕様 v0.7。名前と点数の対応）。
SCORING_POINT_NAMES = [
    "文法・スペルが正しい",
    "具体例や根拠がある",
    "論理が一貫している",
    "新しい視点・独創性がある",
    "他の人の発言を踏まえて反論・発展させている",
    "立場が明確である",
    "立場と主張の内容が一致している",
    "会話の流れに沿っている",
    "前の発言の質問・指摘に的確に答えている",
    "自分の前の発言と内容が一貫している",
    "議論を深める新しい論点を出している",
    "相手の主張の弱点を的確に突いている",
    "議論を促す質問を投げかけている",
    "文法・スペルミスが多い",
    "テーマと関係がない",
    "論理が飛躍している・矛盾している",
    "内容が薄い・主張がない",
    "日本語が混ざっている",
    "同じ内容の繰り返し",
    "立場が不明・曖昧である",
    "立場が途中で変わっている・矛盾している",
    "会話の流れを無視している",
    "自分の前の発言と内容が矛盾している",
    "感情的・攻撃的な表現がある",
    "一言だけ・短すぎて内容がない",
]

STANCE_VALUES = ("pro", "con", "neutral", "unknown")
STANCE_EMOJI = {"pro": "🔵", "con": "🔴", "neutral": "🟢", "unknown": "❓"}
STANCE_LABEL = {"pro": "賛成", "con": "反対", "neutral": "中立", "unknown": "不明"}

JAPANESE_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")
HYPHENS = ("-", "－")


def japanese_ratio(text: str) -> float:
    """日本語文字（ひらがな・カタカナ・漢字）の割合を返す。空なら 0.0。"""
    t = (text or "").strip()
    if not t:
        return 0.0
    return len(JAPANESE_RE.findall(t)) / len(t)


def validate_answer(text: str, *, is_reply: bool) -> str | None:
    """有効回答なら None、無効なら理由を返す。

    理由は "reply"（リプライ）・"hyphen"（ハイフン含み）・
    "japanese"（日本語が多い）・"empty"（空・添付だけ）のどれか。
    """
    if is_reply:
        return "reply"
    t = (text or "").strip()
    if any(c in t for c in HYPHENS):
        return "hyphen"
    if not t:
        return "empty"
    if japanese_ratio(t) >= JAPANESE_RATIO_THRESHOLD:
        return "japanese"
    return None


def reaction_for(reason: str | None) -> str | None:
    """無効理由に対するリアクション。リプライとハイフンは付けない。"""
    if reason in ("japanese", "empty"):
        return "❌"
    return None


def random_section_count(rng: random.Random | None = None) -> int:
    """1セクションの有効回答回数を 5〜8 でランダムに決める。"""
    return (rng or random).randint(SECTION_MIN_COUNT, SECTION_MAX_COUNT)


def format_accept_reply(section_no: int, remaining: int) -> str:
    """有効回答への返信。残り回数は残り2回・1回のときだけ表示する。"""
    line = f"✅セクション{section_no}"
    if remaining in (1, 2):
        line += f" （残り{remaining}回）"
    return line + "\n-# 採点はセクション終了後送られます"


def format_section_end_notice(section_no: int) -> str:
    """セクション終了直後に出す採点中のお知らせ。"""
    return f"# セクション{section_no}終了　採点中"


def build_score_task_content(theme: str, content: str, author_name: str,
                             prev_messages: list[tuple[str, str]],
                             own_messages: list[str]) -> str:
    """連携先Claudeへ送る採点タスクの本文（最小限の形）。"""
    lines = [f"【ディベート採点】テーマ：{theme}",
             f"対象メッセージ（{author_name}）：",
             content]
    if prev_messages:
        lines.append("直前の発言：")
        lines += [f"- {name}: {c}" for name, c in prev_messages]
    if own_messages:
        lines.append("この人のこれまでの発言：")
        lines += [f"- {c}" for c in own_messages]
    lines.append("採点ポイント：")
    lines += [f"- {name}" for name in SCORING_POINT_NAMES]
    return "\n".join(lines)


def build_bot_answer_task_content(theme: str) -> str:
    """知人MuseへBotの回答を頼むタスク文面。

    ユーザーが知人Museに「回答して」と言ったときだけ返信が来る。
    """
    return (
        "ディベートのテーマについて、Botの代わりに英語で意見を1つ言ってください。\n"
        f"テーマ：{theme}\n\n"
        "ユーザーがあなたに「回答して」と言ったときだけ、このタスクに返信してください。\n"
        "言われていないときは返信しないでください。\n"
        "返信は英語の意見文だけにしてください（説明や日本語は入れないでください）。\n"
        "返信は Bot の投稿としてチャンネルに出され、ユーザーと同じように採点されます。\n"
    )


def build_score_prompt(theme: str, content: str, author_name: str,
                       prev_messages: list[tuple[str, str]],
                       own_messages: list[str]) -> str:
    """Groqフォールバック用の採点プロンプト（JSONのみで返す）。"""
    body = build_score_task_content(theme, content, author_name,
                                    prev_messages, own_messages)
    return (body + "\n上の発言を採点し、JSONのみで返してください。"
            "返答の形：{\"stance\": \"pro\"/\"con\"/\"neutral\"/\"unknown\", "
            "\"delta\": 合計, "
            "\"applied\": [{\"name\": \"ポイント名\", \"points\": 点数}, ...], "
            "\"comment\": \"日本語で一言\", "
            "\"correction\": \"添削案（間違いがなければ空文字）。"
            "間違っている部分は ~~...~~ の打ち消し線で示し、そのあとに正しい形を書く\"}。"
            "各ポイントの点数は、どれくらい当てはまるかで幅を持って決める。"
            "delta は付けたポイントの合計。")


def _normalize_applied(applied) -> list[dict]:
    """applied を [{"name", "points"}] の一覧に正規化する。

    要素は {"name": ..., "points": int} か、名前だけの文字列を受け付ける。
    文字列の場合と points が整数でない場合は points を None にする。
    """
    if not isinstance(applied, list):
        return []
    normalized = []
    for item in applied:
        if isinstance(item, dict):
            name = item.get("name")
            points = item.get("points")
            if not isinstance(name, str):
                continue
            if isinstance(points, bool) or not isinstance(points, int):
                points = None
            normalized.append({"name": name, "points": points})
        elif isinstance(item, str):
            normalized.append({"name": item, "points": None})
    return normalized


def parse_score_reply(data) -> dict | None:
    """採点結果（JSON文字列か dict）を正規化する。不正なら None。

    返す形：{"stance", "delta", "applied", "comment", "correction"}。
    applied は [{"name", "points"}] の一覧。stance が不正なら "unknown"、
    comment・correction が文字列でなければ "" にする。
    delta が整数でなければ不正。
    """
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    delta = data.get("delta")
    if isinstance(delta, bool) or not isinstance(delta, int):
        return None
    stance = data.get("stance")
    if stance not in STANCE_VALUES:
        stance = "unknown"
    applied = _normalize_applied(data.get("applied"))
    comment = data.get("comment")
    if not isinstance(comment, str):
        comment = ""
    correction = data.get("correction")
    if not isinstance(correction, str):
        correction = ""
    return {"stance": stance, "delta": delta,
            "applied": applied, "comment": comment.strip(),
            "correction": correction.strip()}


def format_score_entry(entry: dict) -> str:
    """セクション終了時の採点結果（1発言分）。

    形：
    **🔵 <@id> : 賛成**
    文法・スペルが正しい+1
    具体例や根拠がある+1

    添削:
    「~~I is~~ I am a student.」

    一言: コメント
    ## 採点結果: +3好感度
    """
    score = entry.get("score") or {}
    stance = score.get("stance", "unknown")
    emoji = STANCE_EMOJI.get(stance, "❓")
    label = STANCE_LABEL.get(stance, "不明")
    delta = score.get("delta", 0)
    applied = score.get("applied") or []
    lines = [f"**{emoji} <@{entry['user_id']}> : {label}**"]
    if applied:
        for item in applied:
            if isinstance(item, dict):
                name = item.get("name", "")
                points = item.get("points")
            else:
                name, points = str(item), None
            if points is None:
                lines.append(str(name))
            else:
                lines.append(f"{name}{points:+d}")
    else:
        lines.append("採点なし")
    lines.append("")
    lines.append("添削:")
    correction = score.get("correction") or ""
    lines.append(f"「{correction or entry.get('content', '') or '（本文なし）'}」")
    comment = score.get("comment") or ""
    if comment:
        lines.append("")
        lines.append(f"一言: {comment}")
    lines.append(f"## 採点結果: {delta:+d}好感度")
    return "\n".join(lines)


def split_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """行単位で limit 文字以下の塊に分ける。"""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        piece = line if not current else current + "\n" + line
        if len(piece) > limit and current:
            chunks.append(current)
            current = line
        else:
            current = piece
    if current:
        chunks.append(current)
    return chunks or [text]


def format_section_scores(theme: str, section_no: int,
                          entries: list[dict]) -> list[str]:
    """セクション終了時の採点結果（1発言ごとに1メッセージ）。

    先頭は見出しで、続く各要素が1発言分の採点結果。1発言分の行が
    2000文字を超える場合だけ、その行を分割する。
    """
    header = f"## セクション{section_no}の採点（テーマ：{theme}）"
    messages = [header]
    for entry in entries:
        messages.extend(split_message(format_score_entry(entry)))
    return messages


def format_totals(totals: dict) -> str:
    """全セクション終了時の全員分の合計好感度増減（多い順）。"""
    items = sorted(((int(uid), int(delta)) for uid, delta in totals.items()),
                   key=lambda item: (-item[1], item[0]))
    if not items:
        return "🏁 ディベート終了！合計好感度増減はありませんでした。"
    lines = ["🏁 ディベート終了！合計好感度増減"]
    lines += [f"<@{uid}> {delta:+d}" for uid, delta in items]
    return "\n".join(lines)


class DebateStore:
    """対戦・キュー状態の保存。

    data の形:
    {"battle": None | {"theme", "sections_total", "section_no",
                       "section_target", "section_count",
                       "channel_id", "started_by", "run_id",
                       "awaiting_scores": bool,
                       "entries": [{"message_id", "user_id", "content",
                                    "score": None|{...}}],
                       "totals": {user_id: delta}},
     "queue": [{"theme", "sections", "started_by"}]}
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
        return {"battle": None, "queue": []}

    def save(self):
        """本体JSONに保存し、同じ内容をバックアップにも保存する。"""
        text = json.dumps(self.data, ensure_ascii=False)
        for path in (self.path, self.backup_path):
            try:
                tmp = path.with_suffix(".tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                LOGGER.warning("ディベートの保存に失敗しました: %s", path)

    def current(self) -> dict | None:
        return self.data.get("battle")

    def start_battle(self, theme: str, sections: int, channel_id: int,
                     started_by: int, *, target: int | None = None,
                     rng: random.Random | None = None) -> dict:
        battle = {
            "theme": theme, "sections_total": sections, "section_no": 1,
            "section_target": target or random_section_count(rng),
            "section_count": 0, "channel_id": channel_id,
            "started_by": started_by, "run_id": uuid.uuid4().hex,
            "awaiting_scores": False, "entries": [], "totals": {},
        }
        self.data["battle"] = battle
        self.save()
        return battle

    def queue_battle(self, theme: str, sections: int, started_by: int):
        self.data.setdefault("queue", []).append(
            {"theme": theme, "sections": sections, "started_by": started_by})
        self.save()

    def pop_queue(self) -> dict | None:
        queue = self.data.setdefault("queue", [])
        if not queue:
            return None
        item = queue.pop(0)
        self.save()
        return item

    def record_answer(self, message_id: int, user_id: int,
                      content: str) -> tuple[int, int]:
        """有効回答を記録する。（現在の回数、目標回数）を返す。

        回数が目標に達したら、採点待ち（awaiting_scores）にする。
        """
        battle = self.data.get("battle")
        if battle is None:
            return (0, 0)
        battle["entries"].append({"message_id": message_id, "user_id": user_id,
                                  "content": content, "score": None})
        battle["section_count"] += 1
        if battle["section_count"] >= battle["section_target"]:
            battle["awaiting_scores"] = True
        self.save()
        return (battle["section_count"], battle["section_target"])

    def set_score(self, message_id: int, score: dict) -> bool:
        """採点結果を発言に付ける。付けられたら True。"""
        battle = self.data.get("battle")
        if battle is None:
            return False
        for entry in battle["entries"]:
            if entry.get("message_id") == message_id:
                entry["score"] = score
                self.save()
                return True
        return False

    def all_scored(self) -> bool:
        battle = self.data.get("battle")
        if battle is None:
            return True
        return all(e.get("score") is not None for e in battle["entries"])

    def add_total(self, user_id: int, delta: int):
        battle = self.data.get("battle")
        if battle is None:
            return
        totals = battle.setdefault("totals", {})
        totals[str(user_id)] = totals.get(str(user_id), 0) + delta
        self.save()

    def next_section(self, *, target: int | None = None,
                     rng: random.Random | None = None):
        battle = self.data.get("battle")
        if battle is None:
            return
        battle["section_no"] += 1
        battle["section_target"] = target or random_section_count(rng)
        battle["section_count"] = 0
        battle["awaiting_scores"] = False
        battle["entries"] = []
        self.save()

    def end_battle(self):
        self.data["battle"] = None
        self.save()


class Debate(commands.Cog):
    """英語限定ディベートバトル。"""

    debate = app_commands.Group(name="debate", description="英語限定ディベートバトル",
                                guild_only=True)

    def __init__(self, bot: commands.Bot, store: DebateStore | None = None,
                 rng: random.Random | None = None):
        self.bot = bot
        config = getattr(bot, "config", {}) or {}
        try:
            self.channel_id = int(config.get("DEBATE_CHANNEL_ID")
                                  or DEFAULT_DEBATE_CHANNEL_ID)
        except (TypeError, ValueError):
            self.channel_id = DEFAULT_DEBATE_CHANNEL_ID
        self.api_key = config.get("GROQ_API") or config.get("GROQ_API_KEY") or ""
        self.model = config.get("GROQ_MODEL") or GROQ_MODEL
        self.base_url = (config.get("GROQ_BASE_URL") or GROQ_BASE_URL).rstrip("/")
        state_path = config.get("DEBATE_STATE_PATH") or STATE_FILE
        backup_path = config.get("DEBATE_BACKUP_PATH") or BACKUP_FILE
        self.store = store or DebateStore(state_path, backup_path)
        self._rng = rng or random.Random()
        self._session: aiohttp.ClientSession | None = None
        self._answer_lock = asyncio.Lock()
        self._bot_answer_ids: set[int] = set()
        self._bot_answer_pending = False
        self._bot_answer_task: asyncio.Task | None = None
        self._score_tasks: list[asyncio.Task] = []
        self._section_task: asyncio.Task | None = None

    async def cog_load(self):
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS))

    async def cog_unload(self):
        if self._section_task is not None:
            self._section_task.cancel()
        if self._session:
            await self._session.close()

    # ---------- 共通 ----------

    def _relay_cog(self):
        try:
            return self.bot.get_cog("RelayBridge")
        except Exception:
            return None

    def _affinity_cog(self):
        try:
            return self.bot.get_cog("Affinity")
        except Exception:
            return None

    async def _react(self, message: discord.Message, emoji: str):
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException:
            pass

    async def _delete_quietly(self, message):
        try:
            await message.delete()
        except Exception:
            pass

    def _display_name(self, guild, user_id: int) -> str:
        member = guild.get_member(user_id) if guild is not None else None
        if member is not None:
            return member.display_name
        return str(user_id)

    def _battle_channel(self):
        if not self.channel_id:
            return None
        return self.bot.get_channel(self.channel_id)

    # ---------- Groq ----------

    async def _groq_json(self, prompt: str, parser=parse_score_reply) -> dict:
        """Groqに短いJSON返答を求める。429は retry-after を待って再試行。"""
        if not self.api_key:
            return {}
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.3,
            "max_completion_tokens": 500,
        }
        if self.model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        last_error: Exception | None = None
        for attempt in range(JUDGE_MAX_RETRIES + 1):
            try:
                async with self._session.post(
                        f"{self.base_url}/chat/completions",
                        json=payload, headers=headers) as resp:
                    if resp.status == 429:
                        try:
                            wait = float(resp.headers.get("retry-after", "10"))
                        except ValueError:
                            wait = 10.0
                        last_error = RuntimeError("Groq HTTP 429")
                        LOGGER.info("ディベート Groq 429: %.0f秒待って再試行 (%d/%d)",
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
            parsed = parser(text)
            return parsed or {}
        LOGGER.warning("ディベートのGroq採点に失敗しました: %s", last_error)
        return {}

    # ---------- 採点の依頼と待ち受け ----------

    def _score_context(self, entry: dict) -> tuple[list[tuple[str, str]], list[str]]:
        """採点タスクに入れる文脈。直前の発言（最大3件）と、その人の
        そのセクションでのこれまでの発言（最大3件）を返す。"""
        battle = self.store.current()
        entries = (battle or {}).get("entries", [])
        before = [e for e in entries if e.get("message_id") != entry["message_id"]]
        guild = None
        channel = self._battle_channel()
        if channel is not None:
            guild = getattr(channel, "guild", None)
        prev = [(self._display_name(guild, e["user_id"]), e["content"])
                for e in before[-CONTEXT_MESSAGES:]]
        own = [e["content"] for e in before
               if e["user_id"] == entry["user_id"]][-OWN_MESSAGES:]
        return prev, own

    async def _request_score(self, channel, anchor: discord.Message,
                             entry: dict):
        """有効回答の採点を連携先Claudeにリレーで依頼する。

        リレー無効・依頼失敗のときは、Groqで採点する。
        待ち受けは _watch_score が行う。
        """
        battle = self.store.current()
        if battle is None:
            return
        prev, own = self._score_context(entry)
        author_name = self._display_name(
            getattr(channel, "guild", None), entry["user_id"])
        content = build_score_task_content(
            battle["theme"], entry["content"], author_name, prev, own)
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            task = asyncio.create_task(
                self._groq_score_and_store(battle["theme"], entry, prev, own))
            self._score_tasks.append(task)
            return
        try:
            ok = await relay.enqueue_task(anchor, SCORE_KIND, content,
                                          author="ディベート")
        except Exception:
            LOGGER.exception("ディベートの採点の依頼に失敗")
            ok = False
        if not ok:
            task = asyncio.create_task(
                self._groq_score_and_store(battle["theme"], entry, prev, own))
            self._score_tasks.append(task)
            return
        task = asyncio.create_task(self._watch_score(channel, anchor, entry))
        self._score_tasks.append(task)

    async def _groq_score_and_store(self, theme: str, entry: dict,
                                    prev: list[tuple[str, str]],
                                    own: list[str]):
        """Groqで採点し、結果を発言に付ける。"""
        guild = None
        channel = self._battle_channel()
        if channel is not None:
            guild = getattr(channel, "guild", None)
        author_name = self._display_name(guild, entry["user_id"])
        prompt = build_score_prompt(theme, entry["content"], author_name,
                                    prev, own)
        try:
            scored = await self._groq_json(prompt)
        except Exception:
            LOGGER.exception("ディベートのGroq採点に失敗")
            scored = {}
        if scored:
            self.store.set_score(entry["message_id"], scored)

    async def _watch_score(self, channel, anchor: discord.Message,
                           entry: dict):
        """連携先Claudeの採点結果を待つ。

        結果は /relay/result で項目に保存された result を直接読む
        （チャンネルに投稿されない）。result が無く result_message_id が
        ある場合は、従来通り投稿を読み取って削除する（移行期互換）。
        10分以内に返ってこない・無言・不正な返信のときは、Groqが
        代わりに採点する。
        """
        relay = self._relay_cog()
        if relay is None:
            return
        theme = (self.store.current() or {}).get("theme", "")
        prev, own = self._score_context(entry)
        try:
            waited = 0
            while waited < SCORE_TIMEOUT_SECONDS:
                await asyncio.sleep(SCORE_POLL_SECONDS)
                waited += SCORE_POLL_SECONDS
                item = await relay.queue.get(str(anchor.id)) if relay else None
                if item is None:
                    continue
                if item.get("silent"):
                    break  # 無言＝採点なし。Groqへ回す
                if item.get("state") != "done":
                    continue
                result = item.get("result")
                if result is not None:
                    scored = parse_score_reply(result)
                else:
                    result_id = item.get("result_message_id")
                    if not result_id:
                        break
                    try:
                        raw = await channel.fetch_message(int(result_id))
                    except (ValueError, discord.HTTPException):
                        break
                    scored = parse_score_reply(raw.content)
                    try:
                        await raw.delete()
                    except discord.HTTPException:
                        pass
                if scored:
                    self.store.set_score(entry["message_id"], scored)
                    return
                break  # 不正な返信はGroqへ回す
            await self._groq_score_and_store(theme, entry, prev, own)
        except Exception:
            LOGGER.exception("ディベートの採点の待ち受けに失敗")

    # ---------- セクションの終了 ----------

    async def _wait_and_post_section(self, channel, run_id: str):
        """全発言の採点が揃うのを待って、セクション結果を投稿する。

        採点が揃わないものは、待ち時間の上限を過ぎたらGroqで採点する。
        """
        deadline = time.monotonic() + SCORE_TIMEOUT_SECONDS + SECTION_WAIT_BUFFER_SECONDS
        try:
            # セクションが終わったら、採点結果を待たずにすぐ知らせる。
            battle = self.store.current()
            if battle is None or battle.get("run_id") != run_id:
                return
            if not battle.get("awaiting_scores"):
                return
            try:
                await channel.send(
                    format_section_end_notice(battle["section_no"]))
            except discord.HTTPException:
                LOGGER.exception("ディベートのセクション終了通知の投稿に失敗")
            while time.monotonic() < deadline:
                battle = self.store.current()
                if battle is None or battle.get("run_id") != run_id:
                    return
                if not battle.get("awaiting_scores"):
                    return
                if self.store.all_scored():
                    break
                await asyncio.sleep(5)
            battle = self.store.current()
            if battle is None or battle.get("run_id") != run_id:
                return
            if not battle.get("awaiting_scores"):
                return
            # まだ採点がない発言はGroqで採点する（並行は2まで）。
            missing = [e for e in battle["entries"] if e.get("score") is None]
            if missing:
                semaphore = asyncio.Semaphore(GROQ_SCORE_CONCURRENCY)
                theme = battle["theme"]

                async def _score_one(entry: dict):
                    async with semaphore:
                        prev, own = self._score_context(entry)
                        await self._groq_score_and_store(theme, entry, prev, own)

                await asyncio.gather(*(_score_one(e) for e in missing))
            await self._post_section_results(channel, run_id)
        finally:
            if self._section_task is asyncio.current_task():
                self._section_task = None

    async def _post_section_results(self, channel, run_id: str):
        """ためた採点を一気に投稿し、好感度を加算する。

        投稿から3秒後に次のセクションを開始する。全セクション終了後は
        全員分の合計好感度増減を投稿して対戦終了。キューに次の対戦が
        あれば自動で開始する。
        """
        battle = self.store.current()
        if battle is None or battle.get("run_id") != run_id:
            return
        if not battle.get("awaiting_scores"):
            return
        entries = list(battle["entries"])
        theme = battle["theme"]
        section_no = battle["section_no"]
        sections_total = battle["sections_total"]
        battle["awaiting_scores"] = False
        self.store.save()
        # 採点結果を投稿する（1発言ごとに1メッセージ）。
        for chunk in format_section_scores(theme, section_no, entries):
            try:
                await channel.send(chunk)
            except discord.HTTPException:
                LOGGER.exception("ディベートの採点結果の投稿に失敗")
                return
        # 好感度を加算する（delta そのまま・上限なし）。
        # Botの回答は採点結果だけ出し、好感度は変えない。
        affinity = self._affinity_cog()
        now = datetime.now(JST)
        bot_id = getattr(getattr(self.bot, "user", None), "id", None)
        for entry in entries:
            score = entry.get("score") or {}
            delta = score.get("delta", 0)
            if not delta or affinity is None:
                continue
            if bot_id is not None and entry.get("user_id") == bot_id:
                continue
            try:
                affinity.adjust_by_debate(entry["user_id"], delta,
                                          "ディベートの採点", now)
            except Exception:
                LOGGER.exception("ディベートの好感度加算に失敗")
            self.store.add_total(entry["user_id"], delta)
        await asyncio.sleep(NEXT_SECTION_DELAY_SECONDS)
        battle = self.store.current()
        if battle is None or battle.get("run_id") != run_id:
            return
        if section_no < sections_total:
            self.store.next_section(rng=self._rng)
            try:
                await channel.send(
                    f"▶ セクション{battle['section_no']}開始（テーマ：{theme}）")
            except discord.HTTPException:
                pass
            return
        # 全セクション終了。合計を投稿して対戦終了。
        try:
            await channel.send(format_totals(battle.get("totals", {})))
        except discord.HTTPException:
            pass
        self.store.end_battle()
        queued = self.store.pop_queue()
        if queued is not None:
            await self._start_battle(channel, queued["theme"],
                                     queued["sections"], queued["started_by"])

    # ---------- 対戦の開始 ----------

    async def _start_battle(self, channel, theme: str, sections: int,
                            started_by: int):
        battle = self.store.start_battle(theme, sections, channel.id,
                                         started_by, rng=self._rng)
        try:
            await channel.send(
                f"🎤 ディベート開始！テーマ：{theme}\n"
                "英語で自由に発言してください（日本語が多い発言は無効です）。\n"
                f"セクションは全{battle['sections_total']}回、"
                "1セクション5〜8回の有効回答です。"
                "採点はセクション終了後にまとめて送ります。")
        except discord.HTTPException:
            LOGGER.exception("ディベートの開始メッセージの投稿に失敗")
        await self._request_bot_answer(channel)

    # ---------- Botの回答（連携先Claude） ----------

    async def _request_bot_answer(self, channel):
        """知人MuseへBotの回答を頼むタスクをキューへ入れる。

        対戦中は常に1件だけ待機させる。ユーザーが知人Museに
        「回答して」と言ったときだけ返信が来る。返信が来たら
        リプライを消して通常投稿として出し直し、Botの回答として
        受け付けて採点する（しりとりのBot用語と同じ形）。
        """
        if self._bot_answer_pending:
            return
        battle = self.store.current()
        if battle is None:
            return
        relay = self._relay_cog()
        if relay is None or not relay.enabled:
            return
        try:
            anchor = await channel.send(BOT_ANSWER_ANCHOR_TEXT)
        except discord.HTTPException:
            return
        content = build_bot_answer_task_content(battle["theme"])
        try:
            ok = await relay.enqueue_task(anchor, BOT_ANSWER_KIND, content,
                                          author="ディベート")
        except Exception:
            LOGGER.exception("ディベートのBot回答の依頼に失敗")
            ok = False
        if not ok:
            await self._delete_quietly(anchor)
            return
        self._bot_answer_pending = True
        self._bot_answer_task = asyncio.create_task(
            self._watch_bot_answer(channel, anchor, battle["run_id"]))

    async def _watch_bot_answer(self, channel, anchor, run_id: str):
        """知人MuseのBot回答の返信を待つ。

        返信は /relay/reply でアンカーへの返信として投稿される。
        リプライ形式の投稿は回答として数えられないため、消して
        通常投稿として出し直し、Botの回答として受け付けて採点する。
        タスクが消費されたら、対戦中なら次の依頼を出す。
        対戦終了・次の対戦のときは、遅れてきた返信を止め、目印を消す。
        """
        relay = self._relay_cog()
        try:
            while True:
                await asyncio.sleep(BOT_ANSWER_POLL_SECONDS)
                battle = self.store.current()
                if battle is None or battle.get("run_id") != run_id:
                    if relay is not None:
                        try:
                            await relay.mark_fallback_done(anchor.id)
                        except Exception:
                            pass
                    await self._delete_quietly(anchor)
                    self._bot_answer_pending = False
                    if battle is not None:
                        await self._request_bot_answer(channel)
                    return
                item = await relay.queue.get(str(anchor.id)) if relay else None
                if item is None:
                    continue
                if item.get("silent"):
                    # 無言＝今回は出さない。目印を消して次の依頼を出す。
                    await self._delete_quietly(anchor)
                    self._bot_answer_pending = False
                    if self.store.current() is not None:
                        await self._request_bot_answer(channel)
                    return
                if item.get("state") != "done":
                    continue
                result_id = item.get("result_message_id")
                raw = None
                if result_id:
                    try:
                        raw = await channel.fetch_message(int(result_id))
                    except (ValueError, discord.HTTPException):
                        raw = None
                if raw is None:
                    await self._delete_quietly(anchor)
                    self._bot_answer_pending = False
                    if self.store.current() is not None:
                        await self._request_bot_answer(channel)
                    return
                raw_text = (raw.content or "").strip()
                await self._delete_quietly(raw)
                await self._delete_quietly(anchor)
                self._bot_answer_pending = False
                if not raw_text:
                    if self.store.current() is not None:
                        await self._request_bot_answer(channel)
                    return
                if self.store.current() is None:
                    return
                try:
                    sent = await channel.send(raw_text)
                except discord.HTTPException:
                    return
                self._bot_answer_ids.add(sent.id)
                await self._handle_message(sent)
                if self.store.current() is not None:
                    await self._request_bot_answer(channel)
                return
        except Exception:
            LOGGER.exception("ディベートのBot回答の待ち受けに失敗")
            await self._delete_quietly(anchor)
            self._bot_answer_pending = False

    # ---------- 発言の受付 ----------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None:
            return
        if not self.channel_id or message.channel.id != self.channel_id:
            return
        await self._handle_message(message)

    async def _handle_message(self, message: discord.Message):
        # Botの投稿は、/debate say か知人Museの Bot 回答で
        # 回答させたものだけ対象にする。
        # （セクション結果などのBot投稿に ❌ が付くのを防ぐ）
        if message.author.bot:
            if message.id not in self._bot_answer_ids:
                return
            self._bot_answer_ids.discard(message.id)
        battle = self.store.current()
        if battle is None:
            return
        # セクション終了から採点投稿までの間は回答を受け付けない。
        if battle.get("awaiting_scores"):
            await self._react(message, "❌")
            return
        if message.content.startswith("!"):
            return  # Botコマンドはディベートの回答ではない
        text = (message.content or "").strip()
        is_reply = getattr(message, "reference", None) is not None
        reason = validate_answer(text, is_reply=is_reply)
        reaction = reaction_for(reason)
        if reason is not None:
            if reaction is not None:
                await self._react(message, reaction)
            return
        # チェック→記録→✅・返信までをロックで囲む。
        # 同時回答でカウントが目標を超えるのを防ぐ。
        # 採点の依頼はロックの外。
        entry = None
        async with self._answer_lock:
            battle = self.store.current()
            if battle is None or battle.get("awaiting_scores"):
                return
            count, target = self.store.record_answer(
                message.id, message.author.id, text)
            entry = next((e for e in battle["entries"]
                          if e.get("message_id") == message.id), None)
            await self._react(message, "✅")
            try:
                await message.reply(
                    format_accept_reply(battle["section_no"], target - count),
                    mention_author=False,
                    allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass
            if count >= target:
                task = self._section_task
                if task is None or task.done():
                    self._section_task = asyncio.create_task(
                        self._wait_and_post_section(message.channel,
                                                    battle["run_id"]))
        if entry is not None:
            await self._request_score(message.channel, message, entry)

    # ---------- スラッシュコマンド ----------

    @debate.command(name="start", description="英語ディベートを開始する")
    @app_commands.describe(theme="お題", sections="セクション数（省略時は1）")
    async def debate_start(self, interaction: discord.Interaction,
                           theme: str, sections: int = 1):
        if not self.channel_id:
            await interaction.response.send_message(
                "ディベートチャンネルが設定されていません。",
                ephemeral=True)
            return
        if self.store.current() is not None:
            await interaction.response.send_message(
                "既にディベートが進行中です。キューに入れる場合は /debate queue を使ってください。",
                ephemeral=True)
            return
        theme = (theme or "").strip()
        if not theme or len(theme) > MAX_THEME_CHARS:
            await interaction.response.send_message(
                f"お題は1〜{MAX_THEME_CHARS}文字で指定してください。",
                ephemeral=True)
            return
        if not 1 <= sections <= MAX_SECTIONS:
            await interaction.response.send_message(
                f"セクション数は1〜{MAX_SECTIONS}で指定してください。",
                ephemeral=True)
            return
        channel = self._battle_channel()
        if channel is None:
            await interaction.response.send_message(
                "ディベートチャンネルが見つかりません。",
                ephemeral=True)
            return
        await self._start_battle(channel, theme, sections,
                                 interaction.user.id)
        await interaction.response.send_message(
            f"ディベートを開始しました（テーマ：{theme}）。",
            ephemeral=True)

    @debate.command(name="queue", description="次のディベートをキューに入れる")
    @app_commands.describe(theme="お題", sections="セクション数（省略時は1）")
    async def debate_queue(self, interaction: discord.Interaction,
                           theme: str, sections: int = 1):
        if not self.channel_id:
            await interaction.response.send_message(
                "ディベートチャンネルが設定されていません。",
                ephemeral=True)
            return
        theme = (theme or "").strip()
        if not theme or len(theme) > MAX_THEME_CHARS:
            await interaction.response.send_message(
                f"お題は1〜{MAX_THEME_CHARS}文字で指定してください。",
                ephemeral=True)
            return
        if not 1 <= sections <= MAX_SECTIONS:
            await interaction.response.send_message(
                f"セクション数は1〜{MAX_SECTIONS}で指定してください。",
                ephemeral=True)
            return
        if self.store.current() is None:
            channel = self._battle_channel()
            if channel is None:
                await interaction.response.send_message(
                    "ディベートチャンネルが見つかりません。",
                    ephemeral=True)
                return
            await self._start_battle(channel, theme, sections,
                                     interaction.user.id)
            await interaction.response.send_message(
                f"ディベートを開始しました（テーマ：{theme}）。",
                ephemeral=True)
            return
        self.store.queue_battle(theme, sections, interaction.user.id)
        await interaction.response.send_message(
            f"次のディベートとしてキューに入れました（テーマ：{theme}）。",
            ephemeral=True)

    @debate.command(name="cancel", description="進行中のディベートを中止する")
    async def debate_cancel(self, interaction: discord.Interaction):
        battle = self.store.current()
        if battle is None:
            await interaction.response.send_message(
                "進行中のディベートはありません。",
                ephemeral=True)
            return
        is_admin = bool(getattr(
            getattr(interaction.user, "guild_permissions", None),
            "administrator", False))
        if (interaction.user.id != battle.get("started_by")
                and not is_admin):
            await interaction.response.send_message(
                "中止できるのは開始者か管理者だけです。",
                ephemeral=True)
            return
        if self._section_task is not None:
            self._section_task.cancel()
            self._section_task = None
        self.store.end_battle()
        channel = self._battle_channel()
        if channel is not None:
            try:
                await channel.send("ディベートを中止しました。")
            except discord.HTTPException:
                pass
        await interaction.response.send_message(
            "ディベートを中止しました。", ephemeral=True)

    @debate.command(name="say", description="Botにディベートで回答させる")
    @app_commands.describe(text="Botが発言する英語の意見")
    async def debate_say(self, interaction: discord.Interaction, text: str):
        battle = self.store.current()
        if battle is None:
            await interaction.response.send_message(
                "進行中のディベートはありません。",
                ephemeral=True)
            return
        is_admin = bool(getattr(
            getattr(interaction.user, "guild_permissions", None),
            "administrator", False))
        if (interaction.user.id != battle.get("started_by")
                and not is_admin):
            await interaction.response.send_message(
                "Botに回答させられるのは開始者か管理者だけです。",
                ephemeral=True)
            return
        reason = validate_answer((text or "").strip(), is_reply=False)
        if reason is not None:
            reason_messages = {
                "hyphen": "ハイフンを含むものは回答として数えません。",
                "japanese": "日本語が多いものは回答として数えません。",
                "empty": "空のメッセージは回答になりません。",
            }
            await interaction.response.send_message(
                reason_messages.get(reason, "その内容は回答として"
                                    "受け付けられません。"),
                ephemeral=True)
            return
        channel = self._battle_channel()
        if channel is None:
            await interaction.response.send_message(
                "ディベートチャンネルが見つかりません。",
                ephemeral=True)
            return
        await interaction.response.send_message(
            "Botに回答させます。", ephemeral=True)
        try:
            sent = await channel.send(text)
        except discord.HTTPException:
            return
        self._bot_answer_ids.add(sent.id)
        await self._handle_message(sent)

    @debate.command(name="status", description="ディベートの進行状況を表示する")
    async def debate_status(self, interaction: discord.Interaction):
        battle = self.store.current()
        if battle is None:
            queue = self.store.data.get("queue", [])
            if queue:
                themes = "、".join(q["theme"] for q in queue)
                await interaction.response.send_message(
                    "ディベートは進行中ではありません。"
                    f"キュー：{themes}", ephemeral=True)
            else:
                await interaction.response.send_message(
                    "ディベートは進行中ではありません。",
                    ephemeral=True)
            return
        queue = self.store.data.get("queue", [])
        text = (f"テーマ：{battle['theme']}\n"
                f"セクション：{battle['section_no']}/{battle['sections_total']}")
        if battle.get("awaiting_scores"):
            text += "\nセクション終了。採点結果を待っています。"
        if queue:
            text += "\nキュー：" + "、".join(q["theme"] for q in queue)
        await interaction.response.send_message(text, ephemeral=True)

    @debate.command(name="topics", description="お題一覧を表示する")
    async def debate_topics(self, interaction: discord.Interaction):
        lines = ["お題一覧："] + [f"{i + 1}. {t}" for i, t in enumerate(TOPICS)]
        await interaction.response.send_message("\n".join(lines),
                                                ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(Debate(bot))
