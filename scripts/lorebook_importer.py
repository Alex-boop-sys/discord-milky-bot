"""Импорт записей из lorebook.txt в соседнюю базу lorebook.db."""

import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent

DB_FILENAME = PROJECT_DIR / "data" / "lorebook.db"
TXT_FILENAME = BASE_DIR / "lorebook.txt"
LOG_FILENAME = BASE_DIR / "lorebook_import.log"

DEFAULT_PRIORITY = 50

SUPPORTED_DYNAMIC_PROVIDERS = {"current_datetime"}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(BASE_DIR / LOG_FILENAME, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("LorebookImporter")


class ImportError(Exception):
    """Ошибка проверки или импорта Lorebook."""


def normalize_trigger(value: str) -> str:
    return value.strip().casefold()


def read_records(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig")
    blocks = []
    current = []

    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            if current:
                blocks.append(current)
                current = []
            continue
        current.append((line_number, line.strip()))

    if current:
        blocks.append(current)

    if not blocks:
        raise ImportError("TXT-файл пуст.")

    records = []
    seen_titles = set()
    seen_triggers = set()

    for number, block in enumerate(blocks, start=1):
        if len(block) not in (3, 5):
            raise ImportError(
                f"Запись №{number}: ожидалось 3 строки для static "
                f"или 5 строк для dynamic, получено {len(block)}."
            )

        expected = ["Название", "Триггеры", "Данные"]
        if len(block) == 5:
            expected += ["Тип", "Источник"]

        values = {}
        for (line_number, line), field in zip(block, expected):
            prefix = field + ":"
            if not line.startswith(prefix):
                raise ImportError(
                    f"Строка {line_number}: ожидалось '{prefix}', получено '{line}'."
                )
            values[field] = line[len(prefix) :].strip()

        title = values["Название"]
        content = values["Данные"]
        entry_type = values.get("Тип", "static").casefold()
        provider = values.get("Источник") or None

        if not title:
            raise ImportError(f"Запись №{number}: пустое название.")
        if entry_type not in {"static", "dynamic"}:
            raise ImportError(f"Запись '{title}': неизвестный тип '{entry_type}'.")
        if entry_type == "static" and not content:
            raise ImportError(f"Запись '{title}': пустые данные для static.")
        if entry_type == "static" and provider:
            raise ImportError(
                f"Запись '{title}': у static-записи не должно быть источника."
            )
        if entry_type == "dynamic":
            if not provider:
                raise ImportError(
                    f"Запись '{title}': для dynamic-записи нужен источник."
                )
            if provider not in SUPPORTED_DYNAMIC_PROVIDERS:
                raise ImportError(
                    f"Запись '{title}': неизвестный источник '{provider}'. "
                    f"Поддерживаются: {', '.join(sorted(SUPPORTED_DYNAMIC_PROVIDERS))}."
                )

        normalized_title = title.casefold()
        if normalized_title in seen_titles:
            raise ImportError(f"Повторяется название '{title}' в TXT.")
        seen_titles.add(normalized_title)

        triggers = []
        for raw in values["Триггеры"].split(","):
            trigger = raw.strip()
            if not trigger:
                raise ImportError(f"Запись '{title}': обнаружен пустой триггер.")
            normalized = normalize_trigger(trigger)
            if normalized in seen_triggers:
                raise ImportError(
                    f"Триггер '{trigger}' повторяется в TXT "
                    "или принадлежит другой записи."
                )
            seen_triggers.add(normalized)
            triggers.append((trigger, normalized))

        records.append(
            {
                "title": title,
                "content": content,
                "entry_type": entry_type,
                "provider": provider,
                "triggers": triggers,
            }
        )

    return records


def check_database(conn: sqlite3.Connection):
    required = {
        "lore_entries": {
            "id",
            "title",
            "content",
            "enabled",
            "priority",
            "entry_type",
            "provider",
        },
        "lore_triggers": {
            "id",
            "entry_id",
            "trigger_text",
            "normalized_trigger",
        },
    }

    for table, expected_columns in required.items():
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            raise ImportError(f"В базе отсутствует таблица '{table}'.")

        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        missing = expected_columns - columns
        if missing:
            raise ImportError(
                f"В таблице '{table}' отсутствуют столбцы: "
                f"{', '.join(sorted(missing))}."
            )


def check_duplicates(conn: sqlite3.Connection, records: list[dict]):
    titles = {
        row[0].casefold() for row in conn.execute("SELECT title FROM lore_entries")
    }
    triggers = {
        row[0] for row in conn.execute("SELECT normalized_trigger FROM lore_triggers")
    }

    for record in records:
        if record["title"].casefold() in titles:
            raise ImportError(f"Запись '{record['title']}' уже существует в базе.")
        for trigger, normalized in record["triggers"]:
            if normalized in triggers:
                raise ImportError(f"Триггер '{trigger}' уже существует в базе.")


def create_backup(db_path: Path):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = db_path.with_name(
        f"{db_path.stem}_backup_{timestamp}{db_path.suffix}"
    )

    source = sqlite3.connect(db_path)
    backup = sqlite3.connect(backup_path)
    try:
        source.backup(backup)
    finally:
        backup.close()
        source.close()

    logger.info("Создана резервная копия: %s", backup_path.name)


def import_records(conn: sqlite3.Connection, records: list[dict]):
    try:
        conn.execute("BEGIN IMMEDIATE")

        for record in records:
            cursor = conn.execute(
                """
                INSERT INTO lore_entries
                    (title, content, enabled, priority, entry_type, provider)
                VALUES (?, ?, 1, ?, ?, ?)
                """,
                (
                    record["title"],
                    record["content"],
                    DEFAULT_PRIORITY,
                    record["entry_type"],
                    record["provider"],
                ),
            )
            entry_id = cursor.lastrowid

            for trigger, normalized in record["triggers"]:
                conn.execute(
                    """
                    INSERT INTO lore_triggers
                        (entry_id, trigger_text, normalized_trigger)
                    VALUES (?, ?, ?)
                    """,
                    (entry_id, trigger, normalized),
                )

            logger.info(
                "Добавлена запись '%s' (ID %s, тип %s, триггеров %s).",
                record["title"],
                entry_id,
                record["entry_type"],
                len(record["triggers"]),
            )

        conn.commit()
    except Exception:
        conn.rollback()
        raise


def main():
    conn = None
    try:
        # Поддерживаем оба варианта: база рядом со скриптом либо
        # стандартное расположение базы Milky в папке data/.
        local_db_path = BASE_DIR / DB_FILENAME
        project_db_path = BASE_DIR / "data" / DB_FILENAME
        db_path = local_db_path if local_db_path.is_file() else project_db_path
        txt_path = BASE_DIR / TXT_FILENAME

        if not db_path.is_file():
            raise ImportError(
                f"Не найден файл базы: {local_db_path} или {project_db_path}"
            )
        if not txt_path.is_file():
            raise ImportError(f"Не найден файл данных: {TXT_FILENAME}")

        logger.info("Чтение %s", TXT_FILENAME)
        records = read_records(txt_path)
        logger.info("Найдено записей: %s", len(records))

        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON")

        check_database(conn)
        check_duplicates(conn, records)
        logger.info("Проверки пройдены.")

        create_backup(db_path)
        import_records(conn, records)

        logger.info("Импорт успешно завершён. Добавлено: %s", len(records))
    except Exception as exc:
        logger.exception("Импорт остановлен: %s", exc)
        sys.exit(1)
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    main()
