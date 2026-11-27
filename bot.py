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


def bottom_reply_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📚 Yangi so‘z"), KeyboardButton(text="✅ Yodladim")],
            [KeyboardButton(text="🔊 Ovoz"), KeyboardButton(text="🙈/👁 Tarjima")],
            [KeyboardButton(text="🔁 Takrorlash"), KeyboardButton(text="🔄 Fe’llar")],
            [KeyboardButton(text="🎯 Test"), KeyboardButton(text="✍️ Yozish mashqi")],
            [KeyboardButton(text="📊 Statistika"), KeyboardButton(text="⏭ Keyingi kun")],
            [KeyboardButton(text="🏠 Asosiy menyu")],
        ],
        resize_keyboard=True,
    )


def main_menu_kb(stats: dict, rev_count: int):
    kb = InlineKeyboardBuilder()
    kb.button(
        text=f"📚 Yangi so‘z ({stats['learned_today']}/{DAILY_LIMIT})",
        callback_data="l:n",
    )
    kb.button(
        text=f"🔁 3 kunlik takror ({rev_count})",
        callback_data="r:n",
    )
    kb.button(text="🔄 Fe’llar (V1-V2-V3)", callback_data="v:c")
    kb.button(text="🎯 Test (4 variant)", callback_data="q:s")
    kb.button(text="✍️ Yozish mashqi", callback_data="s:s")
    kb.button(text="📊 Statistika", callback_data="st:s")
    kb.button(text="⏭ Keyingi kun (+1)", callback_data="d:n")
    kb.adjust(2, 2, 2, 1)
    return kb.as_markup()


def progress_bar(current: int, total: int = DAILY_LIMIT) -> str:
    filled = min(current, total)
    blocks = round((filled / total) * 10)
    return "▓" * blocks + "░" * (10 - blocks)


def build_word_payload(word_row, user_id: int, is_review: bool = False, hide_meaning: bool = False):
    word_id, en, ipa, uz, example = word_row[:5]
    stats = get_stats(user_id)
    bar = progress_bar(stats["learned_today"], DAILY_LIMIT)

    USER_ACTIVE_WORD[user_id] = {
        "word_id": word_id,
        "is_review": is_review,
        "hide_meaning": hide_meaning,
    }

    if is_review:
        header = f"🔁 <b>3 KUNLIK TAKROR</b>  •  <code>ID #{word_id}</code>"
        sub = f"📅 Kun: <b>{stats['current_day']}</b>  |  ⭐ <b>{stats['points']}</b>"
        done_cb = f"r:d:{word_id}"
        done_label = "✅ Takrorlandi (+15)"
    else:
        next_num = min(stats["learned_today"] + 1, DAILY_LIMIT)
        header = f"📘 <b>KUNLIK SO‘Z</b>  •  <code>ID #{word_id}</code>"
        sub = f"📊 Bugun: <b>{next_num} / {DAILY_LIMIT}</b>  <code>{bar}</code>"
        done_cb = f"l:d:{word_id}"
        done_label = "✅ Yodladim (+10)"

    meaning_block = (
        "🇺🇿 Tarjimasi: <i>[Yashirilgan — tekshirish uchun bosing]</i>"
        if hide_meaning
        else f"🇺🇿 Tarjimasi: <b>{uz}</b>\n💬 Misol: <i>{example}</i>"
    )

    text = (
        f"{header}\n"
        f"{sub}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇬🇧 <b>{en}</b>  <code>{ipa}</code>\n\n"
        f"{meaning_block}"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="🔊 Ovoz", callback_data=f"a:w:{word_id}")
    toggle_mode = "show" if hide_meaning else "hide"
    toggle_label = "👁 Tarjimani ko‘rsat" if hide_meaning else "🙈 Yashirib sinash"
    kb.button(
        text=toggle_label,
        callback_data=f"t:{toggle_mode}:{word_id}:{1 if is_review else 0}",
    )
    kb.button(text=done_label, callback_data=done_cb)
    kb.button(text="🏠 Menyu", callback_data="m:h")
    kb.adjust(2, 1, 1)
    return text, kb.as_markup()


