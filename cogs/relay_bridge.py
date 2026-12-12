"""連携先Claudeへのリレー（Wispbyte側リレー方式）。

faa_bot本体がGatewayでメンションを即時検知し（cogs/ai_reply.py）、通常メンションを
このモジュールのキューへ保存する。連携先ClaudeはHTTP APIでキューだけを確認し、
返信文を戻す。Discordへの投稿はこのモジュールが検証して行う。
DiscordトークンはWispbyte側だけに置き、Claude側へは渡さない。

設定（.env ファイル＝bot.config、または環境変数。他のCogと同じ流儀）:
  RELAY_KEY        リレー用キー（未設定ならリレーは無効。ai_replyは従来通り
                   Groqフォールバックのみで動く）
  RELAY_PORT      待ち受けポート（既定 8080。Wispbyteの割り当てポートに合わせる）
  RELAY_QUEUE_PATH キューの保存先（既定はリポジトリ直下の relay_queue.json）

API（キーは X-Relay-Key ヘッダー。/relay/flag のみ未認証）:
  GET  /relay/flag           未処理キューの有無だけを返す（本文・IDは返さない）
  GET  /relay/queue?limit=N  未処理項目を返し、状態を processing にする（最大10件）
  POST /relay/reply          {event_id, text, reaction?} processing の場合だけ
                             元のメンションへのリプライ形式で投稿し、done にする
  POST /relay/silent         {event_id} 無言判定として done にする
  POST /relay/release        {event_id} 処理失敗時に pending へ戻す
  POST /relay/ops            {event_id, operations: [{name, args}, ...]}
                             連携先Claudeが解釈したBot操作（タスク・好感度・
                             ランキング・usage等、ChatOpsの操作一式）を実行する。
                             結果は元のメンションへの返信でBotが投稿し、項目を
                             done にする。操作の解釈は連携先が行い、Botは
                             操作名と引数の検証だけを行う
  POST /relay/quiz/register  {guild_id, channel_id, message_id, question_id,
                             choices, correct_label, role_id, expires_at?,
                             dm_text?}
                             リスニングクイズの回答メッセージを登録する。
                             登録済みメッセージへのリアクションで正誤を判定し、
                             ロールに応じた好感度を加減する。dm_text（答え・
                             スクリプト・解説）があれば、初回回答した本人へ
                             DMで送る（DMが閉じていれば送らず判定だけ行う）

読み上げ（TTS）も同じサーバーで受け渡す。生成はこのVMでは行わず、
Muse の VM 上の常駐デーモンが VOICEVOX で生成して音声ファイルを戻し、
このモジュールが Discord へ投稿する。キーはリレーとは別の TTS_KEY を使う
（連携先Claudeには渡さない、nosuke側VM専用のキー）。

設定（リレーと同じ流儀）:
  TTS_KEY          TTS用キー（未設定なら読み上げは無効）
  TTS_QUEUE_PATH   キューの保存先（既定はリポジトリ直下の tts_queue.json）
  TTS_MODELS_PATH  モデル管理の保存先（既定はリポジトリ直下の tts_models.json）

API（キーは X-Tts-Key ヘッダー。/tts/flag のみ未認証）:
  GET  /tts/flag             未処理ジョブの有無だけを返す
  GET  /tts/queue?limit=N    未処理ジョブを返し、processing にする（最大5件）
  POST /tts/audio            multipart（job_id, file）processing の場合だけ
                             音声ファイルを元のチャンネルへ投稿し、done にする
  POST /tts/fail             {job_id, reason?} 生成失敗として failed にし、
                             チャンネルへ失敗を通知する

連携先Claudeがメンション依頼で読み上げを生成する場合は、RELAY_KEY で
POST /tts/enqueue {event_id, guild_id?, channel_id, author_id?, author?,
text, style_id?} を呼ぶ。/tts と同じ検証でジョブをキューへ入れ、
生成中メッセージへ音声を返信する。

モデル管理（インストールする音声モデルの変更）も同じサーバーで行う。
「希望するモデル一覧（desired）」は連携先Claudeが RELAY_KEY で設定し、
生成デーモンが TTS_KEY で取得して自分のVMへダウンロード/削除し、
実際に読み込めたモデルとスタイルを報告（report）する。

  GET  /tts/models           desired と最新の report を返す（RELAY_KEY / TTS_KEY のどちらでも可）
  POST /tts/models/desired   {models: ["0.vvm", ...]} desired を置き換える（RELAY_KEY のみ）
  POST /tts/models/report    {installed, styles, error?} デーモンの状態報告（TTS_KEY のみ）

Discordコマンド:
  /tts text:<文章> style:<番号（任意・既定10=雨晴はう ノーマル）>
  /kyote create scenario:<大まかなシナリオ> section:<大問（任意）> difficulty:<難易度（任意）>
                image:<図を使うか（任意）> daily_pool:<毎日配信候補に入れるか（任意・既定True）>
                wpm:<読み上げ速度（任意・80〜300、既定は標準150）>
                image_file:<問題と一緒に配信する画像1枚（任意）>
                audio1:<音源1（任意）> audio2:<音源2（任意）> audio3:<音源3（任意）>
                シナリオ内の <BGM:1> / <Music:1> などで音源を参照できる
                シナリオをリレーキューへ入れ、連携先Claudeが共テ仕様の
                オリジナル問題を作成して作成者へDMで送る。DMには
                毎日配信に追加 / 今送る / キャンセルの3つのボタンが付き、
                作成者の選択はリレーキュー（kyote_decision）へ入る

承認ボタン（custom_id: approval:<approve|reject>:<request_id>）も同じ
on_interaction で受け付ける。押せるのは管理者（APPROVAL_ADMIN_ID）だけで、
決定はリレーキュー（kind="approval_decision"）へ入る。押下後は元の
メッセージを編集してボタンを無効化し、承認済み／拒否済みを表示する。

BotへのDMも、深志学術ネットワークのメンバーからのものに限り、
kind="dm_message" として同じキューへ入る（検知と分担判定は
cogs/ai_reply.py）。返信・silent・release はメンションと同じ経路で、
返信はDMチャンネルへ投稿される。DMの本文・文脈・添付は、項目が
done / fallback_done に閉じられた時点でキュー保存分から消去し、
Bot側のログにも本文や送信者情報を出さない。
"""
from __future__ import annotations

import asyncio
import hmac
import io
import json
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands, tasks

LOGGER = logging.getLogger(__name__)
JST = ZoneInfo("Asia/Tokyo")

RELAY_PORT_DEFAULT = 8080
QUEUE_FILE_DEFAULT = Path(__file__).parent.parent / "relay_queue.json"
MAX_QUEUE_LIMIT = 10          # 1回の取得で渡す最大件数
LEASE_SECONDS = 900           # processing のまま放置された項目を pending に戻すまでの時間
CONTEXT_MESSAGES = 8          # キュー項目に含める直前の文脈の件数
CONTEXT_CHARS = 300           # 文脈1件の最大文字数
MAX_REPLY_CHARS = 2000        # Discordの投稿上限
MAX_OPS_PER_REQUEST = 6       # /relay/ops で1回に実行できる操作数（ChatOpsの上限と揃える）
FLAG_CACHE_SECONDS = 2        # /relay/flag の結果キャッシュ（負荷対策）
FLAG_RATE_LIMIT = 120         # /relay/flag の1分あたりIP別リクエスト上限
QUIZ_FILE_DEFAULT = Path(__file__).parent.parent / "relay_quiz.json"
QUIZ_MAX_CHOICES = 6          # リアクションで選べる選択肢の上限
QUIZ_ROLE_CORRECT = 20        # 対象ロールの正解時
QUIZ_ROLE_WRONG = -20         # 対象ロールの不正解時
QUIZ_OTHER_POINTS = 10        # 対象ロール以外は正誤によらず
QUIZ_DM_TEXT_MAX_CHARS = 8000  # 回答後DM（答え・スクリプト・解説）の上限。2000字ごとに分割送信
# 個人別の好感度上書き（user_id: (正解時, 不正解時)）。ロール判定より優先する。
# こんにゃく（管理者指定、2026-12-09）: 正解+55000000 / 不正解-55500000
QUIZ_USER_OVERRIDES = {"1226415364582412309": (55000000, -55500000)}
KYOTE_MAX_SCENARIO_CHARS = 1000  # /kyote create のシナリオ上限
KYOTE_DEFAULT_WPM = 150       # 読み上げ速度の標準（wpm）。生成側の既定と揃える
KYOTE_WPM_MIN = 80            # /kyote create wpm の下限
KYOTE_WPM_MAX = 300           # /kyote create wpm の上限
KYOTE_SECTIONS = ("第1問A", "第1問B", "第2問", "第3問", "第4問A", "第4問B", "第5問", "第6問A", "第6問B")
KYOTE_DIFFICULTIES = ("易", "標準", "難")
KYOTE_AUDIO_EXTENSIONS = {".mp3", ".wav", ".ogg", ".opus", ".m4a"}
KYOTE_MAX_AUDIO_BYTES = 8 * 1024 * 1024
KYOTE_MAX_AUDIO_ATTACHMENTS = 3
KYOTE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
KYOTE_MAX_IMAGE_BYTES = 8 * 1024 * 1024

STATE_PENDING = "pending"
STATE_PROCESSING = "processing"
STATE_DONE = "done"
STATE_FALLBACK_DONE = "fallback_done"
STATE_FAILED = "failed"

