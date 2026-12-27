import os
import sqlite3

from dictionary import FORCED, WORDS
from nlp import lemma_phrase
from templates import KIND_NAMES, TEMPLATES

DB_FILE = "budget.db"


def connect():
    # открываем (или создаём) файл базы данных
    return sqlite3.connect(DB_FILE)


def archive_old_database():
    # если файл базы создан старой версией бота, переименовываем его (данные не теряются)
    if not os.path.exists(DB_FILE):
        return
    con = sqlite3.connect(DB_FILE)
    cur = con.cursor()
    cur.execute("PRAGMA table_info(user)")
    columns = [row[1] for row in cur.fetchall()]
    con.close()
    if len(columns) > 0 and "id_tone" not in columns:
        number = 1
        while os.path.exists(f"budget_old_{number}.db"):
            number += 1
        os.rename(DB_FILE, f"budget_old_{number}.db")
        print(f"Старая база сохранена как budget_old_{number}.db, создана новая.")


def create_tables():
    archive_old_database()
    con = connect()
    cur = con.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS tone (
        id_tone INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE
    );

    CREATE TABLE IF NOT EXISTS message_kind (
        id_kind INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS message_template (
        id_template INTEGER PRIMARY KEY AUTOINCREMENT,
        id_kind INTEGER NOT NULL REFERENCES message_kind(id_kind),
        id_tone INTEGER NOT NULL REFERENCES tone(id_tone),
        text TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS user (
        id_user INTEGER PRIMARY KEY,
        id_tone INTEGER NOT NULL DEFAULT 1 REFERENCES tone(id_tone),
        show_daily_limit INTEGER NOT NULL DEFAULT 1,
        reg_date TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS threshold (
        id_threshold INTEGER PRIMARY KEY AUTOINCREMENT,
        percent INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS period (
        id_period INTEGER PRIMARY KEY AUTOINCREMENT,
        id_user INTEGER NOT NULL REFERENCES user(id_user),
        id_threshold INTEGER REFERENCES threshold(id_threshold),
        budget REAL NOT NULL,
        start_date TEXT NOT NULL,
        end_date TEXT NOT NULL,
        summary_sent INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS category (
        id_category INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        id_user INTEGER REFERENCES user(id_user)
    );

    CREATE TABLE IF NOT EXISTS category_limit (
        id_limit INTEGER PRIMARY KEY AUTOINCREMENT,
        id_user INTEGER NOT NULL REFERENCES user(id_user),
        id_category INTEGER NOT NULL REFERENCES category(id_category),
        limit_sum REAL NOT NULL
    );

    CREATE TABLE IF NOT EXISTS expense (
        id_expense INTEGER PRIMARY KEY AUTOINCREMENT,
        id_period INTEGER NOT NULL REFERENCES period(id_period),
        id_category INTEGER REFERENCES category(id_category),
        word TEXT NOT NULL,
        amount REAL NOT NULL,
        created TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS common_word (
        id_word INTEGER PRIMARY KEY AUTOINCREMENT,
        id_category INTEGER NOT NULL REFERENCES category(id_category),
        word TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS user_word (
        id_word INTEGER PRIMARY KEY AUTOINCREMENT,
        id_user INTEGER NOT NULL REFERENCES user(id_user),
        id_category INTEGER NOT NULL REFERENCES category(id_category),
        word TEXT NOT NULL
    );
    """)

    # тоны сообщений (номера не меняются: 1 мягкий, 2 строгий, 3 выключено)
    for name in ["мягкий", "строгий", "выключено"]:
        cur.execute("INSERT OR IGNORE INTO tone (name) VALUES (?)", (name,))

    # общие категории (id_user пустой), повторный запуск ничего не дублирует
    general = ["Продукты", "Кафе", "Транспорт", "Учёба", "Развлечения", "Красота и уход",
               "Одежда", "Подарки", "Другое"]
    for name in general:
        cur.execute(
            "INSERT INTO category (name) SELECT ? WHERE NOT EXISTS "
            "(SELECT 1 FROM category WHERE name = ? AND id_user IS NULL)",
            (name, name),
        )

    cur.execute("SELECT COUNT(*) FROM threshold")
    if cur.fetchone()[0] == 0:
        cur.execute("INSERT INTO threshold (percent) VALUES (30)")
        cur.execute("INSERT INTO threshold (percent) VALUES (10)")

    # общий словарь берём из файла dictionary.py: слова приводятся к начальной форме,
    # а если слово есть в нескольких категориях, остаётся первая (или та, что указана в FORCED)
    cur.execute("SELECT name, id_category FROM category WHERE id_user IS NULL")
    category_ids = {name: id_cat for name, id_cat in cur.fetchall()}
    assigned = {}
    for phrase, cat_name in FORCED.items():
        assigned[lemma_phrase(phrase)] = cat_name
    for cat_name, items in WORDS.items():
        for item in items:
            if any(ch.isdigit() for ch in item):
                continue
            key = lemma_phrase(item)
            if key != "" and key not in assigned:
                assigned[key] = cat_name
    cur.execute("DELETE FROM common_word")
    rows = []
    for key, cat_name in assigned.items():
        rows.append((category_ids[cat_name], key))
    cur.executemany("INSERT INTO common_word (id_category, word) VALUES (?, ?)", rows)

    # виды сообщений и шаблоны (тексты из файла templates.py, заполняются заново при каждом запуске)
    for code, name in KIND_NAMES.items():
        cur.execute("INSERT OR IGNORE INTO message_kind (code, name) VALUES (?, ?)", (code, name))
    cur.execute("DELETE FROM message_template")
    for code, by_tone in TEMPLATES.items():
        cur.execute("SELECT id_kind FROM message_kind WHERE code = ?", (code,))
        id_kind = cur.fetchone()[0]
        for tone_name, texts in by_tone.items():
            cur.execute("SELECT id_tone FROM tone WHERE name = ?", (tone_name,))
            id_tone = cur.fetchone()[0]
            for text in texts:
                cur.execute(
                    "INSERT INTO message_template (id_kind, id_tone, text) VALUES (?, ?, ?)",
                    (id_kind, id_tone, text),
                )

    con.commit()
    con.close()
