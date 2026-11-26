import json
import sqlite3

DB_PATH = "words.db"


def import_from_json(json_file: str):
    with open(json_file, "r", encoding="utf-8") as f:
        items = json.load(f)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("SELECT LOWER(TRIM(en)) FROM words")
    existing = {row[0] for row in cur.fetchall() if row[0]}

    new_rows = []
    skipped = 0
    for x in items:
        en = x["en"].strip()
        key = en.lower()
        if not key or key in existing:
            skipped += 1
            continue
        existing.add(key)
        new_rows.append((en, x["ipa"].strip(), x["uz"].strip(), x["example"].strip()))

    cur.executemany(
        "INSERT INTO words (en, ipa, uz, example) VALUES (?, ?, ?, ?)",
        new_rows,
    )
    conn.commit()

    cur.execute("SELECT COUNT(*) FROM words")
    total = cur.fetchone()[0]
    conn.close()
    print(f"Qo‘shildi: {len(new_rows)} ta | O‘tkazib yuborildi (bor edi): {skipped} ta | Bazada jami: {total}")


if __name__ == "__main__":
    import_from_json("words_part.json")