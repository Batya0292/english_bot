from __future__ import annotations

import asyncio
import difflib
import hashlib
import html
import logging
import os
import random
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import aiosqlite
from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    ErrorEvent,
    FSInputFile,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiohttp import web
from dotenv import load_dotenv
from gtts import gTTS

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("english10k")

# ───────────────────────────── CONFIG ─────────────────────────────
BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "292912725"))
DB_PATH = os.getenv("DB_PATH", "words.db")
TZ = ZoneInfo(os.getenv("TZ_NAME", "Asia/Tashkent"))
AUDIO_DIR = Path("audio_cache")
AUDIO_DIR.mkdir(exist_ok=True)

DAILY_LIMIT = 20
SRS_INTERVALS = (1, 3, 7, 14, 30)

POINTS_NEW = 10
POINTS_REVIEW = 15
POINTS_QUIZ = 15
POINTS_SPELL = 20
POINTS_SPELL_CLOSE = 5
GOAL_BONUS = 50

BTN_LEARN = "📘 O‘rganish"
BTN_DONE = "✅ Yodladim"
BTN_TOGGLE = "🙈/👁 Tarjima"
BTN_VOICE = "🔊 Ovoz"
BTN_REVIEW = "🔁 Takror (3k)"
BTN_VERBS = "⚡ Fe’llar"
BTN_QUIZ = "🎯 Mini-test"
BTN_SPELL = "✍️ Spelling"
BTN_PROFILE = "📊 Profil"
BTN_NEXT_DAY = "⏭ Keyingi kun"
BTN_FEEDBACK = "💬 Taklif/Shikoyat"

MENU_BUTTONS = {
    BTN_LEARN,
    BTN_DONE,
    BTN_TOGGLE,
    BTN_VOICE,
    BTN_REVIEW,
    "🔁 Takror",
    BTN_VERBS,
    BTN_QUIZ,
    BTN_SPELL,
    BTN_PROFILE,
    BTN_NEXT_DAY,
    BTN_FEEDBACK,
}

LAST_VOICE_MSG: dict[int, int] = {}


class StudyStates(StatesGroup):
    waiting_spelling = State()
    waiting_quiz_ans = State()
    waiting_feedback = State()


def esc(value) -> str:
    return html.escape(str(value), quote=False)


def now_date() -> date:
    return datetime.now(TZ).date()


def today_str() -> str:
    return now_date().isoformat()


def yesterday_str() -> str:
    return (now_date() - timedelta(days=1)).isoformat()