def build_verb_payload(user_id: int | None = None, verb_id: int | None = None):
    init_tables()
    conn = get_conn()
    cur = conn.cursor()
    if verb_id:
        cur.execute("SELECT id, v1, v2, v3, uz, example FROM verbs WHERE id = ?", (verb_id,))
        row = cur.fetchone()
    else:
        cur.execute("SELECT id, v1, v2, v3, uz, example FROM verbs ORDER BY RANDOM() LIMIT 1")
        row = cur.fetchone()
    conn.close()

    if not row:
        return None, None

    vid, v1, v2, v3, uz, example = row
    if user_id is not None:
        USER_ACTIVE_VERB[user_id] = vid

    text = (
        f"🔄 <b>FE’L SHAKLLARI (V1–V2–V3)</b>  •  <code>ID #{vid}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ Base (V1): <b>{v1}</b>\n"
        f"2️⃣ Past Simple (V2): <b>{v2}</b>\n"
        f"3️⃣ Past Participle (V3): <b>{v3}</b>\n\n"
        f"🇺🇿 Ma’nosi: <b>{uz}</b>\n"
        f"💬 Misol: <i>{example}</i>"
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="🔊 Ovoz (V1-V2-V3)", callback_data=f"a:v:{vid}")
    kb.button(text="🎯 V2/V3 Test", callback_data="v:q")
    kb.button(text="➡️ Keyingi fe’l (+10)", callback_data=f"v:n:{vid}")
    kb.button(text="🏠 Menyu", callback_data="m:h")
    kb.adjust(2, 1, 1)
    return text, kb.as_markup()


async def send_voice_for_user(bot: Bot, chat_id: int, kind: str, item_id: int):
    conn = get_conn()
    cur = conn.cursor()
    if kind == "v":
        cur.execute("SELECT v1, v2, v3 FROM verbs WHERE id = ?", (item_id,))
        row = cur.fetchone()
        spoken_text = f"{row[0]}. {row[1]}. {row[2]}." if row else None
        caption = f"🔊 Fe’l #{item_id} • {row[0]} - {row[1]} - {row[2]}" if row else ""
        cache_key = f"verb_{item_id}"
    else:
        cur.execute("SELECT en FROM words WHERE id = ?", (item_id,))
        row = cur.fetchone()
        spoken_text = row[0] if row else None
        caption = f"🔊 #{item_id} • {row[0]}" if row else ""
        cache_key = f"word_{item_id}"
    conn.close()

    if not spoken_text:
        return False

    await clear_last_voice(bot, chat_id)
    audio_path = await asyncio.to_thread(generate_audio, cache_key, spoken_text)
    sent = await bot.send_voice(
        chat_id=chat_id,
        voice=FSInputFile(audio_path),
        caption=caption,
    )
    LAST_VOICE_MSG[chat_id] = sent.message_id
    return True


dp = Dispatcher()


