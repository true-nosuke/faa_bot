"""指定時刻の早押しランキング。/ranktime

指定した日時を合図として、その後に投稿したユーザーを早い順にランキングする。
合図より前の投稿はフライングとして扱う。時刻はメッセージ ID（snowflake）
から導かれる message.created_at（ミリ秒精度）で判定する。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

LOGGER = logging.getLogger(__name__)

JST = ZoneInfo("Asia/Tokyo")

DEFAULT_WINDOW_MINUTES = 5
MAX_FETCH = 200  # 履歴取得の上限（早い方から数えるため早押しには十分）
CONTENT_LEN = 100  # 引用するメッセージ内容の上限（1行目だけ）
MESSAGE_LIMIT = 2000  # Discord の 1 メッセージあたりの文字数上限
HANDICAP = timedelta(milliseconds=150)  # 手動の人のハンデ補正（記録から引く）
NON_MANUAL_NAMES = frozenset({"igarinpiano"})  # 手動扱いにしないユーザー名

TARGET_RE = re.compile(
    r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?$"
)


def parse_target(text: str) -> datetime | None:
    """「2027-01-01 00:00」「2027/1/1 0:00:00」などを JST の aware datetime にする。

    秒は省略可（省略時は 00 秒）。不正な日時（2/30 など）や形式違いは None。
    """
    m = TARGET_RE.match((text or "").strip())
    if not m:
        return None
    year, month, day, hour, minute, second = (
        int(g) if g else 0 for g in m.groups()
    )
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=JST)
    except ValueError:
        return None


def _display(author) -> str:
    return getattr(author, "mention", None) or str(author)


def _is_manual(author, msg) -> bool:
    """手動（bot・webhook ではない人）かどうか。igarinpiano は手動ではない扱い。"""
    if getattr(author, "bot", False):
        return False
    if getattr(msg, "webhook_id", None) is not None:
        return False
    name = getattr(author, "name", "") or ""
    display = getattr(author, "display_name", "") or ""
    if name in NON_MANUAL_NAMES or display in NON_MANUAL_NAMES:
        return False
    return True


def collect_entries(messages, target: datetime) -> list:
    """メッセージ一覧からランキング用のエントリーを集める。

    ユーザーごとに、合図の後の最初の 1 通と、合図の前の目標に一番近い
    1 通（フライング）を拾う。1 人が両方を送った場合は両方入る。ボットや
    webhook の発言も対象にする。
    返すのは (kind, author, created_at, content, is_manual) のリスト（送信順）。
    kind は "flying" か "ranked"。is_manual は bot・webhook・igarinpiano
    ではない人なら True。
    """
    flying_by_uid: dict = {}
    seen_ranked: set = set()
    ranked = []
    for msg in sorted(messages, key=lambda m: m.created_at):
        author = msg.author
        uid = getattr(author, "id", None)
        if uid is None:
            uid = _display(author)
        is_manual = _is_manual(author, msg)
        if msg.created_at < target:
            # 後から来るものほど目標に近いので上書きする
            flying_by_uid[uid] = ("flying", author, msg.created_at, msg.content, is_manual)
        else:
            if uid in seen_ranked:
                continue
            seen_ranked.add(uid)
            ranked.append(("ranked", author, msg.created_at, msg.content, is_manual))
    flying = sorted(flying_by_uid.values(), key=lambda e: e[2])
    return flying + ranked


def _time_str(created_at: datetime) -> str:
    t = created_at.astimezone(JST)
    return f"{t.hour:02d}:{t.minute:02d}:{t.second:02d}.{t.microsecond // 1000:03d}"


def _quote(content: str) -> str:
    """メッセージ内容の引用行。1 行目だけ、100 文字まで。空なら空文字。"""
    first = (content or "").splitlines()
    text = first[0].strip() if first else ""
    if not text:
        return ""
    if len(text) > CONTENT_LEN:
        text = text[:CONTENT_LEN] + "…"
    return f"> {text}"


def _effective_time(created_at: datetime, is_manual: bool) -> datetime:
    """ランキング用の時刻。手動の人は記録からハンデ 150ms を引く。"""
    return created_at - HANDICAP if is_manual else created_at


def format_ranking(entries, target: datetime) -> str:
    """エントリー一覧を仕様のフォーマットの文字列にする。0 件ならその旨だけ返す。

    フライングは記録順のまま、補正なし。ランキング対象は補正後の時刻で
    並べ直す。手動の人のエントリーは元の記録に打ち消し線を入れて補正後の
    記録を併記する。フライングかどうかの判定は記録時刻のままで行う。
    """
    if not entries:
        return "該当するメッセージがありませんでした。"
    t = target.astimezone(JST)
    lines = [f"# AJTCランキング {t.year}/{t.month}/{t.day} {t.hour}:{t.minute:02d}:{t.second:02d}", ""]
    flying = [e for e in entries if e[0] == "flying"]
    ranked = [e for e in entries if e[0] == "ranked"]
    ranked.sort(key=lambda e: _effective_time(e[2], e[4]))
    rank = 0
    for kind, author, created_at, content, is_manual in flying + ranked:
        time_str = _time_str(created_at)
        diff = (created_at - target).total_seconds()
        manual = "《手動》" if is_manual else ""
        if kind == "flying":
            lines.append(f"**フライング** {_display(author)}{manual} {time_str}（{abs(diff):.3f}秒早い）")
        else:
            rank += 1
            prefix = {1: "## ", 2: "### ", 3: "### "}.get(rank, "")
            if is_manual:
                corrected = _effective_time(created_at, True)
                corr_str = _time_str(corrected)
                corr_diff = (corrected - target).total_seconds()
                lines.append(
                    f"{prefix}{rank}位 {_display(author)}{manual} "
                    f"~~{time_str}（+{diff:.3f}秒）~~ {corr_str}（{corr_diff:+.3f}秒）")
            else:
                lines.append(f"{prefix}{rank}位 {_display(author)}{manual} {time_str}（+{diff:.3f}秒）")
        quote = _quote(content)
        if quote:
            lines.append(quote)
    return "\n".join(lines)


def split_text(text: str, limit: int = MESSAGE_LIMIT) -> list:
    """文字列を行単位で limit 文字以下の塊に分ける。1 行が limit を超える場合はそのまま 1 塊にする。"""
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
    return chunks


class RankTime(commands.Cog):
    """指定時刻の早押しランキング。"""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="ranktime", description="指定時刻の早押しランキングを作る")
    @app_commands.describe(
        target="合図の日時（例：2027-01-01 00:00）JST",
        window="前後何分までを対象にするか（既定5分）",
    )
    @app_commands.guild_only()
    async def ranktime(self, interaction: discord.Interaction,
                       target: str,
                       window: app_commands.Range[int, 1, 60] = DEFAULT_WINDOW_MINUTES):
        parsed = parse_target(target)
        if parsed is None:
            await interaction.response.send_message(
                "日時は「2027-01-01 00:00」の形で指定してね。", ephemeral=True)
            return
        if parsed > datetime.now(timezone.utc):
            await interaction.response.send_message(
                "未来の日時は指定できないよ。", ephemeral=True)
            return
        channel = interaction.channel
        if channel is None:
            await interaction.response.send_message(
                "このコマンドはチャンネルで使ってね。", ephemeral=True)
            return
        await interaction.response.defer()
        start = parsed.astimezone(timezone.utc)
        before = start + timedelta(minutes=window)
        after = start - timedelta(minutes=window)
        try:
            messages = [m async for m in channel.history(
                after=after, before=before, limit=MAX_FETCH)]
        except discord.HTTPException:
            LOGGER.exception("ranktime: 履歴の取得に失敗しました")
            await interaction.followup.send("履歴の取得に失敗しました。もう一度試してね。")
            return
        entries = collect_entries(messages, parsed)
        text = format_ranking(entries, parsed)
        for chunk in split_text(text):
            # メンションは表示するが通知は送らない
            await interaction.followup.send(
                chunk, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot: commands.Bot):
    await bot.add_cog(RankTime(bot))
