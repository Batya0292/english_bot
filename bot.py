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
    FSInputFile,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from aiohttp import web
from dotenv import load_dotenv
from gtts import gTTS

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = 292912725
DB_PATH = "words.db"
AUDIO_DIR = Path("audio_cache")
AUDIO_DIR.mkdir(exist_ok=True)
DAILY_LIMIT = 20

LAST_VOICE_MSG: dict[int, int] = {}
USER_ACTIVE_WORD: dict[int, dict] = {}
USER_ACTIVE_VERB: dict[int, int] = {}


class StudyStates(StatesGroup):
    waiting_spelling = State()
    waiting_quiz_ans = State()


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


def add_points(user_id: int, delta: int):
    get_stats(user_id)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE user_stats SET points = points + ? WHERE user_id = ?",
        (delta, user_id),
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


def main_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📘 O‘rganish"), KeyboardButton(text="✅ Yodladim")],
            [KeyboardButton(text="🙈/👁 Tarjima"), KeyboardButton(text="🔊 Ovoz")],
            [KeyboardButton(text="🔁 Takror (3k)"), KeyboardButton(text="⚡ Fe’llar")],
            [KeyboardButton(text="🎯 Mini-test"), KeyboardButton(text="✍️ Spelling")],
            [KeyboardButton(text="📊 Profil"), KeyboardButton(text="⏭ Keyingi kun")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Tugmani bosing yoki javob yozing...",
    )


def option_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="1"), KeyboardButton(text="2")],
            [KeyboardButton(text="3"), KeyboardButton(text="4")],
            [KeyboardButton(text="📘 O‘rganish"), KeyboardButton(text="📊 Profil")],
        ],
        resize_keyboard=True,
        input_field_placeholder="1, 2, 3 yoki 4 ni bosing...",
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


def build_home_text(uid: int, first_name: str) -> str:
    stats = get_stats(uid)
    rev_cnt = len(get_review_words(uid))
    bar = progress_bar(stats["learned_today"], DAILY_LIMIT)
    badge = level_badge(stats["points"])
    return (
        f"✨ <b>English 10K Studio</b> • {badge}\n"
        f"Salom, <b>{first_name}</b>! Barcha tugmalar pastda:\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 Kun: <b>{stats['current_day']}</b>  |  🔥 Streak: <b>{stats['streak']}</b>  |  ⭐ <b>{stats['points']}</b>\n"
        f"📘 Bugun: <b>{stats['learned_today']}/{DAILY_LIMIT}</b>  <code>{bar}</code>\n"
        f"🔁 3 kunlik takror: <b>{rev_cnt} ta</b>"
    )


def build_word_text(word_row, uid: int, is_review: bool = False, hide_meaning: bool = False) -> str:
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
    else:
        step = min(stats["learned_today"] + 1, DAILY_LIMIT)
        top = f"📘 <b>FLASHCARD</b> • <code>#{word_id}</code>"
        meta = f"<code>{progress_bar(stats['learned_today'])}</code> <b>{step}/{DAILY_LIMIT}</b>"

    body = (
        "🙈 <i>Tarjima yashirilgan — eslab ko‘ring, keyin <b>🙈/👁 Tarjima</b> ni bosing.</i>"
        if hide_meaning
        else f"🇺🇿 <b>{uz}</b>\n💬 <i>“{example}”</i>"
    )

    return (
        f"{top}\n"
        f"{meta}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇬🇧 <b>{en}</b>  <code>{ipa}</code>\n\n"
        f"{body}"
    )


def build_verb_text(uid: int, verb_id: int | None = None) -> str | None:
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
        return None

    vid, v1, v2, v3, uz, example = row
    USER_ACTIVE_VERB[uid] = vid

    return (
        f"⚡ <b>IRREGULAR VERBS</b> • <code>#{vid}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"V1 (Base): <b>{v1}</b>\n"
        f"V2 (Past): <b>{v2}</b>\n"
        f"V3 (Participle): <b>{v3}</b>\n\n"
        f"🇺🇿 <b>{uz}</b>\n"
        f"💬 <i>“{example}”</i>"
    )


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


