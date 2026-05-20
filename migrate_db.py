"""
AAF - Migra BD existente añadiendo columnas nuevas sin perder datos.
Ejecuta: python migrate_db.py
"""
import os
import sqlite3
import sys
from dotenv import load_dotenv

load_dotenv()

DB_URL = os.environ.get("DATABASE_URL", "sqlite:///aaf.db")

# Soporta solo SQLite con prefijo sqlite:///
if DB_URL.startswith("sqlite:///"):
    DB_PATH = DB_URL.replace("sqlite:///", "")
    if not os.path.isabs(DB_PATH):
        # Flask por defecto guarda en instance/
        candidates = [
            DB_PATH,
            os.path.join("instance", DB_PATH),
            os.path.join(os.path.dirname(__file__), "instance", DB_PATH),
        ]
        for c in candidates:
            if os.path.exists(c):
                DB_PATH = c
                break
else:
    print("⚠️ Solo SQLite soportado en este migrador.")
    sys.exit(1)

if not os.path.exists(DB_PATH):
    print(f"ℹ️ No existe {DB_PATH} — se creará al iniciar la app.")
    sys.exit(0)

NEW_COLUMNS_SESSIONS = [
    ("fill_mode",            "TEXT DEFAULT 'ai'"),
    ("info_url",             "TEXT"),
    ("document_filename",    "TEXT"),
    ("source_files_json",    "TEXT"),
    ("source_text_cache",    "TEXT"),
    ("form_context",         "TEXT"),
    ("persona_description",  "TEXT"),
    ("execution_mode",       "TEXT DEFAULT 'manual'"),
    ("repetition_index",     "INTEGER DEFAULT 1"),
    ("total_repetitions",    "INTEGER DEFAULT 1"),
    ("extracted_data_json",  "TEXT"),
    ("mappings_json",        "TEXT"),
    ("automation_log",       "TEXT"),
    ("final_url",            "TEXT"),
    ("pages_processed",      "INTEGER DEFAULT 0"),
    ("error_message",        "TEXT"),
    ("form_title",           "TEXT"),
    ("form_field_count",     "INTEGER DEFAULT 0"),
    ("has_captcha",          "INTEGER DEFAULT 0"),
    ("is_multipagina",       "INTEGER DEFAULT 0"),
]

NEW_COLUMNS_FIELDS = [
    ("field_selector",      "TEXT"),
    ("field_options",       "TEXT"),
    ("mapped_value",        "TEXT"),
    ("mapping_confidence",  "TEXT"),
]


def column_exists(cur, table: str, col: str) -> bool:
    cur.execute(f"PRAGMA table_info({table})")
    return any(row[1] == col for row in cur.fetchall())


def add_missing(cur, table: str, cols: list):
    cur.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{table}'")
    if not cur.fetchone():
        print(f"ℹ️ Tabla {table} no existe aún (se creará).")
        return
    for col, ddl in cols:
        if not column_exists(cur, table, col):
            try:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
                print(f"✅ +{table}.{col}")
            except Exception as e:
                print(f"⚠️ {table}.{col}: {e}")


def main():
    print(f"📦 Migrando BD: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    add_missing(cur, "automation_sessions", NEW_COLUMNS_SESSIONS)
    add_missing(cur, "form_fields", NEW_COLUMNS_FIELDS)
    conn.commit()
    conn.close()
    print("🏁 Migración completa.")


if __name__ == "__main__":
    main()
