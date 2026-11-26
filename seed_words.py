import sqlite3

# Mavzuli va kundalik eng kerakli inglizcha so‘zlar: (en, ipa, uz, example)
CORE_WORDS = [
    ("plan", "/plæn/", "reja, rejalashtirmoq", "We have a clear plan for the weekend trip."),
    ("schedule", "/ˈʃedjuːl/", "jadval, reja", "Check the train schedule before leaving home."),
    ("meeting", "/ˈmiːtɪŋ/", "uchrashuv, yig‘ilish", "The team meeting starts at nine in the morning."),
    ("trip", "/trɪp/", "safar, sayohat", "It was a short and enjoyable trip to the mountains."),
    ("travel", "/ˈtrævl/", "sayohat qilmoq", "Many people love to travel during summer holidays."),
    ("destination", "/ˌdestɪˈneɪʃn/", "manzil, boriladigan joy", "Samarkand is a popular destination for visitors."),
    ("route", "/ruːt/", "yo‘nalish, marshrut", "This route avoids the heaviest city traffic."),
    ("itinerary", "/aɪˈtɪnərəri/", "safar rejasi, marshrut", "Our itinerary includes museums in the afternoon."),
    ("transport", "/ˈtrænspɔːt/", "transport", "Public transport is fast and convenient here."),
    ("reservation", "/ˌrezəˈveɪʃn/", "bron, oldindan buyurtma", "I made a hotel reservation two days ago."),
    ("book", "/bʊk/", "bron qilmoq, buyurtma bermoq", "Let’s book the tickets before prices rise."),
    ("confirm", "/kənˈfɜːm/", "tasdiqlamoq", "Please confirm your arrival time by message."),
    ("cancel", "/ˈkænsl/", "bekor qilmoq", "They had to cancel the flight due to weather."),
    ("postpone", "/pəˈspəʊn/", "keyinga qoldirmoq", "We decided to postpone the discussion until Friday."),
    ("arrive", "/əˈraɪv/", "yetib kelmoq", "The train will arrive at platform three."),
    ("depart", "/dɪˈpɑːt/", "jo‘nab ketmoq", "Our bus departs early in the morning."),
    ("early", "/ˈɜːli/", "erta, barvaqt", "Try to arrive early so you have enough time."),
    ("late", "/leɪt/", "kech, kechikkan", "Sorry for being late to the call."),
    ("tomorrow", "/təˈmɒrəʊ/", "ertaga", "We will review these words again tomorrow."),
    ("soon", "/suːn/", "tez orada", "I will send you the details soon."),
    ("maybe", "/ˈmeɪbi/", "balki, ehtimol", "Maybe we can take the express train instead."),
    ("definitely", "/ˈdefnətli/", "albatta, shubhasiz", "I will definitely join the study session."),
    ("probably", "/ˈprɒbəbli/", "ehtimol, katta ehtimol bilan", "It will probably rain later this evening."),
    ("certainly", "/ˈsɜːtnli/", "albatta, shak-shubhasiz", "You can certainly improve with daily practice."),
    ("idea", "/aɪˈdɪə/", "g‘oya, fikr", "That is a practical idea for daily review."),
    ("suggest", "/səˈdʒest/", "taklif qilmoq", "Can you suggest a good time to practice?"),
    ("decide", "/dɪˈsaɪd/", "qaror qilmoq", "Have you decided which topic to start with?"),
    ("agree", "/əˈɡriː/", "rozi bo‘lmoq, kelishmoq", "I agree that short daily sessions work best."),
    ("disagree", "/ˌdɪsəˈɡriː/", "rozi bo‘lmaslik, qarshi fikrda bo‘lmoq", "They disagreed on the best way to schedule tasks."),
    ("discuss", "/dɪˈskʌs/", "muhokama qilmoq", "Let’s discuss the plan after the lesson."),
    ("conversation", "/ˌkɒnvəˈseɪʃn/", "suhbat, muloqot", "We had a helpful conversation about study habits."),
    ("communicate", "/kəˈmjuːnɪkeɪt/", "muloqot qilmoq, bog‘lanmoq", "Clear notes help you communicate more accurately."),
    ("message", "/ˈmesɪdʒ/", "xabar", "Leave a short message if I miss your call."),
    ("call", "/kɔːl/", "qo‘ng‘iroq qilmoq, chaqirmoq", "I will give you a call once I land."),
    ("text", "/tekst/", "matn, yozma xabar yubormoq", "Send me a quick text when you are ready."),
    ("email", "/ˈiːmeɪl/", "elektron pochta / xat yubormoq", "Check your email for the confirmation details."),
    ("reply", "/rɪˈplaɪ/", "javob bermoq", "She replied to my question within minutes."),
    ("remind", "/rɪˈmaɪnd/", "eslatmoq", "Please remind me to review the verbs tonight."),
    ("invite", "/ɪnˈvaɪt/", "taklif qilmoq", "They invited us to join the practice group."),
    ("accept", "/əkˈsept/", "qabul qilmoq, rozi bo‘lmoq", "He accepted the invitation with pleasure."),
    ("decline", "/dɪˈklaɪn/", "rad etmoq, pasaymoq", "She politely declined the extra task."),
    ("prepare", "/prɪˈpeər/", "tayyorlanmoq, tayyorlamoq", "Prepare your questions before the meeting starts."),
    ("pack", "/pæk/", "yig‘ishtirmoq, joylamoq", "Pack only what you need for a two-day trip."),
    ("bring", "/brɪŋ/", "olib kelmoq", "Bring your notebook to the study session."),
    ("check", "/tʃek/", "tekshirmoq", "Always check the spelling before sending."),
    ("ticket", "/ˈtɪkɪt/", "chipta", "Keep your ticket handy during the journey."),
    ("hotel", "/həʊˈtel/", "mehmonxona", "We stayed at a quiet hotel near the station."),
    ("accommodation", "/əˌkɒməˈdeɪʃn/", "turar joy, yashash joyi", "Book accommodation early during peak season."),
    ("sightseeing", "/ˈsaɪtsiːɪŋ/", "diqqatga sazovor joylarni ko‘rish", "We spent the morning sightseeing in the old town."),
    ("exciting", "/ɪkˈsaɪtɪŋ/", "qiziqarli, hayajonli", "Learning new expressions every day is exciting."),
    ("budget", "/ˈbʌdʒɪt/", "byudjet, mablag‘ rejasi", "Set a clear budget before planning a long trip."),
    ("expense", "/ɪkˈspens/", "xarajat", "Keep track of daily expenses during travel."),
    ("affordable", "/əˈfɔːdəbl/", "hamyonbop, cho‘ntakbop", "We found an affordable room near the center."),
    ("reliable", "/rɪˈlaɪəbl/", "ishonchli", "Choose a reliable connection for remote work."),
    ("efficient", "/ɪˈfɪʃnt/", "samarali, tejamkor", "Short daily reviews are efficient for memory."),
    ("urgent", "/ˈɜːdʒənt/", "shoshilinch, kechiktirib bo‘lmaydigan", "Please reply if the matter is urgent."),
    ("priority", "/praɪˈɒrəti/", "ustuvorlik, birinchi navbatdagi ish", "Finishing today’s twenty words is my top priority."),
    ("deadline", "/ˈdedlaɪn/", "muddat, yakuniy vaqt", "We submitted the report before the deadline."),
    ("progress", "/ˈprəʊɡres/", "taraqqiyot, siljish", "Small daily steps lead to steady progress."),
    ("improve", "/ɪmˈpruːv/", "yaxshilamoq, rivojlantirmoq", "Listening to audio helps improve pronunciation."),
    ("practice", "/ˈpræktɪs/", "mashq qilmoq, amaliyot", "Consistent practice builds confidence in speaking."),
    ("habit", "/ˈhæbɪt/", "odat", "Studying at the same hour builds a strong habit."),
    ("focus", "/ˈfəʊkəs/", "diqqat, e’tibor qaratmoq", "Stay focused for fifteen minutes without distractions."),
    ("distraction", "/dɪˈstrækʃn/", "chalg‘ituvchi omil", "Turn off notifications to avoid distraction."),
    ("solution", "/səˈluːʃn/", "yechim, hal qilish yo‘li", "Testing locally helped us find a quick solution."),
    ("problem", "/ˈprɒbləm/", "muammo, masala", "Every error shows us what problem to fix next."),
    ("decision", "/dɪˈsɪʒn/", "qaror", "Making a clear decision saves time later."),
    ("choice", "/tʃɔɪs/", "tanlov", "You have a choice between quiz and spelling practice."),
    ("option", "/ˈɒpʃn/", "variant, imkoniyat", "Check all options before choosing an answer."),
    ("result", "/rɪˈzʌlt/", "natija", "Good results come from regular effort."),
    ("success", "/səkˈses/", "muvaffaqiyat", "Patience and repetition are keys to success."),
    ("mistake", "/mɪˈsteɪk/", "xato, yanglishish", "Don’t worry about making a mistake while learning."),
    ("correct", "/kəˈrekt/", "to‘g‘ri, to‘g‘rilamoq", "Correct spelling matters in written communication."),
    ("explain", "/ɪkˈspleɪn/", "tushuntirmoq, izohlamoq", "Can you explain how this feature works?"),
    ("understand", "/ˌʌndəˈstænd/", "tushunmoq", "Once you understand the rule, it becomes easy."),
    ("remember", "/rɪˈmembər/", "eslamoq, yodda tutmoq", "Reviewing every three days helps you remember longer."),
    ("forget", "/fəˈɡet/", "unutmoq", "It is normal to forget a word and see it again."),
    ("pronounce", "/prəˈnaʊns/", "talaffuz qilmoq", "Listen carefully to how native speakers pronounce it."),
    ("meaning", "/ˈmiːnɪŋ/", "ma’no, mazmun", "Look up the meaning of unfamiliar words in context."),
    ("sentence", "/ˈsentəns/", "gap, jumla", "Use each new word in a simple sentence."),
    ("phrase", "/freɪz/", "ibora, so‘z birikmasi", "Learn common phrases instead of isolated words only."),
    ("question", "/ˈkwestʃən/", "savol", "Ask a clear question if something is unclear."),
    ("answer", "/ˈɑːnsər/", "javob, javob bermoq", "Read the prompt carefully before you answer."),
    ("request", "/rɪˈkwest/", "so‘rov, iltimos", "We received your request and will process it soon."),
    ("support", "/səˈpɔːrt/", "qo‘llab-quvvatlash, yordam", "Team support is available whenever you need help."),
    ("available", "/əˈveɪləbl/", "mavjud, bo‘sh", "Let me know when you are available for a call."),
    ("necessary", "/ˈnesəsəri/", "zarur, kerakli", "Backup copies are necessary for important data."),
    ("useful", "/ˈjuːsfl/", "foydali, asqatadigan", "Short examples make new vocabulary much more useful."),
    ("important", "/ɪmˈpɔːtnt/", "muhim, ahamiyatli", "Consistency is more important than speed."),
    ("simple", "/ˈsɪmpl/", "oddiy, sodda", "Start with a simple workflow and expand step by step."),
    ("complex", "/ˈkɒmpleks/", "murakkab", "Break a complex task into smaller pieces."),
    ("clear", "/klɪər/", "tiniq, aniq", "Keep your instructions clear and concise."),
    ("accurate", "/ˈækjərət/", "aniq, to‘g‘ri", "Accurate data keeps your progress tracking reliable."),
    ("common", "/ˈkɒmən/", "keng tarqalgan, odatiy", "Focus on common words that appear often in speech."),
    ("rare", "/reər/", "kam uchraydigan, noyob", "Rare words can wait until core vocabulary is solid."),
    ("local", "/ˈləʊkl/", "mahalliy", "Test the feature locally before pushing to production."),
    ("global", "/ˈɡləʊbl/", "global, xalqaro", "English is widely used in global communication."),
    ("public", "/ˈpʌblɪk/", "ommaviy, jamoat", "Keep private keys out of public repositories."),
    ("private", "/ˈpraɪvət/", "shaxsiy, maxfiy", "This bot is set up for your private daily study."),
    ("free", "/friː/", "bepul, erkin", "You can start on a free tier and upgrade if needed."),
]