@dp.message(Command("admin"))
async def cmd_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        return

    init_tables()
    conn = get_conn()
    cur = conn.cursor()

    total_users = cur.execute("SELECT COUNT(*) FROM user_stats").fetchone()[0]
    total_learned = cur.execute("SELECT COUNT(*) FROM user_progress").fetchone()[0]
    top_users = cur.execute(
        """
        SELECT s.user_id, s.current_day, s.learned_today, s.streak, s.points,
               COUNT(p.word_id) AS learned_cnt
        FROM user_stats s
        LEFT JOIN user_progress p ON p.user_id = s.user_id
        GROUP BY s.user_id
        ORDER BY s.points DESC, learned_cnt DESC
        LIMIT 15
        """
    ).fetchall()
    conn.close()

    if not top_users:
        rows_text = "<i>Hozircha foydalanuvchilar yo‘q.</i>"
    else:
        lines = []
        for idx, (u_id, day, today_cnt, streak, pts, l_cnt) in enumerate(top_users, start=1):
            lines.append(
                f"{idx}. <code>{u_id}</code> • ⭐ <b>{pts}</b> • 📚 <b>{l_cnt}</b> (bugun: {today_cnt}, kun: {day}, 🔥{streak})"
            )
        rows_text = "\n".join(lines)

    await message.answer(
        f"🛡 <b>ADMIN PANEL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Jami foydalanuvchilar: <b>{total_users}</b>\n"
        f"• Jami yodlangan so‘zlar (barcha userlar): <b>{total_learned}</b>\n\n"
        f"<b>Top foydalanuvchilar:</b>\n{rows_text}",
        reply_markup=main_reply_kb(),
        parse_mode="HTML",
    )


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text = build_home_text(message.from_user.id, message.from_user.first_name)
    await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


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
            reply_markup=main_reply_kb(),
            parse_mode="HTML",
        )
        return
    text = build_word_text(word, uid, is_review=False, hide_meaning=False)
    await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