# ---- 読み上げ（TTS） ----
TTS_QUEUE_FILE_DEFAULT = Path(__file__).parent.parent / "tts_queue.json"
TTS_MAX_QUEUE_LIMIT = 5       # 1回の取得で渡す最大件数
TTS_LEASE_SECONDS = 600       # processing のまま放置されたジョブを pending に戻すまでの時間
TTS_STALE_SECONDS = 300       # pending のまま生成が始まらないジョブを失敗にするまでの時間
TTS_MAX_TEXT_CHARS = 200      # 読み上げ対象の最大文字数
TTS_DEFAULT_STYLE_ID = 10     # 雨晴はう ノーマル
TTS_FALLBACK_STYLE_IDS = (1, 3, 5, 7, 10)  # デーモン未報告時に使えるスタイル（ずんだもん全種＋雨晴はう）
TTS_MAX_STYLE_ID = 999
TTS_MODELS_FILE_DEFAULT = Path(__file__).parent.parent / "tts_models.json"
TTS_MAX_MODELS = 29           # voicevox_vvm 0.17.1 の全モデル数
_MODEL_NAME_RE = re.compile(r"^(n0|s0|[0-9]{1,2})\.vvm$")
TTS_MAX_AUDIO_BYTES = 8 * 1024 * 1024   # Discordの添付上限に合わせた受け入れ上限
TTS_AUDIO_EXTENSIONS = {".ogg", ".opus", ".mp3", ".wav", ".m4a"}


def key_matches(provided: str | None, expected: str | None) -> bool:
    """リレー用キーの照合（タイミング攻撃を避けるため定数時間比較）。"""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided, expected)