@dp.message(CommandStart())
@dp.message(F.text == "🏠 Asosiy menyu")
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))

    text = (
        f"<b>English 10K Trainer</b> ⚡\n"
        f"Salom, <b>{message.from_user.first_name}</b>!\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 Kun: <b>{stats['current_day']}</b>  |  🔥 Streak: <b>{stats['streak']}</b>  |  ⭐ Ball: <b>{stats['points']}</b>\n"
        f"📚 Bugungi limit: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>  <code>{progress_bar(stats['learned_today'])}</code>\n"
        f"🔁 3 kunlik takror: <b>{rev_cnt} ta</b> so‘z"
    )
    await message.answer(text, reply_markup=bottom_reply_kb(), parse_mode="HTML")
    await message.answer(text, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")


@dp.message(Command("soz"))
@dp.message(F.text == "📚 Yangi so‘z")
async def msg_learn_next(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    word = get_next_new_word(uid)
    if not word:
        await message.answer(
            f"🎯 <b>Bugungi {DAILY_LIMIT} ta yangi so‘z yakunlandi!</b>",
            reply_markup=bottom_reply_kb(),
            parse_mode="HTML",
        )
        return
    text, markup = build_word_payload(word, uid, is_review=False, hide_meaning=False)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "✅ Yodladim")
async def msg_mark_learned(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    active = USER_ACTIVE_WORD.get(uid)
    if not active:
        await message.answer("Avval <b>📚 Yangi so‘z</b> yoki <b>🔁 Takrorlash</b> ni bosing.", parse_mode="HTML")
        return

    word_id = active["word_id"]
    if active["is_review"]:
        complete_review_word(uid, word_id)
        rev_words = get_review_words(uid)
        stats = get_stats(uid)
        if not rev_words:
            USER_ACTIVE_WORD.pop(uid, None)
            await message.answer(f"✅ <b>3 kunlik takrorlash yakunlandi!</b> ⭐ <b>{stats['points']}</b>", parse_mode="HTML")
            return
        text, markup = build_word_payload(rev_words[0], uid, is_review=True, hide_meaning=True)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        complete_new_word(uid, word_id)
        stats = get_stats(uid)
        next_word = get_next_new_word(uid)
        if not next_word:
            USER_ACTIVE_WORD.pop(uid, None)
            await message.answer(
                f"🏆 <b>Bugungi {DAILY_LIMIT} ta so‘z yodlandi!</b> ⭐ <b>{stats['points']}</b>",
                parse_mode="HTML",
            )
            return
        text, markup = build_word_payload(next_word, uid, is_review=False, hide_meaning=False)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "🔊 Ovoz")
async def msg_voice(message: Message):
    uid = message.from_user.id
    active = USER_ACTIVE_WORD.get(uid)
    if active:
        ok = await send_voice_for_user(message.bot, message.chat.id, "w", active["word_id"])
        if ok:
            return
    vid = USER_ACTIVE_VERB.get(uid)
    if vid:
        ok = await send_voice_for_user(message.bot, message.chat.id, "v", vid)
        if ok:
            return
    await message.answer("Avval so‘z yoki fe’l kartasini oching.")


@dp.message(F.text == "🙈/👁 Tarjima")
async def msg_toggle_meaning(message: Message):
    uid = message.from_user.id
    active = USER_ACTIVE_WORD.get(uid)
    if not active:
        await message.answer("Avval so‘z kartasini oching.")
        return
    new_hide = not active["hide_meaning"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, ipa, uz, example FROM words WHERE id = ?", (active["word_id"],))
    row = cur.fetchone()
    conn.close()
    if not row:
        return
    text, markup = build_word_payload(row, uid, is_review=active["is_review"], hide_meaning=new_hide)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "🔁 Takrorlash")
async def msg_rev_next(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    rev_words = get_review_words(uid)
    if not rev_words:
        await message.answer("✨ <b>Hozircha 3 kunlik takror so‘zlari yo‘q.</b>", parse_mode="HTML")
        return
    text, markup = build_word_payload(rev_words[0], uid, is_review=True, hide_meaning=True)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(F.text == "🔄 Fe’llar")
async def msg_verb_card(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text, markup = build_verb_payload(user_id=message.from_user.id)
    if not text:
        await message.answer("Fe’llar bazasi bo‘sh.")
        return
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@dp.message(Command("test"))
@dp.message(F.text == "🎯 Test")
async def msg_quiz_start(message: Message, state: FSMContext):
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
    kb.button(text="🏠 Menyu", callback_data="m:h")
    kb.adjust(1)
    await message.answer(
        f"🎯 <b>TEZ TEST</b>  •  <code>ID #{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>{target[1]}</b> so‘zining tarjimasini toping:",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


@dp.message(F.text == "✍️ Yozish mashqi")
async def msg_spell_start(message: Message, state: FSMContext):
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
        f"✍️ <b>YOZISH MASHQI</b>  •  <code>ID #{row[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Tarjima: <b>{row[2]}</b>\n"
        f"Inglizcha so‘zni yozib yuboring:",
        parse_mode="HTML",
    )


@dp.message(F.text == "⏭ Keyingi kun")
async def msg_next_day(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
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
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await message.answer(
        f"⏭ <b>{stats['current_day']}-kunga o‘tildi</b>\n"
        f"📚 Bugungi <b>{DAILY_LIMIT} ta</b> yangi so‘z ochiq.\n"
        f"🔁 3 kunlik takror: <b>{rev_cnt} ta</b> so‘z.",
        parse_mode="HTML",
    )


@dp.message(Command("stat"))
@dp.message(F.text == "📊 Statistika")
async def msg_stats(message: Message, state: FSMContext):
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
    text = (
        f"📊 <b>Statistika</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Joriy kun: <b>{stats['current_day']}</b>\n"
        f"• Bugun o‘rganildi: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>\n"
        f"• Jami yodlangan: <b>{learned_total} / 10 000</b>\n"
        f"• 3 kunlik takror navbatida: <b>{rev_cnt} ta</b>\n"
        f"• Streak: <b>{stats['streak']} kun</b>\n"
        f"• Ball: <b>{stats['points']}</b>"
    )
    await message.answer(text, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")


@dp.callback_query(F.data == "m:h")
async def cb_home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await callback.message.answer(
        f"🏠 <b>Asosiy menyu</b>  •  Kun: <b>{stats['current_day']}</b>  •  ⭐ <b>{stats['points']}</b>",
        reply_markup=main_menu_kb(stats, rev_cnt),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.callback_query(F.data == "st:s")
async def cb_stats(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    stats = get_stats(uid)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM user_progress WHERE user_id = ?", (uid,))
    learned_total = cur.fetchone()[0]
    conn.close()
    rev_cnt = len(get_review_words(uid))
    text = (
        f"📊 <b>Statistika</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Joriy kun: <b>{stats['current_day']}</b>\n"
        f"• Bugun o‘rganildi: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>\n"
        f"• Jami yodlangan: <b>{learned_total} / 10 000</b>\n"
        f"• 3 kunlik takror navbatida: <b>{rev_cnt} ta</b>\n"
        f"• Streak: <b>{stats['streak']} kun</b>\n"
        f"• Ball: <b>{stats['points']}</b>"
    )
    await callback.message.answer(text, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")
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
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await callback.message.answer(
        f"⏭ <b>{stats['current_day']}-kunga o‘tildi</b>\n"
        f"📚 Bugungi <b>{DAILY_LIMIT} ta</b> yangi so‘z ochiq.\n"
        f"🔁 3 kunlik takror: <b>{rev_cnt} ta</b> so‘z.",
        reply_markup=main_menu_kb(stats, rev_cnt),
        parse_mode="HTML",
    )
    await safe_answer(callback, f"{stats['current_day']}-kun boshlandi")


@dp.callback_query(F.data == "l:n")
async def cb_learn_next(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    word = get_next_new_word(uid)
    if not word:
        await callback.message.answer(
            f"🎯 <b>Bugungi {DAILY_LIMIT} ta yangi so‘z yakunlandi!</b>",
            reply_markup=main_menu_kb(stats, rev_cnt),
            parse_mode="HTML",
        )
        await safe_answer(callback, "Bugungi 20 ta so‘z bajarildi!")
        return
    text, markup = build_word_payload(word, uid, is_review=False, hide_meaning=False)
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("t:"))
async def cb_toggle(callback: CallbackQuery):
    _, mode, word_id_str, is_rev_str = callback.data.split(":")
    word_id = int(word_id_str)
    is_review = is_rev_str == "1"
    hide_meaning = mode == "hide"

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, ipa, uz, example FROM words WHERE id = ?", (word_id,))
    row = cur.fetchone()
    conn.close()

    if row:
        text, markup = build_word_payload(
            row, callback.from_user.id, is_review=is_review, hide_meaning=hide_meaning
        )
        await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("l:d:"))
async def cb_learn_done(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    word_id = int(callback.data.split(":")[2])
    uid = callback.from_user.id
    complete_new_word(uid, word_id)

    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    next_word = get_next_new_word(uid)

    if not next_word:
        await callback.message.answer(
            f"🏆 <b>Barakalla! Bugungi {DAILY_LIMIT} ta so‘z to‘liq yodlandi!</b>\n"
            f"⭐ Jami ball: <b>{stats['points']}</b>",
            reply_markup=main_menu_kb(stats, rev_cnt),
            parse_mode="HTML",
        )
        await safe_answer(callback, "20/20 bajarildi! (+10)")
        return

    text, markup = build_word_payload(next_word, uid, is_review=False, hide_meaning=False)
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback, f"Yodlandi ({stats['learned_today']}/{DAILY_LIMIT}) • +10")


@dp.callback_query(F.data == "r:n")
async def cb_rev_next(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    uid = callback.from_user.id
    stats = get_stats(uid)
    rev_words = get_review_words(uid)
    if not rev_words:
        await callback.message.answer(
            "✨ <b>Hozircha 3 kunlik takror so‘zlari yo‘q.</b>",
            reply_markup=main_menu_kb(stats, 0),
            parse_mode="HTML",
        )
        await safe_answer(callback)
        return
    text, markup = build_word_payload(rev_words[0], uid, is_review=True, hide_meaning=True)
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("r:d:"))
async def cb_rev_done(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    word_id = int(callback.data.split(":")[2])
    uid = callback.from_user.id
    complete_review_word(uid, word_id)

    stats = get_stats(uid)
    rev_words = get_review_words(uid)
    if not rev_words:
        await callback.message.answer(
            f"✅ <b>3 kunlik takrorlash yakunlandi!</b>\n"
            f"⭐ Jami ball: <b>{stats['points']}</b>",
            reply_markup=main_menu_kb(stats, 0),
            parse_mode="HTML",
        )
        await safe_answer(callback, "Takrorlandi! (+15)")
        return
    text, markup = build_word_payload(rev_words[0], uid, is_review=True, hide_meaning=True)
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback, "Takrorlandi! (+15)")


@dp.callback_query(F.data == "v:c")
async def cb_verb_card(callback: CallbackQuery):
    await clear_last_voice(callback.bot, callback.message.chat.id)
    text, markup = build_verb_payload(user_id=callback.from_user.id)
    if not text:
        await safe_answer(callback, "Avval `python seed_words.py` ni bajaring", alert=True)
        return
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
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
    text, markup = build_verb_payload(user_id=uid)
    await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    await safe_answer(callback, "Fe’l mashq qilindi (+10)")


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
        await safe_answer(callback, "Avval `python seed_words.py` ni bajaring", alert=True)
        return

    target = rows[0]
    ask_v3 = random.choice([False, True])
    form_label = "3-shakli (Past Participle / V3)" if ask_v3 else "2-shakli (Past Simple / V2)"
    correct_text = target[3] if ask_v3 else target[2]

    options = [(r[0], r[3] if ask_v3 else r[2]) for r in rows]
    random.shuffle(options)

    kb = InlineKeyboardBuilder()
    for opt_id, opt_val in options:
        mark = "1" if opt_id == target[0] else "0"
        kb.button(text=opt_val, callback_data=f"v:a:{mark}:{target[0]}:{correct_text}")
    kb.button(text="🔄 Fe’llar kartasi", callback_data="v:c")
    kb.button(text="🏠 Menyu", callback_data="m:h")
    kb.adjust(1)

    await callback.message.answer(
        f"🎯 <b>FE’L TESTI</b>  •  <code>ID #{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Asosiy fe’l: <b>{target[1]}</b> ({target[4]})\n"
        f"<b>{form_label}</b>ni toping:",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("v:a:"))
async def cb_verb_ans(callback: CallbackQuery):
    parts = callback.data.split(":", 4)
    is_correct = parts[2] == "1"
    vid = parts[3]
    correct_val = parts[4]
    uid = callback.from_user.id
    get_stats(uid)

    if is_correct:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE user_stats SET points = points + 15 WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
        msg = f"✅ <b>To‘g‘ri!</b> (<code>ID #{vid}</code> -> <b>{correct_val}</b> • +15 ball)"
    else:
        msg = f"❌ <b>Noto‘g‘ri!</b> (<code>ID #{vid}</code>) To‘g‘ri shakli: <b>{correct_val}</b>"

    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await callback.message.answer(msg, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("a:"))
async def cb_audio(callback: CallbackQuery):
    _, kind, item_id_str = callback.data.split(":")
    ok = await send_voice_for_user(callback.bot, callback.message.chat.id, kind, int(item_id_str))
    if not ok:
        await safe_answer(callback, "Topilmadi", alert=True)
        return
    await safe_answer(callback)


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
        await safe_answer(callback, "Avval `python seed_words.py` ni bajaring", alert=True)
        return

    target = rows[0]
    options = rows.copy()
    random.shuffle(options)

    kb = InlineKeyboardBuilder()
    for opt_id, _, opt_uz in options:
        mark = "1" if opt_id == target[0] else "0"
        kb.button(text=opt_uz, callback_data=f"q:a:{mark}:{target[0]}")
    kb.button(text="🏠 Menyu", callback_data="m:h")
    kb.adjust(1)

    await callback.message.answer(
        f"🎯 <b>TEZ TEST</b>  •  <code>ID #{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>{target[1]}</b> so‘zining tarjimasini toping:",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.callback_query(F.data.startswith("q:a:"))
async def cb_quiz_ans(callback: CallbackQuery):
    _, _, is_correct, word_id_str = callback.data.split(":")
    uid = callback.from_user.id
    get_stats(uid)

    if is_correct == "1":
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE user_stats SET points = points + 15 WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
        msg = f"✅ <b>To‘g‘ri!</b> (<code>ID #{word_id_str}</code> • +15 ball)"
    else:
        msg = f"❌ <b>Noto‘g‘ri!</b> (<code>ID #{word_id_str}</code>) — yana sinab ko‘ring."

    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await callback.message.answer(msg, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")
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
        await safe_answer(callback, "Avval `python seed_words.py` ni bajaring", alert=True)
        return

    await state.set_state(StudyStates.waiting_spelling)
    await state.update_data(expected=row[1].lower(), word_id=row[0])

    kb = InlineKeyboardBuilder()
    kb.button(text="🏠 Bekor qilish", callback_data="m:h")

    await callback.message.answer(
        f"✍️ <b>YOZISH MASHQI</b>  •  <code>ID #{row[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"Tarjima: <b>{row[2]}</b>\n"
        f"Inglizcha so‘zni yozib yuboring:",
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )
    await safe_answer(callback)


@dp.message(StudyStates.waiting_spelling)
async def cb_spell_check(message: Message, state: FSMContext):
    data = await state.get_data()
    expected = data.get("expected", "")
    word_id = data.get("word_id", 0)
    await state.clear()

    uid = message.from_user.id
    get_stats(uid)
    user_ans = (message.text or "").strip().lower()

    if user_ans == expected:
        conn = get_conn()
        cur = conn.cursor()
        cur.execute("UPDATE user_stats SET points = points + 20 WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
        result = f"🎉 <b>To‘g‘ri!</b> <code>ID #{word_id}</code> -> <b>{expected}</b> (+20 ball)"
    else:
        result = f"❌ <b>Xato!</b> <code>ID #{word_id}</code> to‘g‘ri yozilishi: <b>{expected}</b>"

    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    await message.answer(result, reply_markup=main_menu_kb(stats, rev_cnt), parse_mode="HTML")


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