# ───────────────────────────── DATABASE ─────────────────────────────
_db: aiosqlite.Connection | None = None
_write_lock = asyncio.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    en TEXT NOT NULL, ipa TEXT NOT NULL, uz TEXT NOT NULL, example TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS verbs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    v1 TEXT NOT NULL, v2 TEXT NOT NULL, v3 TEXT NOT NULL,
    uz TEXT NOT NULL, example TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_progress (
    user_id INTEGER NOT NULL,
    word_id INTEGER NOT NULL,
    learned_day INTEGER NOT NULL,
    box INTEGER NOT NULL DEFAULT 0,
    due_day INTEGER,
    PRIMARY KEY (user_id, word_id)
);
CREATE TABLE IF NOT EXISTS user_stats (
    user_id INTEGER PRIMARY KEY,
    current_day INTEGER DEFAULT 1,
    learned_today INTEGER DEFAULT 0,
    streak INTEGER DEFAULT 0,
    points INTEGER DEFAULT 0,
    last_active_date TEXT,
    last_goal_date TEXT
);
CREATE TABLE IF NOT EXISTS user_session (
    user_id INTEGER PRIMARY KEY,
    word_id INTEGER,
    is_review INTEGER DEFAULT 0,
    hide_meaning INTEGER DEFAULT 0,
    verb_id INTEGER,
    last_kind TEXT
);
CREATE TABLE IF NOT EXISTS audio_cache (
    key TEXT PRIMARY KEY,
    file_id TEXT NOT NULL
);
"""


async def _columns(table: str) -> set[str]:
    async with _db.execute(f"PRAGMA table_info({table})") as cur:
        return {r["name"] for r in await cur.fetchall()}


async def _migrate() -> None:
    cols = await _columns("user_progress")
    if "box" not in cols:
        await _db.execute("ALTER TABLE user_progress ADD COLUMN box INTEGER NOT NULL DEFAULT 0")
        await _db.execute("ALTER TABLE user_progress ADD COLUMN due_day INTEGER")
        if "review_3d_done" in cols:
            await _db.execute(
                "UPDATE user_progress SET box = 2, due_day = learned_day + ? WHERE review_3d_done = 1",
                (SRS_INTERVALS[2],),
            )
            await _db.execute(
                "UPDATE user_progress SET box = 1, due_day = learned_day + ? WHERE review_3d_done = 0",
                (SRS_INTERVALS[1],),
            )
    stat_cols = await _columns("user_stats")
    for col in ("last_active_date", "last_goal_date"):
        if col not in stat_cols:
            await _db.execute(f"ALTER TABLE user_stats ADD COLUMN {col} TEXT")
    await _db.execute(
        "CREATE INDEX IF NOT EXISTS idx_progress_due ON user_progress(user_id, due_day)"
    )


async def init_db() -> None:
    global _db
    _db = await aiosqlite.connect(DB_PATH)
    _db.row_factory = sqlite3.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA synchronous=NORMAL")
    await _db.executescript(SCHEMA)
    await _migrate()
    await _db.commit()


async def close_db() -> None:
    if _db is not None:
        await _db.close()


async def q_one(sql: str, params: tuple = ()):
    async with _db.execute(sql, params) as cur:
        return await cur.fetchone()


async def q_all(sql: str, params: tuple = ()):
    async with _db.execute(sql, params) as cur:
        return await cur.fetchall()


async def run(sql: str, params: tuple = ()) -> int:
    async with _write_lock:
        cur = await _db.execute(sql, params)
        await _db.commit()
        return cur.rowcount


# ───────────────────────────── USER / STATS ─────────────────────────────
_touched: dict[int, str] = {}


async def touch_user(uid: int) -> None:
    t = today_str()
    if _touched.get(uid) == t:
        return
    async with _write_lock:
        await _db.execute(
            "INSERT OR IGNORE INTO user_stats (user_id, last_active_date) VALUES (?, ?)",
            (uid, t),
        )
        row = await q_one("SELECT last_active_date FROM user_stats WHERE user_id = ?", (uid,))
        last = row["last_active_date"]
        if last is None:
            await _db.execute(
                "UPDATE user_stats SET last_active_date = ? WHERE user_id = ?", (t, uid)
            )
        elif last != t:
            await _db.execute(
                """UPDATE user_stats
                   SET current_day = current_day + 1, learned_today = 0, last_active_date = ?
                   WHERE user_id = ?""",
                (t, uid),
            )
        await _db.commit()
    _touched[uid] = t


async def _stats_row(uid: int):
    return await q_one(
        """SELECT current_day, learned_today, streak, points, last_goal_date
           FROM user_stats WHERE user_id = ?""",
        (uid,),
    )


async def get_stats(uid: int) -> dict:
    row = await _stats_row(uid)
    if row is None:
        await touch_user(uid)
        row = await _stats_row(uid)
    streak_alive = row["last_goal_date"] in (today_str(), yesterday_str())
    return {
        "current_day": row["current_day"],
        "learned_today": row["learned_today"],
        "streak": row["streak"] if streak_alive else 0,
        "points": row["points"],
    }


async def add_points(uid: int, delta: int) -> None:
    await run("UPDATE user_stats SET points = points + ? WHERE user_id = ?", (delta, uid))


# ───────────────────────────── WORDS / SRS ─────────────────────────────
async def get_next_new_word(uid: int, stats: dict | None = None):
    stats = stats or await get_stats(uid)
    if stats["learned_today"] >= DAILY_LIMIT:
        return None
    return await q_one(
        """SELECT w.id, w.en, w.ipa, w.uz, w.example
           FROM words w
           WHERE NOT EXISTS (
               SELECT 1 FROM user_progress p WHERE p.user_id = ? AND p.word_id = w.id
           )
           ORDER BY w.id LIMIT 1""",
        (uid,),
    )


_DUE = """FROM user_progress up JOIN words w ON w.id = up.word_id
          WHERE up.user_id = ? AND up.due_day IS NOT NULL AND up.due_day <= ?"""


async def get_next_review(uid: int, day: int):
    return await q_one(
        f"SELECT w.id, w.en, w.ipa, w.uz, w.example {_DUE} ORDER BY up.due_day, up.box, w.id LIMIT 1",
        (uid, day),
    )


async def count_due(uid: int, day: int) -> int:
    row = await q_one(f"SELECT COUNT(*) AS c {_DUE}", (uid, day))
    return row["c"]


async def complete_new_word(uid: int, word_id: int) -> dict:
    async with _write_lock:
        s = await _stats_row(uid)
        cur = await _db.execute(
            """INSERT OR IGNORE INTO user_progress (user_id, word_id, learned_day, box, due_day)
               VALUES (?, ?, ?, 0, ?)""",
            (uid, word_id, s["current_day"], s["current_day"] + SRS_INTERVALS[0]),
        )
        if cur.rowcount == 0:
            await _db.commit()
            return {"awarded": False}

        learned = s["learned_today"] + 1
        points = POINTS_NEW
        streak = s["streak"]
        goal = learned >= DAILY_LIMIT and s["last_goal_date"] != today_str()
        if goal:
            streak = s["streak"] + 1 if s["last_goal_date"] == yesterday_str() else 1
            points += GOAL_BONUS
        await _db.execute(
            """UPDATE user_stats
               SET learned_today = ?, points = points + ?, streak = ?,
                   last_goal_date = COALESCE(?, last_goal_date)
               WHERE user_id = ?""",
            (learned, points, streak, today_str() if goal else None, uid),
        )
        await _db.commit()
        return {"awarded": True, "goal": goal, "streak": streak}


async def complete_review(uid: int, word_id: int, remembered: bool = True) -> bool:
    async with _write_lock:
        s = await _stats_row(uid)
        day = s["current_day"]
        row = await q_one(
            """SELECT box FROM user_progress
               WHERE user_id = ? AND word_id = ? AND due_day IS NOT NULL AND due_day <= ?""",
            (uid, word_id, day),
        )
        if row is None:
            return False
        if remembered:
            box = row["box"] + 1
            due = day + SRS_INTERVALS[box] if box < len(SRS_INTERVALS) else None
            pts = POINTS_REVIEW
        else:
            box, due, pts = 0, day + 1, 0
        await _db.execute(
            "UPDATE user_progress SET box = ?, due_day = ? WHERE user_id = ? AND word_id = ?",
            (box, due, uid, word_id),
        )
        if pts:
            await _db.execute("UPDATE user_stats SET points = points + ? WHERE user_id = ?", (pts, uid))
        await _db.commit()
        return True


async def penalize_word(uid: int, word_id: int) -> None:
    async with _write_lock:
        s = await _stats_row(uid)
        await _db.execute(
            "UPDATE user_progress SET box = 0, due_day = ? WHERE user_id = ? AND word_id = ?",
            (s["current_day"] + 1, uid, word_id),
        )
        await _db.commit()


async def pick_practice_word(uid: int, columns: str = "w.id, w.en, w.uz"):
    row = None
    if random.random() < 0.7:
        row = await q_one(
            f"""SELECT {columns} FROM user_progress p JOIN words w ON w.id = p.word_id
                WHERE p.user_id = ? ORDER BY RANDOM() LIMIT 1""",
            (uid,),
        )
    if row is None:
        row = await q_one(f"SELECT {columns} FROM words w ORDER BY RANDOM() LIMIT 1")
    return row


# ───────────────────────────── SESSION ─────────────────────────────
_SESSION_FIELDS = {"word_id", "is_review", "hide_meaning", "verb_id", "last_kind"}


async def get_session(uid: int) -> dict:
    row = await q_one(
        "SELECT word_id, is_review, hide_meaning, verb_id, last_kind FROM user_session WHERE user_id = ?",
        (uid,),
    )
    if row:
        return dict(row)
    return {"word_id": None, "is_review": 0, "hide_meaning": 0, "verb_id": None, "last_kind": None}


async def save_session(uid: int, **fields) -> None:
    assert fields and set(fields) <= _SESSION_FIELDS
    sets = ", ".join(f"{k} = ?" for k in fields)
    async with _write_lock:
        await _db.execute("INSERT OR IGNORE INTO user_session (user_id) VALUES (?)", (uid,))
        await _db.execute(f"UPDATE user_session SET {sets} WHERE user_id = ?", (*fields.values(), uid))
        await _db.commit()


# ───────────────────────────── AUDIO ─────────────────────────────
def audio_key(prefix: str, text: str) -> str:
    digest = hashlib.md5(text.strip().lower().encode("utf-8")).hexdigest()[:8]
    return f"{prefix}_{digest}"


def generate_audio(key: str, text: str) -> Path:
    path = AUDIO_DIR / f"{key}.mp3"
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        gTTS(text=text, lang="en").save(str(tmp))
        tmp.replace(path)
    return path


async def clear_last_voice(bot: Bot, chat_id: int) -> None:
    msg_id = LAST_VOICE_MSG.pop(chat_id, None)
    if msg_id:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
        except Exception:
            pass


async def send_voice_for_user(bot: Bot, chat_id: int, kind: str, item_id: int) -> bool:
    if kind == "v":
        row = await q_one("SELECT v1, v2, v3 FROM verbs WHERE id = ?", (item_id,))
        if not row:
            return False
        spoken = f"{row['v1']}. {row['v2']}. {row['v3']}."
        caption = f"🔊 {esc(row['v1'])} → {esc(row['v2'])} → {esc(row['v3'])}"
        prefix = f"verb_{item_id}"
    else:
        row = await q_one("SELECT en FROM words WHERE id = ?", (item_id,))
        if not row:
            return False
        spoken = row["en"]
        caption = f"🔊 {esc(row['en'])}"
        prefix = f"word_{item_id}"

    key = audio_key(prefix, spoken)
    await clear_last_voice(bot, chat_id)
    try:
        await bot.send_chat_action(chat_id, ChatAction.RECORD_VOICE)
        sent = None
        cached = await q_one("SELECT file_id FROM audio_cache WHERE key = ?", (key,))
        if cached:
            try:
                sent = await bot.send_voice(chat_id, cached["file_id"], caption=caption)
            except TelegramBadRequest:
                sent = None
        if sent is None:
            path = await asyncio.to_thread(generate_audio, key, spoken)
            sent = await bot.send_voice(chat_id, FSInputFile(path), caption=caption)
            if sent.voice:
                await run(
                    "INSERT OR REPLACE INTO audio_cache (key, file_id) VALUES (?, ?)",
                    (key, sent.voice.file_id),
                )
    except Exception:
        log.exception("Ovoz yuborishda xato")
        return False
    LAST_VOICE_MSG[chat_id] = sent.message_id
    return True


# ───────────────────────────── KEYBOARDS & RENDER ─────────────────────────────
def main_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_LEARN), KeyboardButton(text=BTN_DONE)],
            [KeyboardButton(text=BTN_TOGGLE), KeyboardButton(text=BTN_VOICE)],
            [KeyboardButton(text=BTN_REVIEW), KeyboardButton(text=BTN_VERBS)],
            [KeyboardButton(text=BTN_QUIZ), KeyboardButton(text=BTN_SPELL)],
            [KeyboardButton(text=BTN_PROFILE), KeyboardButton(text=BTN_NEXT_DAY)],
            [KeyboardButton(text=BTN_FEEDBACK)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Tugmani bosing yoki javob yozing...",
    )


def option_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1"), KeyboardButton(text="2")],
            [KeyboardButton(text="3"), KeyboardButton(text="4")],
            [KeyboardButton(text=BTN_LEARN), KeyboardButton(text=BTN_PROFILE)],
        ],
        resize_keyboard=True,
        input_field_placeholder="1, 2, 3 yoki 4 ni bosing...",
    )


def progress_bar(current: int, total: int = DAILY_LIMIT) -> str:
    filled = max(0, min(current, total))
    blocks = round((filled / total) * 10)
    return "▓" * blocks + "░" * (10 - blocks)


def level_badge(points: int) -> str:
    if points >= 1000:
        return "👑 Master"
    if points >= 400:
        return "🔥 Pro"
    if points >= 150:
        return "⚡ Explorer"
    return "🌱 Starter"


async def build_home_text(uid: int, first_name: str) -> str:
    stats = await get_stats(uid)
    due = await count_due(uid, stats["current_day"])
    return (
        f"✨ <b>English 10K Studio</b> • {level_badge(stats['points'])}\n"
        f"Salom, <b>{esc(first_name)}</b>! Barcha tugmalar pastda:\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 Kun: <b>{stats['current_day']}</b>  |  🔥 Streak: <b>{stats['streak']}</b>  |  ⭐ <b>{stats['points']}</b>\n"
        f"📘 Bugun: <b>{stats['learned_today']}/{DAILY_LIMIT}</b>  <code>{progress_bar(stats['learned_today'])}</code>\n"
        f"🔁 Takror navbatida: <b>{due} ta</b>"
    )


def build_word_text(word, stats: dict, is_review: bool, hidden: bool, due_left: int = 0) -> str:
    if is_review:
        top = f"🔁 <b>TAKROR</b> • <code>#{word['id']}</code>"
        meta = f"📅 Kun <b>{stats['current_day']}</b> • navbatda: <b>{due_left}</b> ta"
    else:
        step = min(stats["learned_today"] + 1, DAILY_LIMIT)
        top = f"📘 <b>FLASHCARD</b> • <code>#{word['id']}</code>"
        meta = f"<code>{progress_bar(stats['learned_today'])}</code> <b>{step}/{DAILY_LIMIT}</b>"

    body = (
        f"🙈 <i>Tarjima yashirilgan — eslab ko‘ring, keyin <b>{BTN_TOGGLE}</b> ni bosing.</i>"
        if hidden
        else f"🇺🇿 <b>{esc(word['uz'])}</b>\n💬 <i>“{esc(word['example'])}”</i>"
    )
    return (
        f"{top}\n{meta}\n━━━━━━━━━━━━━━━━━━━━\n"
        f"🇬🇧 <b>{esc(word['en'])}</b>  <code>{esc(word['ipa'])}</code>\n\n{body}"
    )


def build_verb_text(row) -> str:
    return (
        f"⚡ <b>IRREGULAR VERBS</b> • <code>#{row['id']}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"V1 (Base): <b>{esc(row['v1'])}</b>\n"
        f"V2 (Past): <b>{esc(row['v2'])}</b>\n"
        f"V3 (Participle): <b>{esc(row['v3'])}</b>\n\n"
        f"🇺🇿 <b>{esc(row['uz'])}</b>\n"
        f"💬 <i>“{esc(row['example'])}”</i>"
    )


async def render_card(uid: int) -> str | None:
    sess = await get_session(uid)
    if not sess["word_id"]:
        return None
    word = await q_one("SELECT id, en, ipa, uz, example FROM words WHERE id = ?", (sess["word_id"],))
    if word is None:
        return None
    stats = await get_stats(uid)
    is_review, hidden = bool(sess["is_review"]), bool(sess["hide_meaning"])
    due_left = await count_due(uid, stats["current_day"]) if is_review else 0
    return build_word_text(word, stats, is_review, hidden, due_left)


async def open_new_card(uid: int) -> str | None:
    word = await get_next_new_word(uid)
    if not word:
        await save_session(uid, word_id=None)
        return None
    await save_session(uid, word_id=word["id"], is_review=0, hide_meaning=0, last_kind="w")
    return await render_card(uid)


async def open_review_card(uid: int) -> str | None:
    stats = await get_stats(uid)
    word = await get_next_review(uid, stats["current_day"])
    if not word:
        await save_session(uid, word_id=None)
        return None
    await save_session(uid, word_id=word["id"], is_review=1, hide_meaning=1, last_kind="w")
    return await render_card(uid)


async def goal_done_text(uid: int) -> str:
    stats = await get_stats(uid)
    return (
        f"🏆 <b>Bugungi {DAILY_LIMIT} ta so‘z yakunlandi!</b> ⭐ <b>{stats['points']}</b>\n\n"
        f"Endi <b>{BTN_REVIEW}</b> yoki <b>{BTN_QUIZ}</b> bilan mustahkamlang, "
        f"yoki <b>{BTN_NEXT_DAY}</b> ni bosing."
    )


async def advance(uid: int, remembered: bool = True) -> str:
    sess = await get_session(uid)
    word_id = sess["word_id"]
    if not word_id:
        return f"Avval <b>{BTN_LEARN}</b> yoki <b>{BTN_REVIEW}</b> ni bosing."

    if sess["is_review"]:
        await complete_review(uid, word_id, remembered=remembered)
        card = await open_review_card(uid)
        if card:
            return card
        stats = await get_stats(uid)
        return f"✅ <b>Takrorlash yakunlandi!</b> ⭐ <b>{stats['points']}</b>"

    res = await complete_new_word(uid, word_id)
    prefix = ""
    if res.get("goal"):
        prefix = f"🎉 <b>Kunlik maqsad bajarildi!</b> +{GOAL_BONUS} bonus • 🔥 <b>{res['streak']}</b> kun\n\n"
    card = await open_new_card(uid)
    if card:
        return prefix + card
    return prefix + await goal_done_text(uid)


# ───────────────────────────── MIDDLEWARE ─────────────────────────────
class GuardMiddleware(BaseMiddleware):
    def __init__(self, rate: float = 0.5):
        self._rate = rate
        self._last: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        user = data.get("event_from_user")
        if user is None:
            return await handler(event, data)
        now = time.monotonic()
        if now - self._last.get(user.id, 0.0) < self._rate:
            return None
        self._last[user.id] = now
        if len(self._last) > 20000:
            self._last = {k: v for k, v in self._last.items() if now - v < 60}
        await touch_user(user.id)
        return await handler(event, data)


dp = Dispatcher()
dp.message.middleware(GuardMiddleware())


@dp.errors()
async def on_error(event: ErrorEvent):
    log.exception("Handler xatosi: %s", event.exception)
    return True


# ───────────────────────────── HANDLERS ─────────────────────────────
@dp.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    total_users = (await q_one("SELECT COUNT(*) AS c FROM user_stats"))["c"]
    active_today = (
        await q_one("SELECT COUNT(*) AS c FROM user_stats WHERE last_active_date = ?", (today_str(),))
    )["c"]
    total_learned = (await q_one("SELECT COUNT(*) AS c FROM user_progress"))["c"]
    total_words = (await q_one("SELECT COUNT(*) AS c FROM words"))["c"]
    total_verbs = (await q_one("SELECT COUNT(*) AS c FROM verbs"))["c"]
    top = await q_all(
        """SELECT s.user_id, s.current_day, s.learned_today, s.streak, s.points,
                  COUNT(p.word_id) AS learned_cnt
           FROM user_stats s LEFT JOIN user_progress p ON p.user_id = s.user_id
           GROUP BY s.user_id ORDER BY s.points DESC, learned_cnt DESC LIMIT 15"""
    )
    if not top:
        rows_text = "<i>Hozircha foydalanuvchilar yo‘q.</i>"
    else:
        rows_text = "\n".join(
            f"{i}. <code>{r['user_id']}</code> • ⭐ <b>{r['points']}</b> • 📚 <b>{r['learned_cnt']}</b> "
            f"(bugun: {r['learned_today']}, kun: {r['current_day']}, 🔥{r['streak']})"
            for i, r in enumerate(top, start=1)
        )
    await message.answer(
        f"🛡 <b>ADMIN PANEL</b>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"• Jami foydalanuvchilar: <b>{total_users}</b> (bugun faol: <b>{active_today}</b>)\n"
        f"• Bazada: <b>{total_words}</b> so‘z, <b>{total_verbs}</b> fe’l\n"
        f"• Jami yodlangan so‘zlar: <b>{total_learned}</b>\n\n"
        f"<b>Top foydalanuvchilar:</b>\n{rows_text}",
        reply_markup=main_reply_kb(),
    )


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text = await build_home_text(message.from_user.id, message.from_user.first_name)
    await message.answer(text, reply_markup=main_reply_kb())


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi.", reply_markup=main_reply_kb())


@dp.message(Command("soz"))
@dp.message(F.text == BTN_LEARN)
async def msg_learn(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    card = await open_new_card(message.from_user.id)
    if not card:
        await message.answer(await goal_done_text(message.from_user.id), reply_markup=main_reply_kb())
        return
    await message.answer(card, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_DONE)
async def msg_mark_learned(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text = await advance(message.from_user.id, remembered=True)
    await message.answer(text, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_TOGGLE)
async def msg_toggle_meaning(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    sess = await get_session(uid)
    if not sess["word_id"]:
        await message.answer("Avval so‘z kartasini oching.", reply_markup=main_reply_kb())
        return
    await save_session(uid, hide_meaning=0 if sess["hide_meaning"] else 1)
    card = await render_card(uid)
    if card:
        await message.answer(card, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_VOICE)
async def msg_voice(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    sess = await get_session(uid)
    if sess["last_kind"] == "v" and sess["verb_id"]:
        ok = await send_voice_for_user(message.bot, message.chat.id, "v", sess["verb_id"])
    elif sess["word_id"]:
        ok = await send_voice_for_user(message.bot, message.chat.id, "w", sess["word_id"])
    else:
        await message.answer("Avval so‘z yoki fe’l kartasini oching.", reply_markup=main_reply_kb())
        return
    if not ok:
        await message.answer("Ovoz yaratib bo‘lmadi, birozdan keyin urinib ko‘ring.", reply_markup=main_reply_kb())


@dp.message(F.text.in_({BTN_REVIEW, "🔁 Takror"}))
async def msg_review(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    card = await open_review_card(message.from_user.id)
    if not card:
        await message.answer("✨ <b>Hozircha takror so‘zlari yo‘q.</b>", reply_markup=main_reply_kb())
        return
    await message.answer(card, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_VERBS)
async def msg_verbs(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    sess = await get_session(uid)
    row = None
    if sess["verb_id"]:
        row = await q_one(
            "SELECT id, v1, v2, v3, uz, example FROM verbs WHERE id != ? ORDER BY RANDOM() LIMIT 1",
            (sess["verb_id"],),
        )
    if row is None:
        row = await q_one("SELECT id, v1, v2, v3, uz, example FROM verbs ORDER BY RANDOM() LIMIT 1")
    if not row:
        await message.answer("Fe’llar bazasi bo‘sh.", reply_markup=main_reply_kb())
        return
    await save_session(uid, verb_id=row["id"], last_kind="v")
    await message.answer(build_verb_text(row), reply_markup=main_reply_kb())


@dp.message(Command("test"))
@dp.message(F.text == BTN_QUIZ)
async def msg_quiz(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    target = await pick_practice_word(uid)
    if not target:
        await message.answer("Bazadagi so‘zlar yetarli emas.", reply_markup=main_reply_kb())
        return
    others = await q_all(
        """SELECT id, en, uz FROM words
           WHERE id != ? AND uz != ? AND en != ? ORDER BY RANDOM() LIMIT 3""",
        (target["id"], target["uz"], target["en"]),
    )
    if len(others) < 3:
        await message.answer("Bazadagi so‘zlar yetarli emas.", reply_markup=main_reply_kb())
        return

    uz_to_en = random.random() < 0.4
    options = [target, *others]
    random.shuffle(options)
    correct_index = next(i + 1 for i, opt in enumerate(options) if opt["id"] == target["id"])
    field = "en" if uz_to_en else "uz"
    opts_line = "\n".join(f"<b>{i + 1}.</b> {esc(opt[field])}" for i, opt in enumerate(options))

    await state.set_state(StudyStates.waiting_quiz_ans)
    await state.update_data(
        correct_index=correct_index,
        en=target["en"],
        uz=target["uz"],
        word_id=target["id"],
    )
    prompt = (
        f"🇺🇿 <b>{esc(target['uz'])}</b> — inglizcha so‘zni tanlang (<b>1–4</b>):"
        if uz_to_en
        else f"🇬🇧 <b>{esc(target['en'])}</b> — to‘g‘ri tarjimani tanlang (<b>1–4</b>):"
    )
    await message.answer(
        f"🎯 <b>MINI-TEST</b> • <code>#{target['id']}</code>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"{prompt}\n\n{opts_line}",
        reply_markup=option_reply_kb(),
    )


@dp.message(StudyStates.waiting_quiz_ans)
async def check_quiz_ans(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if raw not in {"1", "2", "3", "4"}:
        await state.clear()
        await message.answer(
            "Test bekor qilindi. Kerakli bo‘lim tugmasini qayta bosing.",
            reply_markup=main_reply_kb(),
        )
        return

    data = await state.get_data()
    await state.clear()
    picked = int(raw)
    correct_index = data.get("correct_index", 1)
    en = data.get("en", "")
    uz = data.get("uz", "")
    word_id = data.get("word_id", 0)
    uid = message.from_user.id

    if picked == correct_index:
        await add_points(uid, POINTS_QUIZ)
        msg = f"✅ <b>To‘g‘ri!</b> <code>#{word_id}</code> • <b>{esc(en)}</b> = <b>{esc(uz)}</b> (+{POINTS_QUIZ} ball)"
    else:
        if word_id:
            await penalize_word(uid, word_id)
        msg = (
            f"❌ <b>Noto‘g‘ri!</b> <code>#{word_id}</code>\n"
            f"🇬🇧 So‘z: <b>{esc(en)}</b>\n"
            f"✅ To‘g‘ri tarjima: <b>{esc(uz)}</b>\n"
            f"<i>So‘z takror navbatiga qaytarildi.</i>"
        )
    await message.answer(msg, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_SPELL)
async def msg_spelling(message: Message, state: FSMContext):
    await clear_last_voice(message.bot, message.chat.id)
    row = await pick_practice_word(message.from_user.id)
    if not row:
        await message.answer("Bazadagi so‘zlar yetarli emas.", reply_markup=main_reply_kb())
        return
    expected = row["en"].strip().lower()
    hint = expected[0] + "".join(" " if c == " " else "•" for c in expected[1:])
    await state.set_state(StudyStates.waiting_spelling)
    await state.update_data(expected=expected, word_id=row["id"])
    await message.answer(
        f"✍️ <b>SPELLING MASHQI</b> • <code>#{row['id']}</code>\n━━━━━━━━━━━━━━━━━━━━\n"
        f"🇺🇿 <b>{esc(row['uz'])}</b>\n"
        f"💡 <code>{esc(hint)}</code> ({len(expected)} belgi)\n\n"
        f"Inglizcha so‘zni yozib yuboring:",
        reply_markup=main_reply_kb(),
    )


@dp.message(StudyStates.waiting_spelling)
async def check_spelling(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Inglizcha so‘zni matn ko‘rinishida yozing (bekor qilish: /cancel).")
        return

    data = await state.get_data()
    await state.clear()
    expected = data.get("expected", "")
    word_id = data.get("word_id", 0)
    uid = message.from_user.id
    ans = " ".join(message.text.strip().lower().split())

    if ans == expected:
        await add_points(uid, POINTS_SPELL)
        msg = f"🎉 <b>Zo‘r!</b> <code>#{word_id}</code> → <b>{esc(expected)}</b> (+{POINTS_SPELL} ball)"
    else:
        close = len(expected) > 3 and difflib.SequenceMatcher(None, ans, expected).ratio() >= 0.8
        if close:
            await add_points(uid, POINTS_SPELL_CLOSE)
            msg = (
                f"🤏 <b>Deyarli!</b> <code>#{word_id}</code>\n"
                f"To‘g‘ri yozilishi: <b>{esc(expected)}</b> (+{POINTS_SPELL_CLOSE} ball)"
            )
        else:
            msg = f"❌ <b>Xato!</b> <code>#{word_id}</code> to‘g‘ri yozilishi: <b>{esc(expected)}</b>"
        if word_id:
            await penalize_word(uid, word_id)

    await message.answer(msg, reply_markup=main_reply_kb())


@dp.message(F.text == BTN_NEXT_DAY)
async def msg_next_day(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    await get_stats(uid)
    await run(
        """UPDATE user_stats
           SET current_day = current_day + 1, learned_today = 0, streak = streak + 1,
               last_active_date = ?
           WHERE user_id = ?""",
        (today_str(), uid),
    )
    text = await build_home_text(uid, message.from_user.first_name)
    await message.answer(f"⏭ <b>Yangi kunga o‘tildi!</b>\n\n{text}", reply_markup=main_reply_kb())


@dp.message(Command("stat"))
@dp.message(F.text == BTN_PROFILE)
async def msg_profile(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    stats = await get_stats(uid)
    prog = await q_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(due_day IS NULL), 0) AS mastered "
        "FROM user_progress WHERE user_id = ?",
        (uid,),
    )
    total_words = (await q_one("SELECT COUNT(*) AS c FROM words"))["c"]
    due = await count_due(uid, stats["current_day"])
    await message.answer(
        f"📊 <b>PROFIL</b> • {level_badge(stats['points'])}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Joriy kun: <b>{stats['current_day']}</b>\n"
        f"• Bugun: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>\n"
        f"• Jami o‘rganilgan: <b>{prog['total']} / {total_words:,}</b>\n"
        f"• To‘liq o‘zlashtirilgan: <b>{prog['mastered']}</b>\n"
        f"• Takror navbatida: <b>{due} ta</b>\n"
        f"• Streak: <b>{stats['streak']} kun</b>\n"
        f"• Ball: <b>{stats['points']}</b>".replace(",", " "),
        reply_markup=main_reply_kb(),
    )


@dp.message(Command("feedback"))
@dp.message(F.text == BTN_FEEDBACK)
async def msg_feedback(message: Message, state: FSMContext):
    await clear_last_voice(message.bot, message.chat.id)
    await state.set_state(StudyStates.waiting_feedback)
    await message.answer(
        "💬 <b>Taklif va shikoyatlar</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "Fikr, taklif yoki xatolik haqida yozib yuboring — xabaringiz adminga yetkaziladi.\n"
        "<i>Bekor qilish uchun /cancel bosing.</i>",
        reply_markup=main_reply_kb(),
    )


@dp.message(StudyStates.waiting_feedback)
async def receive_feedback(message: Message, state: FSMContext):
    if not message.text:
        await message.answer("Iltimos, taklifingizni matn ko‘rinishida yozing (bekor qilish: /cancel).")
        return

    if message.text in MENU_BUTTONS:
        await state.clear()
        await message.answer("Yuborish bekor qilindi. Kerakli bo‘limni qayta bosing.", reply_markup=main_reply_kb())
        return

    await state.clear()
    u = message.from_user
    uname = f"@{u.username}" if u.username else "yo‘q"

    admin_text = (
        f"📩 <b>Yangi taklif / shikoyat</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Ism: <b>{esc(u.first_name)}</b> ({uname})\n"
        f"🆔 ID: <code>{u.id}</code>\n\n"
        f"💬 {esc(message.text)}\n\n"
        f"<i>Javob berish uchun shu xabarga Reply qiling.</i>"
    )

    try:
        await message.bot.send_message(chat_id=ADMIN_ID, text=admin_text)
        await message.answer(
            "✅ <b>Xabaringiz adminga yuborildi!</b> Rahmat.",
            reply_markup=main_reply_kb(),
        )
    except Exception:
        log.exception("Adminga feedback yuborishda xato")
        await message.answer(
            "⚠️ Xabar yuborishda xatolik yuz berdi, birozdan keyin urinib ko‘ring.",
            reply_markup=main_reply_kb(),
        )


@dp.message(F.from_user.id == ADMIN_ID, F.reply_to_message)
async def admin_reply_feedback(message: Message):
    replied = message.reply_to_message.text or ""
    if "🆔 ID:" not in replied or not message.text:
        return

    try:
        target_id_str = replied.split("🆔 ID:")[1].split()[0].strip()
        target_id = int(target_id_str)
        await message.bot.send_message(
            chat_id=target_id,
            text=(
                f"👨‍💻 <b>Admin javobi:</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{esc(message.text)}"
            ),
        )
        await message.answer("✅ Javob foydalanuvchiga yuborildi.")
    except Exception:
        await message.answer("❌ Foydalanuvchiga javob yuborib bo‘lmadi.")


# ───────────────────────────── HEALTH & MAIN ─────────────────────────────
async def _health_handler(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def start_health_server() -> web.AppRunner:
    port = int(os.getenv("PORT", "8080"))
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", port).start()
    return runner


async def main():
    if not BOT_TOKEN:
        raise RuntimeError(".env faylida BOT_TOKEN topilmadi!")
    await init_db()
    runner = await start_health_server()
    bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=["message"])
    finally:
        await runner.cleanup()
        await bot.session.close()
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())