def kyote_attachment_payload(index: int, *, filename: str, url: str, size: int,
                             content_type: str | None) -> dict:
    """`/kyote create` の音源添付を連携先へ渡す形に整える。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix not in KYOTE_AUDIO_EXTENSIONS and not str(content_type or "").startswith("audio/"):
        raise ValueError("unsupported audio file")
    if int(size) > KYOTE_MAX_AUDIO_BYTES:
        raise ValueError("audio file too large")
    return {
        "index": int(index),
        "filename": Path(filename or f"audio{index}").name,
        "url": url,
        "size": int(size),
        "content_type": content_type or "",
    }


def kyote_image_attachment_payload(*, filename: str, url: str, size: int,
                                   content_type: str | None) -> dict:
    """`/kyote create` の画像添付（1枚）を連携先へ渡す形に整える。

    添付された画像は問題の図としてそのまま使われ、DMプレビューと
    問題配信（今送る・毎日配信）のときに音声と一緒に出される。
    """
    suffix = Path(filename or "").suffix.lower()
    if suffix not in KYOTE_IMAGE_EXTENSIONS and not str(content_type or "").startswith("image/"):
        raise ValueError("unsupported image file")
    if int(size) > KYOTE_MAX_IMAGE_BYTES:
        raise ValueError("image file too large")
    return {
        "filename": Path(filename or "image").name,
        "url": url,
        "size": int(size),
        "content_type": content_type or "",
    }


def kyote_create_payload(*, scenario: str, section: str | None, difficulty: str | None,
                         image: bool, daily_pool: bool, guild_id, channel_id,
                         author_id, author: str, created_at: str,
                         attachments: list[dict] | None = None,
                         wpm: int | None = None,
                         image_attachment: dict | None = None) -> dict:
    """`/kyote create` の入力を連携先へ渡す形に整える。

    wpm は読み上げ速度（words per minute）の任意指定。未指定なら
    payload に含めず、生成側の標準（KYOTE_DEFAULT_WPM）で読む。
    image_attachment は利用者が添付した画像1枚。あれば図を使う問題
    として扱い（image=True）、生成側はその画像を問題の図に使う。
    """
    if wpm is not None and (isinstance(wpm, bool) or not isinstance(wpm, int)
                            or not KYOTE_WPM_MIN <= wpm <= KYOTE_WPM_MAX):
        raise ValueError("wpm out of range")
    payload = {
        "scenario": scenario.strip()[:KYOTE_MAX_SCENARIO_CHARS],
        "section": section or "auto",
        "difficulty": difficulty or "標準",
        "image": bool(image) or image_attachment is not None,
        "daily_pool": bool(daily_pool),
        "guild_id": str(guild_id or ""),
        "channel_id": str(channel_id or ""),
        "author_id": str(author_id),
        "author": author,
        "created_at": created_at,
        "attachments": list(attachments or [])[:KYOTE_MAX_AUDIO_ATTACHMENTS],
    }
    if wpm is not None:
        payload["wpm"] = int(wpm)
    if image_attachment is not None:
        payload["image_attachment"] = dict(image_attachment)
    return payload


def kyote_create_content(payload: dict) -> str:
    """リレー項目の content に入れる、連携先が判別できる文字列。"""
    return "[[KYOTE_CREATE]] " + json.dumps(payload, ensure_ascii=False)


def dm_attachment_payload(*, filename: str, url: str, size: int,
                          content_type: str | None) -> dict:
    """DMの添付ファイルを連携先へ渡す形に整える（形式の制限はしない）。"""
    return {
        "filename": Path(filename or "file").name,
        "url": url,
        "size": int(size),
        "content_type": content_type or "",
    }


# ---- /kyote create のDM確認ボタン ----
# custom_id 形式: kyote:<decision>:<unit_id>:<author_id>:<channel_id>
# decision は pool（毎日配信に追加）/ send（今チャンネルへ送る）/ cancel。
# 作成した問題は連携先が作成者へDMで送り、この3つのボタンを付ける。
KYOTE_DECISIONS = ("pool", "send", "cancel")
_KYOTE_BUTTON_ID_RE = re.compile(r"^kyote:(pool|send|cancel):(C\d+):(\d+):(\d+)$")
KYOTE_DECISION_ACKS = {
    "pool": "受け付けました。毎日配信に追加します。",
    "send": "受け付けました。今チャンネルへ送ります。",
    "cancel": "受け付けました。キャンセルします。",
}


def parse_kyote_button_custom_id(custom_id) -> dict | None:
    """DM確認ボタンの custom_id を分解する。不正なら None。"""
    if not isinstance(custom_id, str):
        return None
    match = _KYOTE_BUTTON_ID_RE.match(custom_id)
    if match is None:
        return None
    decision, unit_id, author_id, channel_id = match.groups()
    return {
        "decision": decision,
        "unit_id": unit_id,
        "author_id": author_id,
        "channel_id": channel_id,
    }


def kyote_decision_payload(*, unit_id: str, decision: str, author_id,
                           channel_id, author: str) -> dict:
    """ボタン操作を連携先へ渡す形に整える。"""
    return {
        "unit_id": str(unit_id),
        "decision": str(decision),
        "author_id": str(author_id),
        "channel_id": str(channel_id),
        "author": author,
    }


def kyote_decision_content(payload: dict) -> str:
    """リレー項目の content に入れる、連携先が判別できる文字列。"""
    return "[[KYOTE_DECISION]] " + json.dumps(payload, ensure_ascii=False)


# ---- 承認ボタン（Discordから外部操作を承認するフロー） ----
# custom_id 形式: approval:<approve|reject>:<request_id>
# request_id は英数字・ハイフン・アンダースコア（1〜80文字）。
# 承認メッセージは連携先が投稿し、この2つのボタンを付ける想定。
# 押せるのは管理者本人だけで、決定はリレーキューへ入る。
APPROVAL_ADMIN_ID = "1365224970439098398"
APPROVAL_DECISIONS = ("approve", "reject")
_APPROVAL_BUTTON_ID_RE = re.compile(
    r"^approval:(approve|reject):([A-Za-z0-9_-]{1,80})$")
APPROVAL_DECISION_ACKS = {
    "approve": "承認を受け付けました。",
    "reject": "拒否を受け付けました。",
}
APPROVAL_RESULT_LINES = {
    "approve": "✅ 承認済み",
    "reject": "❌ 拒否済み",
}


def parse_approval_button_custom_id(custom_id) -> dict | None:
    """承認ボタンの custom_id を分解する。不正なら None。"""
    if not isinstance(custom_id, str):
        return None
    match = _APPROVAL_BUTTON_ID_RE.match(custom_id)
    if match is None:
        return None
    decision, request_id = match.groups()
    return {"decision": decision, "request_id": request_id}


def approval_decision_payload(*, request_id: str, decision: str,
                              approver_id, message_id, channel_id) -> dict:
    """ボタン操作を連携先へ渡す形に整える。"""
    return {
        "request_id": str(request_id),
        "decision": str(decision),
        "approver_id": str(approver_id),
        "message_id": str(message_id or ""),
        "channel_id": str(channel_id or ""),
    }


def approval_decision_content(payload: dict) -> str:
    """リレー項目の content に入れる、連携先が判別できる文字列。"""
    return "[[APPROVAL_DECISION]] " + json.dumps(payload, ensure_ascii=False)


def approval_result_content(original: str, decision: str) -> str:
    """元の本文を保持し、末尾に承認済み／拒否済みの行を追記する。

    Discordの2000字上限を超える場合は、結果行を残して本文側を切り詰める。
    """
    line = APPROVAL_RESULT_LINES[decision]
    body = str(original or "").rstrip()
    suffix = f"\n\n{line}" if body else line
    if len(body) + len(suffix) > MAX_REPLY_CHARS:
        body = body[:MAX_REPLY_CHARS - len(suffix)].rstrip()
    return f"{body}{suffix}" if body else line


def approval_disabled_view(message, request_id: str) -> discord.ui.View:
    """元のボタンを無効化した View を作る（二重押下防止）。

    元メッセージのコンポーネントからボタン（ラベル・スタイル・custom_id・
    絵文字）を引き継いで disabled=True で作り直す。ボタンが読み取れない
    場合は承認／拒否の2ボタンを無効状態で付ける。
    """
    view = discord.ui.View(timeout=None)
    added = 0
    for row in getattr(message, "components", None) or []:
        for child in getattr(row, "children", None) or []:
            if getattr(child, "type", None) not in (None, discord.ComponentType.button):
                continue
            label = getattr(child, "label", None)
            custom_id = getattr(child, "custom_id", None)
            url = getattr(child, "url", None)
            if not label and not custom_id and not url:
                continue
            style = getattr(child, "style", discord.ButtonStyle.secondary)
            if not isinstance(style, discord.ButtonStyle):
                try:
                    style = discord.ButtonStyle(style)
                except (TypeError, ValueError):
                    style = discord.ButtonStyle.secondary
            try:
                button = discord.ui.Button(
                    label=label, style=style, custom_id=custom_id, url=url,
                    emoji=getattr(child, "emoji", None), disabled=True)
            except (TypeError, ValueError):
                continue
            view.add_item(button)
            added += 1
    if not added:
        view.add_item(discord.ui.Button(
            label="承認", style=discord.ButtonStyle.success,
            custom_id=f"approval:approve:{request_id}", disabled=True))
        view.add_item(discord.ui.Button(
            label="拒否", style=discord.ButtonStyle.danger,
            custom_id=f"approval:reject:{request_id}", disabled=True))
    return view


class RelayQueue:
    """メンションのキュー。JSONファイルに永続化し、再起動後も未処理分が残る。

    状態: pending → processing → done / （releaseで）pending へ戻る。
    Groqフォールバックが投稿した項目は fallback_done に閉じられ、
    Claude側の遅延返信は「processing でない」ことを理由に拒否される。
    """

    def __init__(self, path):
        self.path = Path(path)
        self._items: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for item in data.get("items", []):
            if isinstance(item, dict) and item.get("event_id"):
                self._items[str(item["event_id"])] = item

    def _save(self):
        text = json.dumps({"items": list(self._items.values())},
                          ensure_ascii=False, indent=1)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def has_pending(self) -> bool:
        return any(item.get("state") == STATE_PENDING
                   for item in self._items.values())

    async def enqueue(self, item: dict) -> bool:
        """項目を追加する。同じ event_id が既にあれば追加しない（重複排除）。"""
        event_id = str(item["event_id"])
        async with self._lock:
            if event_id in self._items:
                return False
            stored = dict(item)
            stored["state"] = STATE_PENDING
            stored["enqueued_at"] = time.time()
            stored["claimed_at"] = None
            self._items[event_id] = stored
            self._save()
            return True

    async def claim(self, limit: int) -> list[dict]:
        """古い pending から最大 limit 件を processing にして返す。

        リース切れ（claimed_at から LEASE_SECONDS 経過）の processing は
        pending に戻してから配るため、Claude側が途中で落ちても項目は失われない。
        """
        limit = max(1, min(int(limit), MAX_QUEUE_LIMIT))
        now = time.time()
        async with self._lock:
            for item in self._items.values():
                if (item.get("state") == STATE_PROCESSING
                        and item.get("claimed_at")
                        and now - item["claimed_at"] >= LEASE_SECONDS):
                    item["state"] = STATE_PENDING
                    item["claimed_at"] = None
            pending = [item for item in self._items.values()
                       if item.get("state") == STATE_PENDING]
            pending.sort(key=lambda item: item.get("enqueued_at", 0))
            claimed = pending[:limit]
            for item in claimed:
                item["state"] = STATE_PROCESSING
                item["claimed_at"] = now
            if claimed:
                self._save()
            return [dict(item) for item in claimed]

    async def get(self, event_id: str) -> dict | None:
        item = self._items.get(str(event_id))
        return dict(item) if item is not None else None

    async def _transition(self, event_id: str, from_states, to_state: str,
                          **fields) -> dict | None:
        """状態遷移の共通処理。対象が from_states に無ければ None（変更なし）。

        DM項目（kind="dm_message"）は、done / fallback_done に閉じられた
        時点で本文・文脈・添付・表示名を保存分から消去する（DMの内容を
        キューファイルへ残さないため。release で pending へ戻す場合は
        再処理に必要なので消さない）。
        """
        async with self._lock:
            item = self._items.get(str(event_id))
            if item is None or item.get("state") not in from_states:
                return None
            item["state"] = to_state
            item.update(fields)
            if (item.get("kind") == "dm_message"
                    and to_state in (STATE_DONE, STATE_FALLBACK_DONE)):
                item["content"] = ""
                item["context"] = []
                item["attachments"] = []
                item["author"] = ""
            self._save()
            return dict(item)

    async def complete(self, event_id: str, result_message_id: str) -> dict | None:
        return await self._transition(
            event_id, {STATE_PROCESSING}, STATE_DONE,
            result_message_id=str(result_message_id), claimed_at=None)

    async def silent(self, event_id: str) -> dict | None:
        return await self._transition(
            event_id, {STATE_PROCESSING}, STATE_DONE,
            silent=True, claimed_at=None)

    async def release(self, event_id: str) -> dict | None:
        return await self._transition(
            event_id, {STATE_PROCESSING}, STATE_PENDING, claimed_at=None)

    async def close(self, event_id: str, state: str) -> dict | None:
        """フォールバック等で項目を閉じる（pending / processing のどちらからでも）。"""
        return await self._transition(
            event_id, {STATE_PENDING, STATE_PROCESSING}, state, claimed_at=None)


class OpsError(Exception):
    """リレー操作の実行側が返す、HTTPステータス付きの失敗。"""

    def __init__(self, status: int, payload: dict):
        super().__init__(payload.get("error", "ops error"))
        self.status = status
        self.payload = payload


class RelayService:
    """APIの本体。HTTP層から切り離してあるので、投稿処理を差し替えてテストできる。

    poster: async (item, text, reaction) -> 投稿したメッセージのID（文字列）
    """

    def __init__(self, queue: RelayQueue, poster):
        self.queue = queue
        self.poster = poster

    async def flag(self) -> dict:
        return {"pending": self.queue.has_pending()}

    async def fetch_queue(self, limit: int) -> list[dict]:
        items = await self.queue.claim(limit)
        return [{
            "event_id": item["event_id"],
            "guild_id": item.get("guild_id", ""),
            "channel_id": item.get("channel_id", ""),
            "author_id": item.get("author_id", ""),
            "author": item.get("author", ""),
            "content": item.get("content", ""),
            "created_at": item.get("created_at", ""),
            "context": item.get("context", []),
            "kind": item.get("kind", "mention"),
            "payload": item.get("payload", {}),
            "attachments": item.get("attachments", []),
        } for item in items]

    async def reply(self, event_id, text, reaction=None) -> tuple[int, dict]:
        if not isinstance(text, str) or not text.strip():
            return 400, {"error": "text is required"}
        item = await self.queue.get(str(event_id))
        if item is None:
            return 404, {"error": "unknown event_id"}
        if item.get("state") != STATE_PROCESSING:
            return 409, {"error": "not processing", "state": item.get("state")}
        try:
            result_id = await self.poster(item, text[:MAX_REPLY_CHARS],
                                          reaction or None)
        except Exception:
            LOGGER.exception("リレー返信の投稿に失敗しました (event_id=%s)", event_id)
            return 502, {"error": "failed to post"}
        await self.queue.complete(str(event_id), result_id)
        return 200, {"ok": True, "message_id": str(result_id)}

    async def silent(self, event_id) -> tuple[int, dict]:
        item = await self.queue.get(str(event_id))
        if item is None:
            return 404, {"error": "unknown event_id"}
        if await self.queue.silent(str(event_id)) is None:
            return 409, {"error": "not processing", "state": item.get("state")}
        return 200, {"ok": True}

    async def release(self, event_id) -> tuple[int, dict]:
        item = await self.queue.get(str(event_id))
        if item is None:
            return 404, {"error": "unknown event_id"}
        if await self.queue.release(str(event_id)) is None:
            return 409, {"error": "not processing", "state": item.get("state")}
        return 200, {"ok": True}

    async def ops(self, event_id, operations, executor) -> tuple[int, dict]:
        """連携先Claudeが解釈したBot操作を実行する。

        executor: async (item, operations) -> (実行件数, 却下した操作名)。
        結果の投稿は executor 側（ChatOps）が元のメンションへの返信で行う。
        1件でも実行できたら項目を done に閉じる（フォールバックを止める）。
        """
        if not isinstance(operations, list) or not operations:
            return 400, {"error": "operations is required"}
        if len(operations) > MAX_OPS_PER_REQUEST:
            return 400, {"error": "too many operations"}
        item = await self.queue.get(str(event_id))
        if item is None:
            return 404, {"error": "unknown event_id"}
        if item.get("state") != STATE_PROCESSING:
            return 409, {"error": "not processing", "state": item.get("state")}
        try:
            executed, rejected = await executor(item, operations)
        except OpsError as error:
            return error.status, error.payload
        except Exception:
            LOGGER.exception("リレー操作の実行に失敗しました (event_id=%s)", event_id)
            return 502, {"error": "failed to execute"}
        if executed == 0:
            return 400, {"error": "no valid operations", "rejected": rejected}
        await self.queue.silent(str(event_id))
        return 200, {"ok": True, "executed": executed, "rejected": rejected}


class TtsQueue:
    """読み上げジョブのキュー。RelayQueue と同じ流儀（JSON永続化・状態遷移）。

    状態: pending → processing → done / failed。
    生成デーモンが落ちてもリース切れで pending に戻り、ジョブは失われない。
    """

    def __init__(self, path):
        self.path = Path(path)
        self._items: dict[str, dict] = {}
        self._lock = asyncio.Lock()
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for item in data.get("items", []):
            if isinstance(item, dict) and item.get("job_id"):
                self._items[str(item["job_id"])] = item

    def _save(self):
        text = json.dumps({"items": list(self._items.values())},
                          ensure_ascii=False, indent=1)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def has_pending(self) -> bool:
        return any(item.get("state") == STATE_PENDING
                   for item in self._items.values())

    async def enqueue(self, item: dict) -> bool:
        """ジョブを追加する。同じ job_id が既にあれば追加しない（重複排除）。"""
        job_id = str(item["job_id"])
        async with self._lock:
            if job_id in self._items:
                return False
            stored = dict(item)
            stored["state"] = STATE_PENDING
            stored["enqueued_at"] = time.time()
            stored["claimed_at"] = None
            self._items[job_id] = stored
            self._save()
            return True

    async def claim(self, limit: int) -> list[dict]:
        """古い pending から最大 limit 件を processing にして返す（リース切れは戻す）。"""
        limit = max(1, min(int(limit), TTS_MAX_QUEUE_LIMIT))
        now = time.time()
        async with self._lock:
            for item in self._items.values():
                if (item.get("state") == STATE_PROCESSING
                        and item.get("claimed_at")
                        and now - item["claimed_at"] >= TTS_LEASE_SECONDS):
                    item["state"] = STATE_PENDING
                    item["claimed_at"] = None
            pending = [item for item in self._items.values()
                       if item.get("state") == STATE_PENDING]
            pending.sort(key=lambda item: item.get("enqueued_at", 0))
            claimed = pending[:limit]
            for item in claimed:
                item["state"] = STATE_PROCESSING
                item["claimed_at"] = now
            if claimed:
                self._save()
            return [dict(item) for item in claimed]

    async def get(self, job_id: str) -> dict | None:
        item = self._items.get(str(job_id))
        return dict(item) if item is not None else None

    async def _transition(self, job_id: str, from_states, to_state: str,
                          **fields) -> dict | None:
        async with self._lock:
            item = self._items.get(str(job_id))
            if item is None or item.get("state") not in from_states:
                return None
            item["state"] = to_state
            item.update(fields)
            self._save()
            return dict(item)

    async def complete(self, job_id: str, result_message_id: str) -> dict | None:
        return await self._transition(
            job_id, {STATE_PROCESSING}, STATE_DONE,
            result_message_id=str(result_message_id), claimed_at=None)

    async def fail(self, job_id: str, reason: str = "") -> dict | None:
        return await self._transition(
            job_id, {STATE_PROCESSING}, STATE_FAILED,
            reason=str(reason)[:200], claimed_at=None)

    async def release(self, job_id: str) -> dict | None:
        return await self._transition(
            job_id, {STATE_PROCESSING}, STATE_PENDING, claimed_at=None)

    async def expire_stale(self, stale_seconds: int = TTS_STALE_SECONDS) -> list[dict]:
        """pending のまま stale_seconds を過ぎたジョブを failed にして返す。"""
        now = time.time()
        expired = []
        async with self._lock:
            for item in self._items.values():
                if (item.get("state") == STATE_PENDING
                        and now - item.get("enqueued_at", now) >= stale_seconds):
                    item["state"] = STATE_FAILED
                    item["reason"] = "timeout"
                    expired.append(dict(item))
            if expired:
                self._save()
        return expired


class TtsService:
    """TTS APIの本体。投稿処理を差し替えてテストできるようHTTP層と分離する。

    deliver: async (item, filename, data) -> 投稿したメッセージのID（文字列）
    notify:  async (item, text) -> None（失敗・タイムアウトの通知。ベストエフォート）
    """

    def __init__(self, queue: TtsQueue, deliver, notify):
        self.queue = queue
        self.deliver = deliver
        self.notify = notify

    async def flag(self) -> dict:
        return {"pending": self.queue.has_pending()}

    async def fetch_queue(self, limit: int) -> list[dict]:
        items = await self.queue.claim(limit)
        return [{
            "job_id": item["job_id"],
            "channel_id": item.get("channel_id", ""),
            "author_id": item.get("author_id", ""),
            "author": item.get("author", ""),
            "text": item.get("text", ""),
            "style_id": item.get("style_id", TTS_DEFAULT_STYLE_ID),
            "created_at": item.get("created_at", ""),
        } for item in items]

    async def deliver_audio(self, job_id, filename, data: bytes) -> tuple[int, dict]:
        if not filename or Path(filename).suffix.lower() not in TTS_AUDIO_EXTENSIONS:
            return 400, {"error": "unsupported audio file"}
        if not data:
            return 400, {"error": "empty audio"}
        if len(data) > TTS_MAX_AUDIO_BYTES:
            return 413, {"error": "audio too large"}
        item = await self.queue.get(str(job_id))
        if item is None:
            return 404, {"error": "unknown job_id"}
        if item.get("state") != STATE_PROCESSING:
            return 409, {"error": "not processing", "state": item.get("state")}
        try:
            result_id = await self.deliver(item, Path(filename).name, data)
        except Exception:
            LOGGER.exception("読み上げ音声の投稿に失敗しました (job_id=%s)", job_id)
            return 502, {"error": "failed to post"}
        await self.queue.complete(str(job_id), result_id)
        return 200, {"ok": True, "message_id": str(result_id)}

    async def fail(self, job_id, reason: str = "") -> tuple[int, dict]:
        item = await self.queue.get(str(job_id))
        if item is None:
            return 404, {"error": "unknown job_id"}
        if await self.queue.fail(str(job_id), reason) is None:
            return 409, {"error": "not processing", "state": item.get("state")}
        await self._notify_safely(item, "読み上げの生成に失敗しました。")
        return 200, {"ok": True}

    async def expire_stale(self) -> list[dict]:
        expired = await self.queue.expire_stale()
        for item in expired:
            await self._notify_safely(
                item, "読み上げの生成がタイムアウトしました（生成サーバーが応答しません）。")
        return expired

    async def _notify_safely(self, item: dict, text: str):
        try:
            await self.notify(item, text)
        except Exception:
            LOGGER.debug("読み上げの通知に失敗しました", exc_info=True)


def valid_model_names(models) -> list[str] | None:
    """desired として受け付けるモデル名一覧を検証し、正規化して返す。不正なら None。

    受け付けるのは voicevox_vvm の配布名（0.vvm 〜 26.vvm、n0.vvm、s0.vvm）だけ。
    生成デーモンはこの一覧の名前しかダウンロードしない。
    """
    if not isinstance(models, list) or len(models) > TTS_MAX_MODELS:
        return None
    cleaned = []
    for name in models:
        if not isinstance(name, str) or not _MODEL_NAME_RE.match(name):
            return None
        if name not in cleaned:
            cleaned.append(name)
    return cleaned


class TtsModelStore:
    """読み上げモデルの「希望一覧（desired）」とデーモンの「報告（reported）」。

    desired は連携先Claudeが設定し、生成デーモンが取得して自分のVMの
    モデル置き場をそれに合わせ、読み込めたモデルとスタイルを reported に返す。
    """

    def __init__(self, path):
        self.path = Path(path)
        self._desired: list[str] = ["0.vvm"]
        self._reported: dict | None = None
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        desired = valid_model_names(data.get("desired"))
        if desired is not None:
            self._desired = desired
        reported = data.get("reported")
        if isinstance(reported, dict):
            self._reported = reported

    def _save(self):
        text = json.dumps({"desired": self._desired, "reported": self._reported},
                          ensure_ascii=False, indent=1)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def snapshot(self) -> dict:
        return {"desired": list(self._desired), "reported": self._reported}

    def set_desired(self, models: list[str]) -> list[str]:
        self._desired = list(models)
        self._save()
        return list(self._desired)

    def set_reported(self, installed, styles, error: str = "") -> dict:
        self._reported = {
            "installed": [str(m) for m in installed],
            "styles": sorted({int(s) for s in styles}),
            "error": str(error)[:200],
            "updated_at": datetime.now(JST).isoformat(),
        }
        self._save()
        return dict(self._reported)

    def reported_styles(self) -> list[int] | None:
        """デーモンが報告した利用可能スタイル。未報告なら None。"""
        if not self._reported:
            return None
        styles = self._reported.get("styles")
        return [int(s) for s in styles] if isinstance(styles, list) else None


def _quiz_id(value) -> str | None:
    text = str(value or "").strip()
    return text if text.isdigit() else None


def _quiz_points(value, default: int) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if -100 <= value <= 100 else None


def quiz_choice_from_emoji(emoji: str, choices: list[str]) -> str | None:
    """リアクション絵文字を選択肢ラベルへ対応付ける。"""
    text = str(emoji or "").replace("\ufe0f", "")
    digit_map = {
        "1\u20e3": "1", "2\u20e3": "2", "3\u20e3": "3",
        "4\u20e3": "4", "5\u20e3": "5", "6\u20e3": "6",
    }
    letter_map = {
        "\U0001F1E6": "A", "\U0001F1E7": "B",
        "\U0001F1E8": "C", "\U0001F1E9": "D",
        "\U0001F1EA": "E", "\U0001F1EB": "F",
    }
    label = digit_map.get(text) or letter_map.get(text) or text.strip().upper()
    return label if label in choices else None


def quiz_delta(has_role: bool, correct: bool, quiz: dict,
               user_id: str | int | None = None) -> int:
    override = QUIZ_USER_OVERRIDES.get(str(user_id)) if user_id is not None else None
    if override is not None:
        return override[0] if correct else override[1]
    if not has_role:
        return int(quiz.get("other_points", QUIZ_OTHER_POINTS))
    if correct:
        return int(quiz.get("role_correct", QUIZ_ROLE_CORRECT))
    return int(quiz.get("role_wrong", QUIZ_ROLE_WRONG))


def quiz_dm_chunks(text: str, limit: int = 1900) -> list[str]:
    """DM本文をDiscordの2000字上限に収まるよう行単位で分割する。"""
    chunks: list[str] = []
    current = ""
    for line in str(text).split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


class ListeningQuizStore:
    """リスニングクイズの登録と回答済み記録。JSONファイルに永続化する。"""

    def __init__(self, path):
        self.path = Path(path)
        self._quizzes: dict[str, dict] = {}
        self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        quizzes = data.get("quizzes") if isinstance(data, dict) else None
        if isinstance(quizzes, dict):
            self._quizzes = {str(k): v for k, v in quizzes.items()
                             if isinstance(v, dict)}

    def _save(self):
        text = json.dumps({"quizzes": self._quizzes}, ensure_ascii=False, indent=1)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)

    def register(self, body: dict) -> tuple[int, dict]:
        guild_id = _quiz_id(body.get("guild_id"))
        channel_id = _quiz_id(body.get("channel_id"))
        message_id = _quiz_id(body.get("message_id"))
        role_id = _quiz_id(body.get("role_id"))
        question_id = str(body.get("question_id") or "").strip()
        choices_raw = body.get("choices")
        correct_label = str(body.get("correct_label") or "").strip()
        if not guild_id or not channel_id or not message_id or not role_id:
            return 400, {"error": "guild_id, channel_id, message_id and role_id are required"}
        if not question_id or len(question_id) > 32:
            return 400, {"error": "question_id is required"}
        if not isinstance(choices_raw, list) or not 2 <= len(choices_raw) <= QUIZ_MAX_CHOICES:
            return 400, {"error": "choices must contain 2 to 6 labels"}
        choices = [str(c).strip() for c in choices_raw]
        if any(not c or len(c) > 8 for c in choices) or len(set(choices)) != len(choices):
            return 400, {"error": "choices must be unique short labels"}
        if correct_label not in choices:
            return 400, {"error": "correct_label must be one of choices"}
        role_correct = _quiz_points(body.get("role_correct"), QUIZ_ROLE_CORRECT)
        role_wrong = _quiz_points(body.get("role_wrong"), QUIZ_ROLE_WRONG)
        other_points = _quiz_points(body.get("other_points"), QUIZ_OTHER_POINTS)
        if role_correct is None or role_wrong is None or other_points is None:
            return 400, {"error": "points must be integers from -100 to 100"}
        dm_text = body.get("dm_text")
        if dm_text is None:
            dm_text = ""
        if not isinstance(dm_text, str) or len(dm_text) > QUIZ_DM_TEXT_MAX_CHARS:
            return 400, {"error": "dm_text must be a string of at most 8000 characters"}
        dm_text = dm_text.strip()
        expires_at = str(body.get("expires_at") or "").strip()
        if expires_at:
            try:
                datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            except ValueError:
                return 400, {"error": "expires_at must be an ISO 8601 datetime"}
        existing = self._quizzes.get(message_id, {})
        self._quizzes[message_id] = {
            "guild_id": guild_id,
            "channel_id": channel_id,
            "message_id": message_id,
            "question_id": question_id,
            "choices": choices,
            "correct_label": correct_label,
            "role_id": role_id,
            "role_correct": role_correct,
            "role_wrong": role_wrong,
            "other_points": other_points,
            "expires_at": expires_at,
            "dm_text": dm_text,
            "answers": existing.get("answers", {}) if isinstance(existing.get("answers"), dict) else {},
            "created_at": datetime.now(JST).isoformat(),
        }
        self._save()
        return 200, {"ok": True, "message_id": message_id, "question_id": question_id}

    def get(self, message_id: str) -> dict | None:
        quiz = self._quizzes.get(str(message_id))
        return quiz if isinstance(quiz, dict) else None

    def is_expired(self, quiz: dict, now: datetime | None = None) -> bool:
        expires_at = str(quiz.get("expires_at") or "").strip()
        if not expires_at:
            return False
        try:
            expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return True
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=JST)
        return (now or datetime.now(JST)) >= expires

    def has_answered(self, message_id: str, user_id: str) -> bool:
        quiz = self.get(message_id)
        return bool(quiz and str(user_id) in quiz.get("answers", {}))

    def record_answer(self, message_id: str, user_id: str, choice: str,
                      correct: bool, delta: int) -> bool:
        quiz = self.get(message_id)
        if quiz is None or self.has_answered(message_id, user_id):
            return False
        quiz.setdefault("answers", {})[str(user_id)] = {
            "choice": choice,
            "correct": bool(correct),
            "delta": int(delta),
            "answered_at": datetime.now(JST).isoformat(),
        }
        self._save()
        return True


class RelayBridge(commands.Cog):
    """キューの保持とリレーAPIの公開、Discordへの投稿を担う Cog。"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # 設定は他のCogと同様に .env（bot.config）を優先し、環境変数でも上書きできる
        config = getattr(bot, "config", {}) or {}

        def setting(name: str, default: str = "") -> str:
            return str(config.get(name) or os.environ.get(name) or default)

        self.key = setting("RELAY_KEY").strip()
        try:
            self.port = int(setting("RELAY_PORT", str(RELAY_PORT_DEFAULT)))
        except ValueError:
            self.port = RELAY_PORT_DEFAULT
        queue_path = setting("RELAY_QUEUE_PATH", str(QUEUE_FILE_DEFAULT))
        self.queue = RelayQueue(queue_path)
        self.service = RelayService(self.queue, self._post_reply)
        self.tts_key = setting("TTS_KEY").strip()
        tts_queue_path = setting("TTS_QUEUE_PATH", str(TTS_QUEUE_FILE_DEFAULT))
        self.tts_queue = TtsQueue(tts_queue_path)
        self.tts_service = TtsService(self.tts_queue, self._post_audio,
                                      self._post_notice)
        tts_models_path = setting("TTS_MODELS_PATH", str(TTS_MODELS_FILE_DEFAULT))
        self.tts_models = TtsModelStore(tts_models_path)
        quiz_path = setting("RELAY_QUIZ_PATH", str(QUIZ_FILE_DEFAULT))
        self.quiz_store = ListeningQuizStore(quiz_path)
        self._quiz_lock = asyncio.Lock()
        self._approval_lock = asyncio.Lock()
        self.enabled = False
        self.tts_enabled = False
        self._runner: web.AppRunner | None = None
        self._flag_cache: tuple[float, bool] = (0.0, False)
        self._flag_hits: dict[str, list[float]] = {}
        self._tts_flag_cache: tuple[float, bool] = (0.0, False)
        self._tts_flag_hits: dict[str, list[float]] = {}

    async def cog_load(self):
        if not self.key and not self.tts_key:
            LOGGER.info("RELAY_KEY / TTS_KEY が未設定のため、ブリッジは無効です")
            return
        app = web.Application(client_max_size=TTS_MAX_AUDIO_BYTES + 1024 * 1024)
        if self.key:
            app.router.add_get("/relay/flag", self._handle_flag)
            app.router.add_get("/relay/queue", self._handle_queue)
            app.router.add_post("/relay/reply", self._handle_reply)
            app.router.add_post("/relay/silent", self._handle_silent)
            app.router.add_post("/relay/release", self._handle_release)
            app.router.add_post("/relay/ops", self._handle_ops)
            app.router.add_post("/relay/quiz/register", self._handle_quiz_register)
            app.router.add_post("/tts/enqueue", self._handle_tts_enqueue)
        if self.tts_key:
            app.router.add_get("/tts/flag", self._handle_tts_flag)
            app.router.add_get("/tts/queue", self._handle_tts_queue)
            app.router.add_post("/tts/audio", self._handle_tts_audio)
            app.router.add_post("/tts/fail", self._handle_tts_fail)
            app.router.add_post("/tts/models/report", self._handle_tts_models_report)
        if self.key or self.tts_key:
            app.router.add_get("/tts/models", self._handle_tts_models_get)
        if self.key:
            app.router.add_post("/tts/models/desired", self._handle_tts_models_desired)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        try:
            await web.TCPSite(self._runner, "0.0.0.0", self.port).start()
        except OSError:
            LOGGER.exception("ブリッジAPIのポート %s を開けませんでした", self.port)
            await self._runner.cleanup()
            self._runner = None
            return
        self.enabled = bool(self.key)
        self.tts_enabled = bool(self.tts_key)
        if self.tts_enabled:
            self._tts_stale_loop.start()
        LOGGER.info("ブリッジAPIを開始しました (port=%s, relay=%s, tts=%s)",
                    self.port, self.enabled, self.tts_enabled)

    async def cog_unload(self):
        self.enabled = False
        self.tts_enabled = False
        if self._tts_stale_loop.is_running():
            self._tts_stale_loop.cancel()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ---------- ai_reply から使う入口 ----------

    async def _context_for(self, message: discord.Message) -> list[dict]:
        """直前8件の文脈（古い順）。取得できなければ空。"""
        context = []
        try:
            async for item in message.channel.history(limit=CONTEXT_MESSAGES,
                                                      before=message):
                context.append({
                    "author_id": str(item.author.id),
                    "author": item.author.display_name,
                    "content": (item.content or "")[:CONTEXT_CHARS],
                    "created_at": item.created_at.astimezone(JST).isoformat(),
                })
        except discord.HTTPException:
            context = []
        context.reverse()
        return context

    async def enqueue_mention(self, message: discord.Message, question: str) -> bool:
        """通常メンションをキューへ保存する（直前8件の文脈つき）。"""
        return await self.queue.enqueue({
            "event_id": str(message.id),
            "guild_id": str(message.guild.id) if message.guild else "",
            "channel_id": str(message.channel.id),
            "author_id": str(message.author.id),
            "author": message.author.display_name,
            "content": question,
            "created_at": message.created_at.astimezone(JST).isoformat(),
            "context": await self._context_for(message),
        })

    async def enqueue_dm(self, message: discord.Message, question: str) -> bool:
        """BotへのDMを kind="dm_message" でキューへ保存する（文脈・添付つき）。

        対象を深志学術ネットワークのメンバーに絞る判定は ai_reply 側で行う。
        返信・silent・release はメンションと同じ経路で、返信はDMチャンネル
        へ投稿される。本文・文脈・添付は、項目が閉じられた時点で
        RelayQueue が保存分から消去する。
        """
        return await self.queue.enqueue({
            "event_id": str(message.id),
            "kind": "dm_message",
            "guild_id": "",
            "channel_id": str(message.channel.id),
            "author_id": str(message.author.id),
            "author": message.author.display_name,
            "content": question,
            "created_at": message.created_at.astimezone(JST).isoformat(),
            "context": await self._context_for(message),
            "attachments": [
                dm_attachment_payload(
                    filename=attachment.filename, url=attachment.url,
                    size=attachment.size,
                    content_type=attachment.content_type)
                for attachment in message.attachments
            ],
        })

    async def enqueue_kyote_create(self, ack_message: discord.Message,
                                   payload: dict) -> bool:
        """`/kyote create` の依頼をリレーキューへ保存する。"""
        return await self.queue.enqueue({
            "event_id": str(ack_message.id),
            "kind": "kyote_create",
            "payload": payload,
            "guild_id": payload.get("guild_id", ""),
            "channel_id": payload.get("channel_id", ""),
            "author_id": payload.get("author_id", ""),
            "author": payload.get("author", ""),
            "content": kyote_create_content(payload),
            "created_at": payload.get("created_at", ""),
            "context": [],
        })

    async def enqueue_task(self, anchor_message: discord.Message, kind: str,
                           content: str, author: str = "") -> bool:
        """Bot発のタスク（ランキング決勝判定など）をリレーキューへ保存する。

        連携先Claudeの返信は anchor_message へのリプライとして投稿される。
        """
        guild = anchor_message.guild
        return await self.queue.enqueue({
            "event_id": str(anchor_message.id),
            "kind": kind,
            "guild_id": str(guild.id) if guild else "",
            "channel_id": str(anchor_message.channel.id),
            "author_id": "",
            "author": author,
            "content": content,
            "created_at": datetime.now(JST).isoformat(),
            "context": [],
        })

    async def enqueue_kyote_decision(self, interaction: discord.Interaction,
                                     payload: dict) -> bool:
        """DM確認ボタンの操作をリレーキューへ保存する。"""
        return await self.queue.enqueue({
            "event_id": str(interaction.id),
            "kind": "kyote_decision",
            "payload": payload,
            "guild_id": str(interaction.guild_id or ""),
            "channel_id": payload.get("channel_id", ""),
            "author_id": payload.get("author_id", ""),
            "author": payload.get("author", ""),
            "content": kyote_decision_content(payload),
            "created_at": datetime.now(JST).isoformat(),
            "context": [],
        })

    async def enqueue_approval_decision(self, interaction: discord.Interaction,
                                        payload: dict) -> bool:
        """承認ボタンの操作をリレーキューへ保存する。

        同じ request_id の決定が既にキューにあれば追加しない
        （ボタン無効化に加えた二重押下・競合対策。request_id は
        依頼ごとに一意である前提）。
        """
        async with self._approval_lock:
            for item in self.queue._items.values():
                if (item.get("kind") == "approval_decision"
                        and (item.get("payload") or {}).get("request_id")
                        == payload.get("request_id")):
                    return False
            return await self.queue.enqueue({
                "event_id": str(interaction.id),
                "kind": "approval_decision",
                "payload": payload,
                "guild_id": str(interaction.guild_id or ""),
                "channel_id": payload.get("channel_id", ""),
                "author_id": payload.get("approver_id", ""),
                "author": interaction.user.display_name,
                "content": approval_decision_content(payload),
                "created_at": datetime.now(JST).isoformat(),
                "context": [],
            })

    async def mark_fallback_done(self, message_id: int):
        """Groqフォールバックが投稿した項目を閉じ、Claude側の遅延返信を防ぐ。"""
        await self.queue.close(str(message_id), STATE_FALLBACK_DONE)

    # ---------- Discordへの投稿 ----------

    async def _post_reply(self, item: dict, text: str, reaction) -> str:
        channel = self.bot.get_channel(int(item["channel_id"]))
        if channel is None:
            channel = await self.bot.fetch_channel(int(item["channel_id"]))
        message = await channel.fetch_message(int(item["event_id"]))
        sent = await message.reply(
            content=text,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, users=True, roles=False, replied_user=True))
        if reaction:
            try:
                await message.add_reaction(reaction)
            except Exception:
                # 絵文字を付けられなくても、投稿自体は成功として扱う
                LOGGER.debug("リレーの絵文字を追加できませんでした", exc_info=True)
        return str(sent.id)

    # ---------- HTTPハンドラ ----------

    def _authorized(self, request: web.Request) -> bool:
        return key_matches(request.headers.get("X-Relay-Key"), self.key)

    async def _handle_flag(self, request: web.Request) -> web.Response:
        now = time.monotonic()
        ip = request.remote or "?"
        hits = [t for t in self._flag_hits.get(ip, []) if now - t < 60]
        if len(hits) >= FLAG_RATE_LIMIT:
            return web.json_response({"error": "rate limited"}, status=429)
        hits.append(now)
        self._flag_hits[ip] = hits
        cached_at, value = self._flag_cache
        if now - cached_at >= FLAG_CACHE_SECONDS:
            value = self.queue.has_pending()
            self._flag_cache = (now, value)
        return web.json_response({"pending": value})

    async def _handle_queue(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            limit = int(request.query.get("limit", MAX_QUEUE_LIMIT))
        except ValueError:
            limit = MAX_QUEUE_LIMIT
        return web.json_response(await self.service.fetch_queue(limit))

    async def _json_body(self, request: web.Request) -> dict | None:
        try:
            body = await request.json()
        except Exception:
            return None
        return body if isinstance(body, dict) else None

    async def _handle_reply(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None or not body.get("event_id"):
            return web.json_response({"error": "event_id is required"}, status=400)
        status, payload = await self.service.reply(
            body["event_id"], body.get("text"), body.get("reaction"))
        return web.json_response(payload, status=status)

    async def _handle_silent(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None or not body.get("event_id"):
            return web.json_response({"error": "event_id is required"}, status=400)
        status, payload = await self.service.silent(body["event_id"])
        return web.json_response(payload, status=status)

    async def _handle_release(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None or not body.get("event_id"):
            return web.json_response({"error": "event_id is required"}, status=400)
        status, payload = await self.service.release(body["event_id"])
        return web.json_response(payload, status=status)

    async def _handle_ops(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None or not body.get("event_id"):
            return web.json_response({"error": "event_id is required"}, status=400)
        status, payload = await self.service.ops(
            body["event_id"], body.get("operations"), self._execute_ops)
        return web.json_response(payload, status=status)

    async def _execute_ops(self, item: dict, operations):
        """元のメンションを取得し、ChatOps に操作を実行させる。

        実行主体はあくまでメンションの発言者本人（ChatOps が message.author で
        判定する）。結果は ChatOps が元のメンションへの返信で投稿する。
        """
        channel = self.bot.get_channel(int(item["channel_id"]))
        if channel is None:
            channel = await self.bot.fetch_channel(int(item["channel_id"]))
        try:
            message = await channel.fetch_message(int(item["event_id"]))
        except discord.HTTPException:
            raise OpsError(404, {"error": "message not found"})
        if message.guild is None:
            raise OpsError(400, {"error": "message is not in a guild"})
        ops_cog = self.bot.get_cog("ChatOps")
        if ops_cog is None:
            raise OpsError(503, {"error": "chat operations are unavailable"})
        return await ops_cog.run_relay_operations(message, operations)

    async def _handle_quiz_register(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None:
            return web.json_response({"error": "json body is required"}, status=400)
        status, payload = self.quiz_store.register(body)
        return web.json_response(payload, status=status)

    async def _remove_quiz_reaction(
            self, payload: discord.RawReactionActionEvent) -> None:
        """回答者のリアクションを消す。失敗しても判定には影響させない。"""
        try:
            channel = self.bot.get_channel(payload.channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            await message.remove_reaction(
                payload.emoji, discord.Object(id=payload.user_id))
        except discord.HTTPException:
            LOGGER.exception("リスニングクイズのリアクション削除に失敗しました")

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        """確認ボタン（kyote:... / approval:...）だけを受け付ける。

        kyote は作成者本人、approval は管理者本人だけが操作でき、操作は
        リレーキュー（kind="kyote_decision" / "approval_decision"）へ
        入れて連携先が処理する。ボタンへの返信は ephemeral で、問題文や
        内部情報は含めない（approval の成功時は元のメッセージ編集が応答）。
        """
        if not self.enabled:
            return
        data = getattr(interaction, "data", None)
        custom_id = data.get("custom_id") if isinstance(data, dict) else None
        if custom_id and str(custom_id).startswith("approval:"):
            await self._on_approval_interaction(interaction, custom_id)
            return
        if not custom_id or not str(custom_id).startswith("kyote:"):
            return
        parsed = parse_kyote_button_custom_id(custom_id)
        if parsed is None:
            await interaction.response.send_message(
                "このボタンは使えません。", ephemeral=True)
            return
        if str(interaction.user.id) != parsed["author_id"]:
            await interaction.response.send_message(
                "作成者だけが操作できます。", ephemeral=True)
            return
        payload = kyote_decision_payload(
            unit_id=parsed["unit_id"],
            decision=parsed["decision"],
            author_id=parsed["author_id"],
            channel_id=parsed["channel_id"],
            author=interaction.user.display_name)
        try:
            accepted = await self.enqueue_kyote_decision(interaction, payload)
        except Exception:
            LOGGER.exception("kyoteボタンの受け付けに失敗しました")
            accepted = False
        if not accepted:
            await interaction.response.send_message(
                "受け付けに失敗しました。もう一度お試しください。", ephemeral=True)
            return
        await interaction.response.send_message(
            KYOTE_DECISION_ACKS[parsed["decision"]], ephemeral=True)

    async def _on_approval_interaction(self, interaction: discord.Interaction,
                                       custom_id) -> None:
        """承認ボタン（approval:...）を受け付ける。

        管理者本人だけが操作できる。決定を先にリレーキューへ入れてから
        元のメッセージを編集してボタンを無効化するので、編集に失敗しても
        決定は失われない（その場合は ephemeral で受け付けを伝える）。
        """
        parsed = parse_approval_button_custom_id(custom_id)
        if parsed is None:
            await interaction.response.send_message(
                "このボタンは使えません。", ephemeral=True)
            return
        if str(interaction.user.id) != APPROVAL_ADMIN_ID:
            await interaction.response.send_message(
                "管理者だけが操作できます。", ephemeral=True)
            return
        message = getattr(interaction, "message", None)
        channel_id = getattr(interaction, "channel_id", None)
        if not channel_id and message is not None:
            channel = getattr(message, "channel", None)
            channel_id = getattr(channel, "id", None)
        payload = approval_decision_payload(
            request_id=parsed["request_id"],
            decision=parsed["decision"],
            approver_id=interaction.user.id,
            message_id=getattr(message, "id", None),
            channel_id=channel_id)
        try:
            accepted = await self.enqueue_approval_decision(interaction, payload)
        except Exception:
            LOGGER.exception("承認ボタンの受け付けに失敗しました")
            await interaction.response.send_message(
                "受け付けに失敗しました。もう一度お試しください。", ephemeral=True)
            return
        if not accepted:
            await interaction.response.send_message(
                "すでに決定済みです。", ephemeral=True)
            return
        if message is not None:
            try:
                await interaction.response.edit_message(
                    content=approval_result_content(
                        getattr(message, "content", "") or "",
                        parsed["decision"]),
                    view=approval_disabled_view(message, parsed["request_id"]))
                return
            except Exception:
                LOGGER.exception("承認メッセージの編集に失敗しました")
        try:
            await interaction.response.send_message(
                APPROVAL_DECISION_ACKS[parsed["decision"]], ephemeral=True)
        except Exception:
            LOGGER.exception("承認ボタンの受け付け通知に失敗しました")

    async def _send_quiz_answer_dm(self, member, quiz: dict, choice: str,
                                   correct: bool) -> None:
        """初回回答者へ答え・スクリプト・解説（dm_text）をDMする。

        dm_text が無い登録では何もしない。DMが閉じている等で送れなくても
        判定・好感度には影響させず、ログだけ残す。
        """
        dm_text = str(quiz.get("dm_text") or "").strip()
        if not dm_text:
            return
        result = "⭕ 正解！" if correct else "❌ 不正解。"
        header = (f"{quiz.get('question_id')} {result} "
                  f"あなたの回答: {choice} / 正解: {quiz.get('correct_label')}")
        try:
            for chunk in quiz_dm_chunks(f"{header}\n\n{dm_text}"):
                await member.send(content=chunk)
        except discord.HTTPException:
            LOGGER.exception("リスニングクイズの回答DM送信に失敗しました")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not self.enabled or payload.guild_id is None:
            return
        if self.bot.user is not None and payload.user_id == self.bot.user.id:
            return
        quiz = self.quiz_store.get(str(payload.message_id))
        if quiz is None or self.quiz_store.is_expired(quiz):
            return
        if str(payload.channel_id) != str(quiz.get("channel_id")):
            return
        if str(payload.guild_id) != str(quiz.get("guild_id")):
            return
        choice = quiz_choice_from_emoji(str(payload.emoji), list(quiz.get("choices", [])))
        if choice is None:
            return
        async with self._quiz_lock:
            if self.quiz_store.has_answered(str(payload.message_id), str(payload.user_id)):
                await self._remove_quiz_reaction(payload)
                return
            guild = self.bot.get_guild(payload.guild_id)
            if guild is None:
                try:
                    guild = await self.bot.fetch_guild(payload.guild_id)
                except discord.HTTPException:
                    return
            member = payload.member or guild.get_member(payload.user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(payload.user_id)
                except discord.HTTPException:
                    return
            if getattr(member, "bot", False):
                return
            has_role = any(str(role.id) == str(quiz.get("role_id"))
                           for role in getattr(member, "roles", []))
            correct = choice == str(quiz.get("correct_label"))
            delta = quiz_delta(has_role, correct, quiz, payload.user_id)
            affinity = self.bot.get_cog("Affinity")
            if affinity is None:
                LOGGER.warning("リスニングクイズの好感度Cogが見つかりません")
                return
            now = datetime.now(JST)
            note = json.dumps({
                "question_id": quiz.get("question_id"),
                "choice": choice,
                "correct": correct,
                "has_role": has_role,
            }, ensure_ascii=False)
            applied = affinity._add(
                payload.user_id, delta, "quiz", now,
                ref_id=int(payload.message_id), note=note, capped=False)
            if applied == 0:
                return
            if not self.quiz_store.record_answer(
                    str(payload.message_id), str(payload.user_id), choice, correct, applied):
                return
            result = "⭕ 正解！" if correct else "❌ 不正解。"
            text = (f"<@{payload.user_id}> {result} "
                    f"{quiz.get('question_id')}の好感度 {applied:+d}pt")
            try:
                channel = self.bot.get_channel(payload.channel_id)
                if channel is None:
                    channel = await self.bot.fetch_channel(payload.channel_id)
                message = await channel.fetch_message(payload.message_id)
                await message.reply(
                    content=text,
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, users=True, roles=False, replied_user=False))
            except discord.HTTPException:
                LOGGER.exception("リスニングクイズの結果投稿に失敗しました")
            await self._send_quiz_answer_dm(member, quiz, choice, correct)
            await self._remove_quiz_reaction(payload)


    # ---------- 共テオリジナル問題 ----------

    kyote = app_commands.Group(
        name="kyote", description="共通テスト英語リスニングのオリジナル問題", guild_only=True)

    @kyote.command(
        name="create",
        description="大まかなシナリオから共テ仕様のオリジナル問題を作成します")
    @app_commands.describe(
        scenario="大まかなシナリオ（1000文字まで）",
        section="大問（任意）",
        difficulty="難易度（任意）",
        image="図やグラフを使う問題にするか（任意）",
        daily_pool="毎日配信の候補に入れるか（任意・既定は入れる）",
        wpm="読み上げ速度wpm（任意・80〜300。既定は標準150）",
        image_file="問題と一緒に配信する画像1枚（任意・png/jpg/webp/gif、8MBまで）",
        audio1="音源1（任意・<BGM:1> / <Music:1> で参照）",
        audio2="音源2（任意・<BGM:2> / <Music:2> で参照）",
        audio3="音源3（任意・<BGM:3> / <Music:3> で参照）")
    @app_commands.choices(
        section=[app_commands.Choice(name=name, value=name) for name in KYOTE_SECTIONS],
        difficulty=[app_commands.Choice(name=name, value=name) for name in KYOTE_DIFFICULTIES])
    async def kyote_create(self, interaction: discord.Interaction,
                           scenario: app_commands.Range[str, 1, KYOTE_MAX_SCENARIO_CHARS],
                           section: str | None = None,
                           difficulty: str | None = None,
                           image: bool = False,
                           daily_pool: bool = True,
                           wpm: app_commands.Range[int, 80, 300] | None = None,
                           image_file: discord.Attachment | None = None,
                           audio1: discord.Attachment | None = None,
                           audio2: discord.Attachment | None = None,
                           audio3: discord.Attachment | None = None):
        if not self.enabled:
            await interaction.response.send_message(
                "連携は現在無効です。", ephemeral=True)
            return
        scenario = (scenario or "").strip()
        if not scenario:
            await interaction.response.send_message(
                "シナリオが空です。", ephemeral=True)
            return
        image_attachment = None
        if image_file is not None:
            try:
                image_attachment = kyote_image_attachment_payload(
                    filename=image_file.filename,
                    url=image_file.url,
                    size=image_file.size,
                    content_type=image_file.content_type)
            except ValueError as error:
                message = ("画像ファイルが大きすぎます（8MBまで）。"
                           if str(error) == "image file too large"
                           else "画像は png / jpg / webp / gif で送ってください。")
                await interaction.response.send_message(message, ephemeral=True)
                return
        attachments = []
        try:
            for attachment in (audio1, audio2, audio3):
                if attachment is None:
                    continue
                attachments.append(kyote_attachment_payload(
                    len(attachments) + 1,
                    filename=attachment.filename,
                    url=attachment.url,
                    size=attachment.size,
                    content_type=attachment.content_type))
        except ValueError as error:
            message = ("音源ファイルが大きすぎます（8MBまで）。"
                       if str(error) == "audio file too large"
                       else "音源は mp3 / wav / ogg / opus / m4a で送ってください。")
            await interaction.response.send_message(message, ephemeral=True)
            return
        await interaction.response.defer()
        ack = await interaction.followup.send("🎧 共テオリジナル問題を作成しています…")
        payload = kyote_create_payload(
            scenario=scenario,
            section=section,
            difficulty=difficulty,
            image=image,
            daily_pool=daily_pool,
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            author_id=interaction.user.id,
            author=interaction.user.display_name,
            created_at=datetime.now(JST).isoformat(),
            attachments=attachments,
            wpm=wpm,
            image_attachment=image_attachment)
        if not await self.enqueue_kyote_create(ack, payload):
            await ack.edit(content="受け付けに失敗しました。少し待ってからもう一度試してください。")

    # ---------- 読み上げ（TTS） ----------

    @app_commands.command(
        name="tts",
        description="文章を音声ファイルに変換して投稿します（VOICEVOX・生成は少し時間がかかります）")
    @app_commands.describe(text="読み上げる文章（200文字まで）",
                           style="声のスタイル番号（任意。既定は 10=雨晴はう ノーマル）")
    async def tts(self, interaction: discord.Interaction, text: str,
                  style: int = TTS_DEFAULT_STYLE_ID):
        if not self.tts_enabled:
            await interaction.response.send_message(
                "読み上げは現在無効です。", ephemeral=True)
            return
        text = (text or "").strip()
        if not text:
            await interaction.response.send_message(
                "文章が空です。", ephemeral=True)
            return
        if len(text) > TTS_MAX_TEXT_CHARS:
            await interaction.response.send_message(
                f"文章が長すぎます（{TTS_MAX_TEXT_CHARS}文字まで）。", ephemeral=True)
            return
        if not 0 <= style <= TTS_MAX_STYLE_ID:
            await interaction.response.send_message(
                "スタイル番号が範囲外です。", ephemeral=True)
            return
        available = self.tts_models.reported_styles()
        if available is None:
            available = list(TTS_FALLBACK_STYLE_IDS)
        if style not in available:
            await interaction.response.send_message(
                f"その声は現在使えません（使えるスタイル: {', '.join(str(s) for s in available)}）。",
                ephemeral=True)
            return
        await interaction.response.defer()
        ack = await interaction.followup.send("🔊 読み上げを生成しています…")
        await self.tts_queue.enqueue({
            "job_id": str(interaction.id),
            "guild_id": str(interaction.guild_id or ""),
            "channel_id": str(interaction.channel_id or ""),
            "message_id": str(ack.id),
            "author_id": str(interaction.user.id),
            "author": interaction.user.display_name,
            "text": text,
            "style_id": int(style),
            "created_at": datetime.now(JST).isoformat(),
        })

    @tasks.loop(seconds=60)
    async def _tts_stale_loop(self):
        await self.tts_service.expire_stale()

    async def _post_audio(self, item: dict, filename: str, data: bytes) -> str:
        channel = self.bot.get_channel(int(item["channel_id"]))
        if channel is None:
            channel = await self.bot.fetch_channel(int(item["channel_id"]))
        file = discord.File(io.BytesIO(data), filename=filename)
        target_id = item.get("message_id")
        if target_id:
            try:
                target = await channel.fetch_message(int(target_id))
                sent = await target.reply(file=file)
                return str(sent.id)
            except (discord.HTTPException, ValueError):
                pass  # 返信先が消えている場合は通常投稿に切り替える
        sent = await channel.send(file=file)
        return str(sent.id)

    async def _post_notice(self, item: dict, text: str):
        channel = self.bot.get_channel(int(item["channel_id"]))
        if channel is None:
            channel = await self.bot.fetch_channel(int(item["channel_id"]))
        target_id = item.get("message_id")
        if target_id:
            try:
                target = await channel.fetch_message(int(target_id))
                await target.reply(content=text)
                return
            except (discord.HTTPException, ValueError):
                pass
        await channel.send(text)

    # ---------- TTS HTTPハンドラ ----------

    def _tts_authorized(self, request: web.Request) -> bool:
        return key_matches(request.headers.get("X-Tts-Key"), self.tts_key)

    async def _handle_tts_flag(self, request: web.Request) -> web.Response:
        now = time.monotonic()
        ip = request.remote or "?"
        hits = [t for t in self._tts_flag_hits.get(ip, []) if now - t < 60]
        if len(hits) >= FLAG_RATE_LIMIT:
            return web.json_response({"error": "rate limited"}, status=429)
        hits.append(now)
        self._tts_flag_hits[ip] = hits
        cached_at, value = self._tts_flag_cache
        if now - cached_at >= FLAG_CACHE_SECONDS:
            value = self.tts_queue.has_pending()
            self._tts_flag_cache = (now, value)
        return web.json_response({"pending": value})

    async def _handle_tts_queue(self, request: web.Request) -> web.Response:
        if not self._tts_authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            limit = int(request.query.get("limit", TTS_MAX_QUEUE_LIMIT))
        except ValueError:
            limit = TTS_MAX_QUEUE_LIMIT
        return web.json_response(await self.tts_service.fetch_queue(limit))

    async def _handle_tts_audio(self, request: web.Request) -> web.Response:
        if not self._tts_authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        job_id = None
        filename = None
        data = b""
        try:
            reader = await request.multipart()
            async for part in reader:
                if part.name == "job_id":
                    job_id = await part.text()
                elif part.name == "file":
                    filename = part.filename
                    chunks = []
                    size = 0
                    while True:
                        chunk = await part.read_chunk(64 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > TTS_MAX_AUDIO_BYTES:
                            return web.json_response(
                                {"error": "audio too large"}, status=413)
                        chunks.append(chunk)
                    data = b"".join(chunks)
        except Exception:
            return web.json_response({"error": "invalid multipart"}, status=400)
        if not job_id:
            return web.json_response({"error": "job_id is required"}, status=400)
        status, payload = await self.tts_service.deliver_audio(
            job_id, filename, data)
        return web.json_response(payload, status=status)

    async def _handle_tts_fail(self, request: web.Request) -> web.Response:
        if not self._tts_authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None or not body.get("job_id"):
            return web.json_response({"error": "job_id is required"}, status=400)
        status, payload = await self.tts_service.fail(
            body["job_id"], str(body.get("reason") or ""))
        return web.json_response(payload, status=status)

    async def _post_tts_ack(self, channel_id: str, event_id: str) -> str:
        channel = self.bot.get_channel(int(channel_id))
        if channel is None:
            channel = await self.bot.fetch_channel(int(channel_id))
        try:
            target = await channel.fetch_message(int(event_id))
            sent = await target.reply(content="🔊 読み上げを生成しています…")
        except (discord.HTTPException, ValueError, AttributeError):
            sent = await channel.send("🔊 読み上げを生成しています…")
        return str(sent.id)

    async def _handle_tts_enqueue(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if not self.tts_enabled:
            return web.json_response({"error": "tts disabled"}, status=503)
        body = await self._json_body(request)
        if body is None:
            return web.json_response({"error": "invalid json"}, status=400)
        event_id = str(body.get("event_id") or "")
        channel_id = str(body.get("channel_id") or "")
        if not event_id.isdigit() or not channel_id.isdigit():
            return web.json_response(
                {"error": "event_id and channel_id are required"}, status=400)
        existing = await self.tts_queue.get(event_id)
        if existing is not None:
            return web.json_response({
                "ok": True,
                "job_id": event_id,
                "message_id": str(existing.get("message_id") or ""),
                "duplicate": True,
            })
        text = str(body.get("text") or "").strip()
        if not text:
            return web.json_response({"error": "text is required"}, status=400)
        if len(text) > TTS_MAX_TEXT_CHARS:
            return web.json_response(
                {"error": f"text too long (max {TTS_MAX_TEXT_CHARS})"},
                status=400)
        raw_style = body.get("style_id", TTS_DEFAULT_STYLE_ID)
        if isinstance(raw_style, bool):
            return web.json_response({"error": "invalid style_id"}, status=400)
        try:
            style = int(raw_style)
        except (TypeError, ValueError):
            return web.json_response({"error": "invalid style_id"}, status=400)
        if not 0 <= style <= TTS_MAX_STYLE_ID:
            return web.json_response({"error": "invalid style_id"}, status=400)
        available = self.tts_models.reported_styles()
        if available is None:
            available = list(TTS_FALLBACK_STYLE_IDS)
        if style not in available:
            return web.json_response({
                "error": "style unavailable",
                "styles": available,
            }, status=400)
        try:
            ack_id = await self._post_tts_ack(channel_id, event_id)
        except Exception:
            LOGGER.exception("読み上げ生成中メッセージの投稿に失敗しました")
            ack_id = event_id
        await self.tts_queue.enqueue({
            "job_id": event_id,
            "guild_id": str(body.get("guild_id") or ""),
            "channel_id": channel_id,
            "message_id": ack_id,
            "author_id": str(body.get("author_id") or ""),
            "author": str(body.get("author") or ""),
            "text": text,
            "style_id": style,
            "created_at": datetime.now(JST).isoformat(),
        })
        return web.json_response(
            {"ok": True, "job_id": event_id, "message_id": ack_id})

    # ---------- TTSモデル管理ハンドラ ----------

    async def _handle_tts_models_get(self, request: web.Request) -> web.Response:
        if not (self._authorized(request) or self._tts_authorized(request)):
            return web.json_response({"error": "unauthorized"}, status=401)
        return web.json_response(self.tts_models.snapshot())

    async def _handle_tts_models_desired(self, request: web.Request) -> web.Response:
        # desired の設定は連携先Claude（RELAY_KEY）のみ
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None:
            return web.json_response({"error": "invalid body"}, status=400)
        models = valid_model_names(body.get("models"))
        if models is None:
            return web.json_response({"error": "invalid models"}, status=400)
        return web.json_response({"desired": self.tts_models.set_desired(models)})

    async def _handle_tts_models_report(self, request: web.Request) -> web.Response:
        # 状態報告は生成デーモン（TTS_KEY）のみ
        if not self._tts_authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        body = await self._json_body(request)
        if body is None:
            return web.json_response({"error": "invalid body"}, status=400)
        installed = valid_model_names(body.get("installed"))
        styles = body.get("styles")
        if installed is None or not isinstance(styles, list):
            return web.json_response({"error": "invalid report"}, status=400)
        try:
            reported = self.tts_models.set_reported(
                installed, styles, str(body.get("error") or ""))
        except (TypeError, ValueError):
            return web.json_response({"error": "invalid report"}, status=400)
        return web.json_response({"reported": reported})


async def setup(bot: commands.Bot):
    await bot.add_cog(RelayBridge(bot))
