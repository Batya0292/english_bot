import asyncio
import hashlib
import os
import random
import sqlite3
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiohttp import web
from dotenv import load_dotenv
from gtts import gTTS

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = "words.db"
AUDIO_DIR = Path("audio_cache")
AUDIO_DIR.mkdir(exist_ok=True)
DAILY_LIMIT = 20

LAST_VOICE_MSG: dict[int, int] = {}
USER_ACTIVE_WORD: dict[int, dict] = {}
USER_ACTIVE_VERB: dict[int, int] = {}


class StudyStates(StatesGroup):
    waiting_spelling = State()


def get_conn():
    return sqlite3.connect(DB_PATH)


def init_tables():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            en TEXT NOT NULL,
            ipa TEXT NOT NULL,
            uz TEXT NOT NULL,
            example TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS verbs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            v1 TEXT NOT NULL,
            v2 TEXT NOT NULL,
            v3 TEXT NOT NULL,
            uz TEXT NOT NULL,
            example TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_progress (
            user_id INTEGER NOT NULL,
            word_id INTEGER NOT NULL,
            learned_day INTEGER NOT NULL,
            review_3d_done INTEGER DEFAULT 0,
            PRIMARY KEY (user_id, word_id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_stats (
            user_id INTEGER PRIMARY KEY,
            current_day INTEGER DEFAULT 1,
            learned_today INTEGER DEFAULT 0,
            streak INTEGER DEFAULT 0,
            points INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


def get_stats(user_id: int) -> dict:
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO user_stats (user_id) VALUES (?)", (user_id,))
    cur.execute(
        "SELECT current_day, learned_today, streak, points FROM user_stats WHERE user_id = ?",
        (user_id,),
    )
    row = cur.fetchone()
    conn.commit()
    conn.close()
    return {
        "current_day": row[0],
        "learned_today": row[1],
        "streak": row[2],
        "points": row[3],
    }


def get_next_new_word(user_id: int):
    stats = get_stats(user_id)
    if stats["learned_today"] >= DAILY_LIMIT:
        return None
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT w.id, w.en, w.ipa, w.uz, w.example
        FROM words w
        WHERE w.id NOT IN (SELECT word_id FROM user_progress WHERE user_id = ?)
        ORDER BY w.id ASC
        LIMIT 1
        """,
        (user_id,),
    )
    row = cur.fetchone()
    conn.close()
    return row


def get_review_words(user_id: int):
    stats = get_stats(user_id)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT w.id, w.en, w.ipa, w.uz, w.example, up.learned_day
        FROM user_progress up
        JOIN words w ON w.id = up.word_id
        WHERE up.user_id = ?
          AND up.review_3d_done = 0
          AND (? - up.learned_day) >= 3
        ORDER BY up.learned_day ASC, w.id ASC
        """,
        (user_id, stats["current_day"]),
    )
    rows = cur.fetchall()
    conn.close()
    return rows


def complete_new_word(user_id: int, word_id: int):
    stats = get_stats(user_id)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT OR IGNORE INTO user_progress (user_id, word_id, learned_day, review_3d_done)
        VALUES (?, ?, ?, 0)
        """,
        (user_id, word_id, stats["current_day"]),
    )
    cur.execute(
        """
        UPDATE user_stats
        SET learned_today = learned_today + 1,
            points = points + 10
        WHERE user_id = ?
        """,
        (user_id,),
    )
    conn.commit()
    conn.close()


def complete_review_word(user_id: int, word_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE user_progress
        SET review_3d_done = 1
        WHERE user_id = ? AND word_id = ?
        """,
        (user_id, word_id),
    )
    cur.execute(
        "UPDATE user_stats SET points = points + 15 WHERE user_id = ?",
        (user_id,),
    )
    conn.commit()
    conn.close()


def generate_audio(cache_key: str, text: str) -> Path:
    digest = hashlib.md5(text.strip().lower().encode("utf-8")).hexdigest()[:8]
    file_path = AUDIO_DIR / f"{cache_key}_{digest}.mp3"
    if not file_path.exists():
        tts = gTTS(text=text, lang="en")
        tts.save(str(file_path))
    return file_path


async def clear_last_voice(bot: Bot, chat_id: int):
    msg_id = LAST_VOICE_MSG.pop(chat_id, None)
    if msg_id:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
        except Exception:
            pass


async def safe_answer(callback: CallbackQuery, text: str | None = None, alert: bool = False):
    try:
        await callback.answer(text, show_alert=alert)
    except Exception:
        pass


async def smart_edit_or_send(message: Message, text: str, reply_markup=None, use_edit: bool = True):
    if use_edit:
        try:
            await message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
            return
        except Exception:
            pass
    await message.answer(text, reply_markup=reply_markup, parse_mode="HTML")


def main_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📘 O‘rganish"), KeyboardButton(text="🔁 Takror (3k)")],
            [KeyboardButton(text="⚡ Fe’llar"), KeyboardButton(text="🎯 Mini-test")],
            [KeyboardButton(text="✍️ Spelling"), KeyboardButton(text="📊 Profil")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Bo‘limni tanlang yoki so‘z yozing...",
    )


def progress_bar(current: int, total: int = DAILY_LIMIT) -> str:
    filled = min(current, total)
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


def build_home_card(uid: int, first_name: str):
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    bar = progress_bar(stats["learned_today"], DAILY_LIMIT)
    badge = level_badge(stats["points"])

    text = (
        f"✨ <b>English 10K Studio</b> • {badge}\n"
        f"Salom, <b>{first_name}</b>! Bugungi sessiya:\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 Kun: <b>{stats['current_day']}</b>  |  🔥 Streak: <b>{stats['streak']}</b>  |  ⭐ <b>{stats['points']}</b>\n"
        f"📘 Bugun: <b>{stats['learned_today']}/{DAILY_LIMIT}</b>  <code>{bar}</code>\n"
        f"🔁 3 kunlik takror: <b>{rev_cnt} ta</b>"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="📘 So‘z boshlash", callback_data="l:n")
    kb.button(text=f"🔁 Takror ({rev_cnt})", callback_data="r:n")
    kb.button(text="🎯 Tez test", callback_data="q:s")
    kb.button(text="⚡ Fe’llar", callback_data="v:c")
    kb.adjust(2, 2)
    return text, kb.as_markup()


def build_word_card(word_row, uid: int, is_review: bool = False, hide_meaning: bool = False):
    word_id, en, ipa, uz, example = word_row[:5]
    stats = get_stats(uid)
    USER_ACTIVE_WORD[uid] = {
        "word_id": word_id,
        "is_review": is_review,
        "hide_meaning": hide_meaning,
    }

    if is_review:
        top = f"🔁 <b>3 KUNLIK TAKROR</b> • <code>#{word_id}</code>"
        meta = f"📅 Kun <b>{stats['current_day']}</b> • ⭐ <b>{stats['points']}</b>"
        done_cb = f"r:d:{word_id}"
        done_txt = "✅ Takrorlandi (+15)"
    else:
        step = min(stats["learned_today"] + 1, DAILY_LIMIT)
        top = f"📘 <b>FLASHCARD</b> • <code>#{word_id}</code>"
        meta = f"<code>{progress_bar(stats['learned_today'])}</code> <b>{step}/{DAILY_LIMIT}</b>"
        done_cb = f"l:d:{word_id}"
        done_txt = "✅ Yodladim (+10)"

    body = (
        "🙈 <i>Tarjima yashirilgan — avval o‘zingiz eslab ko‘ring!</i>"
        if hide_meaning
        else f"🇺🇿 <b>{uz}</b>\n💬 <i>“{example}”</i>"
    )

    text = (
        f"{top}\n"
        f"{meta}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇬🇧 <b>{en}</b>  <code>{ipa}</code>\n\n"
        f"{body}"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="🔊 Ovoz", callback_data=f"a:w:{word_id}")
    kb.button(
        text="👁 Ochish" if hide_meaning else "🙈 Yashirish",
        callback_data=f"t:{1 if not hide_meaning else 0}:{word_id}:{1 if is_review else 0}",
    )
    kb.button(text=done_txt, callback_data=done_cb)
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(2, 1, 1)
    return text, kb.as_markup()


def build_verb_card(uid: int, verb_id: int | None = None):
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    if verb_id:
        cur.execute("SELECT id, v1, v2, v3, uz, example FROM verbs WHERE id = ?", (verb_id,))
    else:
        cur.execute("SELECT id, v1, v2, v3, uz, example FROM verbs ORDER BY RANDOM() LIMIT 1")
    row = cur.fetchone()
    conn.close()

    if not row:
        return None, None

    vid, v1, v2, v3, uz, example = row
    USER_ACTIVE_VERB[uid] = vid

    text = (
        f"⚡ <b>IRREGULAR VERBS</b> • <code>#{vid}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"V1 (Base): <b>{v1}</b>\n"
        f"V2 (Past): <b>{v2}</b>\n"
        f"V3 (Participle): <b>{v3}</b>\n\n"
        f"🇺🇿 <b>{uz}</b>\n"
        f"💬 <i>“{example}”</i>"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="🔊 Talaffuz", callback_data=f"a:v:{vid}")
    kb.button(text="➡️ Keyingi (+10)", callback_data=f"v:n:{vid}")
    kb.button(text="🎯 Fe’l testi", callback_data="v:q")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(2, 1, 1)
    return text, kb.as_markup()


async def send_voice_for_user(bot: Bot, chat_id: int, kind: str, item_id: int) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    if kind == "v":
        cur.execute("SELECT v1, v2, v3 FROM verbs WHERE id = ?", (item_id,))
        row = cur.fetchone()
        spoken = f"{row[0]}. {row[1]}. {row[2]}." if row else None
        caption = f"🔊 {row[0]} → {row[1]} → {row[2]}" if row else ""
        key = f"verb_{item_id}"
    else:
        cur.execute("SELECT en FROM words WHERE id = ?", (item_id,))
        row = cur.fetchone()
        spoken = row[0] if row else None
        caption = f"🔊 {row[0]}" if row else ""
        key = f"word_{item_id}"
    conn.close()

    if not spoken:
        return False

    await clear_last_voice(bot, chat_id)
    audio_path = await asyncio.to_thread(generate_audio, key, spoken)
    sent = await bot.send_voice(chat_id=chat_id, voice=FSInputFile(audio_path), caption=caption)
    LAST_VOICE_MSG[chat_id] = sent.message_id
    return True


dp = Dispatcher()


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text, markup = build_home_card(message.from_user.id, message.from_user.first_name)
    await message.answer("🎛 Interaktiv panel tayyor.", reply_markup=main_reply_kb())
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(Command("soz"))
@dp.message(F.text == "📘 O‘rganish")
async def msg_learn(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    word = get_next_new_word(uid)
    if not word:
        stats = get_stats(uid)
        await message.answer(
            f"🏆 <b>Bugungi {DAILY_LIMIT} ta so‘z yakunlandi!</b> ⭐ <b>{stats['points']}</b>",
            parse_mode="HTML",
        )
        return
    text, markup = build_word_card(word, uid, is_review=False, hide_meaning=False)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "🔁 Takror (3k)")
async def msg_review(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    rev = get_review_words(uid)
    if not rev:
        await message.answer("✨ <b>Hozircha 3 kunlik takror so‘zlari yo‘q.</b>", parse_mode="HTML")
        return
    text, markup = build_word_card(rev[0], uid, is_review=True, hide_meaning=True)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "⚡ Fe’llar")
async def msg_verbs(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text, markup = build_verb_card(message.from_user.id)
    if not text:
        await message.answer("Fe’llar bazasi bo‘sh.")
        return
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(Command("test"))
@dp.message(F.text == "🎯 Mini-test")
async def msg_quiz(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, uz FROM words ORDER BY RANDOM() LIMIT 4")
    rows = cur.fetchall()
    conn.close()
    if len(rows) < 4:
        await message.answer("Bazadagi so‘zlar yetarli emas.")
        return

    target = rows[0]
    options = rows.copy()
    random.shuffle(options)
    kb = InlineKeyboardBuilder()
    for opt_id, _, opt_uz in options:
        mark = "1" if opt_id == target[0] else "0"
        kb.button(text=opt_uz, callback_data=f"q:a:{mark}:{target[0]}")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(1)

    await message.answer(
        f"🎯 <b>MINI-TEST</b> • <code>#{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>{target[1]}</b> — to‘g‘ri tarjimani tanlang:",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


@dp.message(F.text == "✍️ Spelling")
async def msg_spelling(message: Message, state: FSMContext):
    await clear_last_voice(message.bot, message.chat.id)
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, uz FROM words ORDER BY RANDOM() LIMIT 1")
    row = cur.fetchone()
    conn.close()
    if not row:
        await message.answer("Bazadagi so‘zlar yetarli emas.")
        return
    await state.set_state(StudyStates.waiting_spelling)
    await state.update_data(expected=row[1].lower(), word_id=row[0])
    await message.answer(
        f"✍️ <b>SPELLING MASHQI</b> • <code>#{row[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇺🇿 <b>{row[2]}</b>\n"
        f"Inglizcha so‘zni yozib yuboring:",
        parse_mode="HTML",
    )


@dp.message(Command("stat"))
@dp.message(F.text == "📊 Profil")
async def msg_profile(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    stats = get_stats(uid)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM user_progress WHERE user_id = ?", (uid,))
    learned_total = cur.fetchone()[0]
    conn.close()
    rev_cnt = len(get_review_words(uid))

    kb = InlineKeyboardBuilder()
    kb.button(text="⏭ Keyingi kun (+1)", callback_data="d:n")
    kb.button(text="📘 O‘rganish", callback_data="l:n")
    kb.adjust(2)

    await message.answer(
        f"📊 <b>PROFIL</b> • {level_badge(stats['points'])}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Joriy kun: <b>{stats['current_day']}</b>\n"
        f"• Bugun: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>\n"
        f"• Jami bazadan: <b>{learned_total} / 10 000</b>\n"
        f"• 3 kunlik takror: <b>{rev_cnt} ta</b>\n"
        f"• Streak: <b>{stats['streak']} kun</b>\n"
        f"• Ball: <b>{stats['points']}</b>",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


@dp.message(StudyStates.waiting_spelling)
async def check_spelling(message: Message, state: FSMContext):
    data = await state.get_data()
    expected = data.get("expected", "")
    word_id = data.get("word_id", 0)
    await state.clear()

    uid = message.from_user.id
    get_stats(uid)
    ans = (message.text or "").strip().lower()

    if ans == expected:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE user_stats SET points = points + 20 WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
        msg = f"🎉 <b>Zo‘r!</b> <code>#{word_id}</code> -> <b>{expected}</b> (+20 ball)"
    else:
        msg = f"❌ <b>Xato!</b> <code>#{word_id}</code> to‘g‘ri yozilishi: <b>{expected}</b>"

    kb = InlineKeyboardBuilder()
    kb.button(text="✍️ Yana spelling", callback_data="s:s")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(2)
    await message.answer(msg, reply_markup=kb.as_markup(), parse_mode="HTML")


@dp.callback_query(F.data == "m:h")
async def cb_home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await clear_last_voice(callback.bot, callback.message.chat.id)
    text, markup = build_home_card(callback.from_user.id, callback.from_user.first_name)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data == "d:n")
async def cb_next_day(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    get_stats(uid)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE user_stats
        SET current_day = current_day + 1,
            learned_today = 0,
            streak = streak + 1
        WHERE user_id = ?
        """,
        (uid,),
    )
    conn.commit()
    conn.close()
    text, markup = build_home_card(uid, callback.from_user.first_name)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback, "Yangi kun boshlandi!")


@dp.callback_query(F.data == "l:n")
async def cb_learn_next(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    word = get_next_new_word(uid)
    if not word:
        stats = get_stats(uid)
        await smart_edit_or_send(
            callback.message,
            f"🏆 <b>Bugungi {DAILY_LIMIT} ta so‘z yakunlandi!</b> ⭐ <b>{stats['points']}</b>",
            use_edit=True,
        )
        await safe_answer(callback, "Limit bajarildi!")
        return
    text, markup = build_word_card(word, uid, is_review=False, hide_meaning=False)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("t:"))
async def cb_toggle(callback: CallbackQuery):
    _, show_str, word_id_str, is_rev_str = callback.data.split(":")
    word_id = int(word_id_str)
    hide_meaning = show_str == "0"
    is_review = is_rev_str == "1"

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, ipa, uz, example FROM words WHERE id = ?", (word_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        text, markup = build_word_card(row, callback.from_user.id, is_review=is_review, hide_meaning=hide_meaning)
        await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("l:d:"))
async def cb_learn_done(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    word_id = int(callback.data.split(":")[2])
    uid = callback.from_user.id
    complete_new_word(uid, word_id)
    next_word = get_next_new_word(uid)
    if not next_word:
        stats = get_stats(uid)
        await smart_edit_or_send(
            callback.message,
            f"🏆 <b>Barakalla! Bugungi {DAILY_LIMIT} ta so‘z yodlandi!</b> ⭐ <b>{stats['points']}</b>",
            use_edit=True,
        )
        await safe_answer(callback, "+10 ball!")
        return
    text, markup = build_word_card(next_word, uid, is_review=False, hide_meaning=False)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback, "+10 ball!")


@dp.callback_query(F.data == "r:n")
async def cb_rev_next(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    rev = get_review_words(uid)
    if not rev:
        await smart_edit_or_send(callback.message, "✨ <b>3 kunlik takror so‘zlari yo‘q.</b>", use_edit=True)
        await safe_answer(callback)
        return
    text, markup = build_word_card(rev[0], uid, is_review=True, hide_meaning=True)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("r:d:"))
async def cb_rev_done(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    word_id = int(callback.data.split(":")[2])
    uid = callback.from_user.id
    complete_review_word(uid, word_id)
    rev = get_review_words(uid)
    if not rev:
        stats = get_stats(uid)
        await smart_edit_or_send(
            callback.message,
            f"✅ <b>3 kunlik takror yakunlandi!</b> ⭐ <b>{stats['points']}</b>",
            use_edit=True,
        )
        await safe_answer(callback, "+15 ball!")
        return
    text, markup = build_word_card(rev[0], uid, is_review=True, hide_meaning=True)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback, "+15 ball!")


@dp.callback_query(F.data == "v:c")
async def cb_verb_card(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    text, markup = build_verb_card(callback.from_user.id)
    if not text:
        await safe_answer(callback, "Fe’llar bazasi bo‘sh", alert=True)
        return
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("v:n:"))
async def cb_verb_next(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    get_stats(uid)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE user_stats SET points = points + 10 WHERE user_id = ?", (uid,))
    conn.commit()
    conn.close()
    text, markup = build_verb_card(uid)
    await smart_edit_or_send(callback.message, text, markup, use_edit=True)
    await safe_answer(callback, "+10 ball!")


@dp.callback_query(F.data == "v:q")
async def cb_verb_quiz(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, v1, v2, v3, uz FROM verbs ORDER BY RANDOM() LIMIT 4")
    rows = cur.fetchall()
    conn.close()
    if len(rows) < 4:
        await safe_answer(callback, "Fe’llar yetarli emas", alert=True)
        return

    target = rows[0]
    ask_v3 = random.choice([False, True])
    form_name = "V3 (Past Participle)" if ask_v3 else "V2 (Past Simple)"
    correct_val = target[3] if ask_v3 else target[2]
    options = [(r[0], r[3] if ask_v3 else r[2]) for r in rows]
    random.shuffle(options)

    kb = InlineKeyboardBuilder()
    for opt_id, opt_val in options:
        mark = "1" if opt_id == target[0] else "0"
        kb.button(text=opt_val, callback_data=f"v:a:{mark}:{target[0]}:{correct_val}")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(1)

    await smart_edit_or_send(
        callback.message,
        f"⚡ <b>FE’L TESTI</b> • <code>#{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Fe’l: <b>{target[1]}</b> ({target[4]})\n"
        f"<b>{form_name}</b> shaklini toping:",
        kb.as_markup(),
        use_edit=True,
    )
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("v:a:"))
async def cb_verb_ans(callback: CallbackQuery):
    parts = callback.data.split(":", 4)
    is_ok = parts[2] == "1"
    vid = parts[3]
    correct_val = parts[4]
    uid = callback.from_user.id
    get_stats(uid)

    if is_ok:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE user_stats SET points = points + 15 WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
        msg = f"✅ <b>To‘g‘ri!</b> <code>#{vid}</code> → <b>{correct_val}</b> (+15 ball)"
    else:
        msg = f"❌ <b>Noto‘g‘ri!</b> <code>#{vid}</code> → to‘g‘ri javob: <b>{correct_val}</b>"

    kb = InlineKeyboardBuilder()
    kb.button(text="⚡ Yana fe’l testi", callback_data="v:q")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(2)
    await smart_edit_or_send(callback.message, msg, kb.as_markup(), use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("a:"))
async def cb_audio(callback: CallbackQuery):
    _, kind, item_id_str = callback.data.split(":")
    ok = await send_voice_for_user(callback.bot, callback.message.chat.id, kind, int(item_id_str))
    await safe_answer(callback, None if ok else "Ovoz topilmadi", alert=not ok)


@dp.callback_query(F.data == "q:s")
async def cb_quiz_start(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, uz FROM words ORDER BY RANDOM() LIMIT 4")
    rows = cur.fetchall()
    conn.close()
    if len(rows) < 4:
        await safe_answer(callback, "So‘zlar yetarli emas", alert=True)
        return

    target = rows[0]
    options = rows.copy()
    random.shuffle(options)
    kb = InlineKeyboardBuilder()
    for opt_id, _, opt_uz in options:
        mark = "1" if opt_id == target[0] else "0"
        kb.button(text=opt_uz, callback_data=f"q:a:{mark}:{target[0]}")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(1)

    await smart_edit_or_send(
        callback.message,
        f"🎯 <b>MINI-TEST</b> • <code>#{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>{target[1]}</b> — to‘g‘ri tarjimani tanlang:",
        kb.as_markup(),
        use_edit=True,
    )
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("q:a:"))
async def cb_quiz_ans(callback: CallbackQuery):
    _, _, is_ok_str, word_id_str = callback.data.split(":")
    word_id = int(word_id_str)
    uid = callback.from_user.id
    get_stats(uid)

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT en, uz FROM words WHERE id = ?", (word_id,))
    word_row = cur.fetchone()

    if is_ok_str == "1":
        cur.execute("UPDATE user_stats SET points = points + 15 WHERE user_id = ?", (uid,))
        conn.commit()
        if word_row:
            msg = f"✅ <b>To‘g‘ri!</b> <code>#{word_id}</code> • <b>{word_row[0]}</b> = <b>{word_row[1]}</b> (+15 ball)"
        else:
            msg = f"✅ <b>To‘g‘ri!</b> <code>#{word_id}</code> (+15 ball)"
    else:
        conn.commit()
        if word_row:
            msg = (
                f"❌ <b>Noto‘g‘ri!</b> <code>#{word_id}</code>\n"
                f"🇬🇧 So‘z: <b>{word_row[0]}</b>\n"
                f"✅ To‘g‘ri tarjima: <b>{word_row[1]}</b>"
            )
        else:
            msg = f"❌ <b>Noto‘g‘ri!</b> <code>#{word_id}</code> — yana bir bor urinib ko‘ring."
    conn.close()

    kb = InlineKeyboardBuilder()
    kb.button(text="🎯 Yana test", callback_data="q:s")
    kb.button(text="🏠 Bosh sahifa", callback_data="m:h")
    kb.adjust(2)
    await smart_edit_or_send(callback.message, msg, kb.as_markup(), use_edit=True)
    await safe_answer(callback)


@dp.callback_query(F.data == "s:s")
async def cb_spell_start(callback: CallbackQuery, state: FSMContext):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, uz FROM words ORDER BY RANDOM() LIMIT 1")
    row = cur.fetchone()
    conn.close()
    if not row:
        await safe_answer(callback, "So‘zlar yetarli emas", alert=True)
        return
    await state.set_state(StudyStates.waiting_spelling)
    await state.update_data(expected=row[1].lower(), word_id=row[0])
    await smart_edit_or_send(
        callback.message,
        f"✍️ <b>SPELLING MASHQI</b> • <code>#{row[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇺🇿 <b>{row[2]}</b>\n"
        f"Inglizcha so‘zni yozib yuboring:",
        use_edit=True,
    )
    await safe_answer(callback)


async def _health_handler(request: web.Request) -> web.Response:
    return web.Response(text="OK")


async def start_health_server() -> web.AppRunner:
    port = int(os.getenv("PORT", "8080"))
    app = web.Application()
    app.router.add_get("/", _health_handler)
    app.router.add_get("/health", _health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner


async def main():
    if not BOT_TOKEN:
        raise RuntimeError(".env faylida BOT_TOKEN topilmadi!")
    init_tables()
    runner = await start_health_server()
    bot = Bot(token=BOT_TOKEN)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())