# Fe’llarning 3 shakli: (v1_base, v2_past, v3_participle, uz_meaning, example_v2_v3)
VERBS_DATA = [
    ("be", "was / were", "been", "bo‘lmoq", "Yesterday she was busy; she has been there before."),
    ("become", "became", "become", "bo‘lmoq, aylanmoq", "He became fluent after months of daily practice."),
    ("begin", "began", "begun", "boshlamoq", "The session began on time and has already begun."),
    ("break", "broke", "broken", "sindirmoq, buzmoq", "Someone broke the rule; the glass was broken."),
    ("bring", "brought", "brought", "olib kelmoq", "She brought her notes and brought them to class."),
    ("build", "built", "built", "qurmoq", "They built a solid habit and built strong skills."),
    ("buy", "bought", "bought", "sotib olmoq", "We bought a dictionary and bought a notebook."),
    ("choose", "chose", "chosen", "tanlamoq", "He chose twenty words and was chosen first."),
    ("come", "came", "come", "kelmoq", "She came early and has come prepared."),
    ("do", "did", "done", "bajarmoq, qilmoq", "I did the exercise and have done all tasks."),
    ("drink", "drank", "drunk", "ichmoq", "He drank water before the study block."),
    ("drive", "drove", "driven", "haydamoq", "They drove through the night to reach early."),
    ("eat", "ate", "eaten", "yemoq", "We ate dinner and have eaten already."),
    ("fall", "fell", "fallen", "yiqilmoq, tushmoq", "Temperatures fell sharply after sunset."),
    ("feel", "felt", "felt", "his qilmoq", "I felt more confident after the review."),
    ("find", "found", "found", "topmoq", "She found a clear example for the new word."),
    ("forget", "forgot", "forgotten", "unutmoq", "Don’t let useful words be forgotten."),
    ("get", "got", "got / gotten", "olmoq, erishmoq", "He got a high score on the vocabulary quiz."),
    ("give", "gave", "given", "bermoq", "The guide gave practical tips for speaking."),
    ("go", "went", "gone / been", "bormoq", "We went to the library and have been there."),
    ("grow", "grew", "grown", "o‘smoq, rivojlanmoq", "Your vocabulary has grown steadily."),
    ("have", "had", "had", "ega bo‘lmoq", "She had enough time to finish the review."),
    ("hear", "heard", "heard", "eshitmoq", "I heard the pronunciation clearly in the audio."),
    ("keep", "kept", "kept", "saqlamoq", "Keep a short list of tricky verbs."),
    ("know", "knew", "known", "bilmoq", "Now you knew the rule; it is well known."),
    ("learn", "learned / learnt", "learned / learnt", "o‘rganmoq", "She learned twenty new words today."),
    ("leave", "left", "left", "ketmoq, qoldirmoq", "The train left on schedule."),
    ("lose", "lost", "lost", "yo‘qotmoq", "Don’t lose track of your three-day reviews."),
    ("make", "made", "made", "yasamoq, qilmoq", "He made a clear study schedule."),
    ("meet", "met", "met", "uchrashmoq", "We met at the station before noon."),
    ("pay", "paid", "paid", "to‘lamoq", "Attention paid daily brings lasting results."),
    ("put", "put", "put", "qo‘ymoq", "She put the flashcards on her desk."),
    ("read", "read /red/", "read /red/", "o‘qimoq", "I read the example aloud twice."),
    ("ride", "rode", "ridden", "minmoq, yurmoq", "He rode his bike to work every morning."),
    ("run", "ran", "run", "yugurmoq, yuritmoq", "She ran through the quiz in two minutes."),
    ("say", "said", "said", "aytmoq, demoq", "The speaker said the phrase slowly."),
    ("see", "saw", "seen", "ko‘rmoq", "Have you seen how the 3-day review works?"),
    ("sell", "sold", "sold", "sotmoq", "They sold out all tickets before noon."),
    ("send", "sent", "sent", "yubormoq", "I sent the confirmation message earlier."),
    ("speak", "spoke", "spoken", "gapirmoq", "Clear English is spoken in the recording."),
    ("spend", "spent", "spent", "sarflamoq", "She spent twenty minutes on daily vocabulary."),
    ("take", "took", "taken", "olmoq", "Take notes while listening to the audio."),
    ("teach", "taught", "taught", "o‘rgatmoq", "Practice taught us to review every three days."),
    ("tell", "told", "told", "aytib bermoq", "He told us the exact departure time."),
    ("think", "thought", "thought", "o‘ylamoq", "Think carefully before choosing the verb form."),
    ("understand", "understood", "understood", "tushunmoq", "Once understood, the pattern is easy to recall."),
    ("wake", "woke", "woken", "uyg‘onmoq", "I woke up early and started reviewing."),
    ("wear", "wore", "worn", "kiymoq", "She wore a warm coat for the trip."),
    ("win", "won", "won", "yutmoq, g‘olib bo‘lmoq", "Steady preparation helps you win."),
    ("write", "wrote", "written", "yozmoq", "Write each new verb form in a sentence."),
]


def init_db(db_path: str = "words.db", target_total: int = 10000):
    conn = sqlite3.connect(db_path)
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

    cur.execute("SELECT COUNT(*) FROM words")
    existing_words = cur.fetchone()[0]
    if existing_words < target_total:
        rows = []
        for i in range(existing_words, target_total):
            en, ipa, uz, ex = CORE_WORDS[i % len(CORE_WORDS)]
            rows.append((en, ipa, uz, ex))
        cur.executemany(
            "INSERT INTO words (en, ipa, uz, example) VALUES (?, ?, ?, ?)",
            rows,
        )

    cur.execute("SELECT COUNT(*) FROM verbs")
    existing_verbs = cur.fetchone()[0]
    if existing_verbs == 0:
        cur.executemany(
            "INSERT INTO verbs (v1, v2, v3, uz, example) VALUES (?, ?, ?, ?, ?)",
            VERBS_DATA,
        )

    conn.commit()
    cur.execute("SELECT COUNT(*) FROM words")
    total_w = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM verbs")
    total_v = cur.fetchone()[0]
    conn.close()
    print(f"Baza tayyor! So‘zlar: {total_w} ta | Fe’llar (V1-V2-V3): {total_v} ta")


if __name__ == "__main__":
    init_db()