@dp.message(F.text == "✅ Yodladim")
async def msg_mark_learned(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    active = USER_ACTIVE_WORD.get(uid)
    if not active:
        await message.answer(
            "Avval <b>📘 O‘rganish</b> yoki <b>🔁 Takror (3k)</b> ni bosing.",
            reply_markup=main_reply_kb(),
            parse_mode="HTML",
        )
        return

    word_id = active["word_id"]
    if active["is_review"]:
        complete_review_word(uid, word_id)
        rev_words = get_review_words(uid)
        stats = get_stats(uid)
        if not rev_words:
            USER_ACTIVE_WORD.pop(uid, None)
            await message.answer(
                f"✅ <b>3 kunlik takrorlash yakunlandi!</b> ⭐ <b>{stats['points']}</b>",
                reply_markup=main_reply_kb(),
                parse_mode="HTML",
            )
            return
        text = build_word_text(rev_words[0], uid, is_review=True, hide_meaning=True)
        await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")
    else:
        complete_new_word(uid, word_id)
        stats = get_stats(uid)
        next_word = get_next_new_word(uid)
        if not next_word:
            USER_ACTIVE_WORD.pop(uid, None)
            await message.answer(
                f"🏆 <b>Bugungi {DAILY_LIMIT} ta so‘z yodlandi!</b> ⭐ <b>{stats['points']}</b>",
                reply_markup=main_reply_kb(),
                parse_mode="HTML",
            )
            return
        text = build_word_text(next_word, uid, is_review=False, hide_meaning=False)
        await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


@dp.message(F.text == "🙈/👁 Tarjima")
async def msg_toggle_meaning(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    active = USER_ACTIVE_WORD.get(uid)
    if not active:
        await message.answer("Avval so‘z kartasini oching.", reply_markup=main_reply_kb())
        return
    new_hide = not active["hide_meaning"]
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, en, ipa, uz, example FROM words WHERE id = ?", (active["word_id"],))
    row = cur.fetchone()
    conn.close()
    if not row:
        return
    text = build_word_text(row, uid, is_review=active["is_review"], hide_meaning=new_hide)
    await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


@dp.message(F.text == "🔊 Ovoz")
async def msg_voice(message: Message, state: FSMContext):
    await state.clear()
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
    await message.answer("Avval so‘z yoki fe’l kartasini oching.", reply_markup=main_reply_kb())


@dp.message(F.text == "🔁 Takror (3k)")
async def msg_review(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    uid = message.from_user.id
    rev = get_review_words(uid)
    if not rev:
        await message.answer(
            "✨ <b>Hozircha 3 kunlik takror so‘zlari yo‘q.</b>",
            reply_markup=main_reply_kb(),
            parse_mode="HTML",
        )
        return
    text = build_word_text(rev[0], uid, is_review=True, hide_meaning=True)
    await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


@dp.message(F.text == "⚡ Fe’llar")
async def msg_verbs(message: Message, state: FSMContext):
    await state.clear()
    await clear_last_voice(message.bot, message.chat.id)
    text = build_verb_text(message.from_user.id)
    if not text:
        await message.answer("Fe’llar bazasi bo‘sh.", reply_markup=main_reply_kb())
        return
    await message.answer(text, reply_markup=main_reply_kb(), parse_mode="HTML")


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
        await message.answer("Bazadagi so‘zlar yetarli emas.", reply_markup=main_reply_kb())
        return

    target = rows[0]
    options = rows.copy()
    random.shuffle(options)
    correct_index = next(i + 1 for i, opt in enumerate(options) if opt[0] == target[0])
    opts_line = "\n".join(f"<b>{i + 1}.</b> {opt[2]}" for i, opt in enumerate(options))

    await state.set_state(StudyStates.waiting_quiz_ans)
    await state.update_data(
        correct_index=correct_index,
        en=target[1],
        uz=target[2],
        word_id=target[0],
    )
    await message.answer(
        f"🎯 <b>MINI-TEST</b> • <code>#{target[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<b>{target[1]}</b> — to‘g‘ri tarjimani tanlang (<b>1–4</b>):\n\n"
        f"{opts_line}",
        reply_markup=option_reply_kb(),
        parse_mode="HTML",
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
        add_points(uid, 15)
        msg = f"✅ <b>To‘g‘ri!</b> <code>#{word_id}</code> • <b>{en}</b> = <b>{uz}</b> (+15 ball)"
    else:
        msg = (
            f"❌ <b>Noto‘g‘ri!</b> <code>#{word_id}</code>\n"
            f"🇬🇧 So‘z: <b>{en}</b>\n"
            f"✅ To‘g‘ri tarjima: <b>{uz}</b>"
        )

    await message.answer(msg, reply_markup=main_reply_kb(), parse_mode="HTML")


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
        await message.answer("Bazadagi so‘zlar yetarli emas.", reply_markup=main_reply_kb())
        return
    await state.set_state(StudyStates.waiting_spelling)
    await state.update_data(expected=row[1].lower(), word_id=row[0])
    await message.answer(
        f"✍️ <b>SPELLING MASHQI</b> • <code>#{row[0]}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🇺🇿 <b>{row[2]}</b>\n"
        f"Inglizcha so‘zni yozib yuboring:",
        reply_markup=main_reply_kb(),
        parse_mode="HTML",
    )


@dp.message(StudyStates.waiting_spelling)
async def check_spelling(message: Message, state: FSMContext):
    data = await state.get_data()
    expected = data.get("expected", "")
    word_id = data.get("word_id", 0)
    await state.clear()

    uid = message.from_user.id
    ans = (message.text or "").strip().lower()

    if ans == expected:
        add_points(uid, 20)
        msg = f"🎉 <b>Zo‘r!</b> <code>#{word_id}</code> -> <b>{expected}</b> (+20 ball)"
    else:
        msg = f"❌ <b>Xato!</b> <code>#{word_id}</code> to‘g‘ri yozilishi: <b>{expected}</b>"

    await message.answer(msg, reply_markup=main_reply_kb(), parse_mode="HTML")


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
    text = build_home_text(uid, message.from_user.first_name)
    await message.answer(
        f"⏭ <b>Yangi kunga o‘tildi!</b>\n\n{text}",
        reply_markup=main_reply_kb(),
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

    await message.answer(
        f"📊 <b>PROFIL</b> • {level_badge(stats['points'])}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"• Joriy kun: <b>{stats['current_day']}</b>\n"
        f"• Bugun: <b>{stats['learned_today']} / {DAILY_LIMIT}</b>\n"
        f"• Jami bazadan: <b>{learned_total} / 10 000</b>\n"
        f"• 3 kunlik takror: <b>{rev_cnt} ta</b>\n"
        f"• Streak: <b>{stats['streak']} kun</b>\n"
        f"• Ball: <b>{stats['points']}</b>",
        reply_markup=main_reply_kb(),
        parse_mode="HTML",
    )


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
        await dp.start_polling(bot, allowed_updates=["message"])
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())