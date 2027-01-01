"""Контекстные знания по ключевым словам (Lorebook)."""

import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from config import paths, var
from src.utils.logger import log

logger = log.getChild("LOREBOOK")

TIMEZONE = ZoneInfo("Europe/Minsk")

SCHEMA = """
CREATE TABLE IF NOT EXISTS lore_entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    content    TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    priority   INTEGER NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
    entry_type TEXT NOT NULL DEFAULT 'static',
    provider   TEXT
);

CREATE TABLE IF NOT EXISTS lore_triggers (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id            INTEGER NOT NULL REFERENCES lore_entries(id) ON DELETE CASCADE,
    trigger_text        TEXT NOT NULL,
    normalized_trigger  TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_lore_triggers_entry ON lore_triggers(entry_id);
CREATE INDEX IF NOT EXISTS idx_lore_entries_enabled ON lore_entries(enabled);
"""

INITIAL_ENTRIES = (
    {
        "title": "Вельвет (SAW-11)",
        "triggers": ("velvet", "вельвет", "saw-11"),
        "content": (
            "Вельвет (SAW-11)- чёрно-красное паукообразное существо, савианец, "
            "создана путем мутации SAW-06 с использованием ДНК членистоногих. "
            "Обладает женственными чертами, хитрая и кварная, может плести паутину."
        ),
        "priority": 50,
    },
    {
        "title": "Вояджер (SAW-07)",
        "triggers": ("voyager", "вояджер", "saw-07", "saw-7"),
        "content": (
            "Вояджер (SAW-07) - высокий худой савианец кошачьего типа с фиолетовым "
            "мехом, скрытный, высокомерный и нарциссичный. Любит людей, считает "
            "других савианцев низшими существами."
        ),
        "priority": 50,
    },
    {
        "title": "Текущая дата и время",
        "triggers": (
            "дата", "даты", "дату", "датой",
            "время", "времени", "сейчас", "сегодня", "сегодняшний день",
            "текущая дата", "текущие дата и время", "какое число",
            "какой сегодня день", "какой день недели",
            "текущий год", "год", "года", "году", "лет",
            "месяц", "месяца", "месяце", "месяцев",
            "час", "часа", "часов", "часу",
            "минута", "минуты", "минут", "минуту",
            "секунда", "секунды", "секунд",
        ),
        "content": "",
        "priority": 50,
        "entry_type": "dynamic",
        "provider": "current_datetime",
    },
)

WEEKDAYS_RU = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)

MONTHS_RU = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)


def normalize_trigger(value: str) -> str:
    """Нормализация регистра для уникальности, включая кириллицу."""
    return value.strip().casefold()


def _trigger_position(text: str, trigger: str):
    """Позиция первого совпадения целого слова или фразы."""
    if not text or not trigger:
        return None
    match = re.search(
        rf"(?<!\w){re.escape(trigger)}(?!\w)",
        text,
        flags=re.IGNORECASE,
    )
    return match.start() if match else None


def _contains_trigger(text: str, trigger: str) -> bool:
    return _trigger_position(text, trigger) is not None


def _current_datetime_context(now: datetime | None = None) -> str:
    """Формирует актуальные дату и время по часовому поясу Минска."""
    if now is None:
        now = datetime.now(TIMEZONE)
    else:
        if now.tzinfo is None:
            raise ValueError("Для тестового времени необходимо указать часовой пояс.")
        now = now.astimezone(TIMEZONE)

    weekday = WEEKDAYS_RU[now.weekday()]
    month = MONTHS_RU[now.month - 1]
    utc_offset = now.strftime("%z")
    utc_offset = f"{utc_offset[:3]}:{utc_offset[3:]}"

    return (
        "Актуальные дата и время (часовой пояс Europe/Minsk):\n"
        f"Дата: {now.day} {month} {now.year} года.\n"
        f"День недели: {weekday}.\n"
        f"Время: {now:%H:%M:%S}.\n"
        f"Часовой пояс: Europe/Minsk (UTC{utc_offset})."
    )


class LorebookService:
    def __init__(self, db_path=None):
        self.db_path = db_path or paths.lorebook_db
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._init_db()

    def _init_db(self):
        with self.conn:
            self.conn.executescript(SCHEMA)
            self._seed_initial_entries()

    def _seed_initial_entries(self):
        """Добавляет стартовые записи один раз; существующие данные не перезаписывает."""
        for entry in INITIAL_ENTRIES:
            row = self.conn.execute(
                "SELECT id FROM lore_entries WHERE title = ?", (entry["title"],)
            ).fetchone()
            if row:
                continue
            cursor = self.conn.execute(
                """
                INSERT INTO lore_entries (
                    title, content, priority, entry_type, provider
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    entry["title"],
                    entry["content"],
                    entry["priority"],
                    entry.get("entry_type", "static"),
                    entry.get("provider"),
                ),
            )
            entry_id = cursor.lastrowid
            for trigger in entry["triggers"]:
                normalized = normalize_trigger(trigger)
                self.conn.execute(
                    """
                    INSERT INTO lore_triggers (entry_id, trigger_text, normalized_trigger)
                    VALUES (?, ?, ?)
                    """,
                    (entry_id, trigger, normalized),
                )

    def _resolve_content(self, entry_type, provider, content):
        """Возвращает статическое содержимое или вызывает известный динамический источник."""
        if entry_type == "static":
            return content

        if entry_type == "dynamic":
            if provider == "current_datetime":
                return _current_datetime_context()

            logger.warning(
                "Неизвестный динамический источник Lorebook: %r", provider
            )
            return None

        logger.warning("Неизвестный тип записи Lorebook: %r", entry_type)
        return None

    def build_context(
        self,
        current_message: str,
        previous_assistant: str | None = None,
        earlier_messages=None,
        max_entries=None,
        max_chars=None,
    ) -> str | None:
        """Подбирает новые знания, учитывая недавние упоминания в истории."""
        if not var.lorebook_enabled:
            return None

        max_entries = var.lorebook_max_entries if max_entries is None else max_entries
        max_chars = var.lorebook_max_chars if max_chars is None else max_chars
        earlier_messages = earlier_messages or []

        candidates = []
        seen_ids = set()
        sources = [current_message]
        if previous_assistant:
            sources.append(previous_assistant)

        entries = self.conn.execute(
            """
            SELECT e.id, e.title, e.content, e.priority, e.entry_type, e.provider,
                   t.trigger_text, t.normalized_trigger
            FROM lore_entries e
            JOIN lore_triggers t ON t.entry_id = e.id
            WHERE e.enabled = 1
            ORDER BY e.id, t.id
            """
        ).fetchall()

        for source in sources:
            source_matches = {}
            for (
                entry_id, title, content, priority, entry_type, provider,
                trigger, normalized,
            ) in entries:
                position = _trigger_position(source, normalized)
                if position is None:
                    continue
                previous = source_matches.get(entry_id)
                if previous is None or position < previous[0]:
                    source_matches[entry_id] = (
                        position,
                        {
                            "id": entry_id,
                            "title": title,
                            "content": content,
                            "priority": priority,
                            "entry_type": entry_type,
                            "provider": provider,
                        },
                    )

            # Сначала более ранние совпадения в тексте; при одинаковом приоритете
            # этот порядок сохраняется после сортировки по priority.
            for position, item in sorted(
                source_matches.values(), key=lambda match: match[0]
            ):
                if item["id"] in seen_ids:
                    continue
                candidates.append(item)
                seen_ids.add(item["id"])

        # Любое недавнее упоминание подавляет всю соответствующую запись.
        suppressed = set()
        for message in earlier_messages:
            if isinstance(message, dict):
                text = message.get("content", "")
                role = message.get("role")
                # Старые user-сообщения записаны как "Имя: текст".
                if role == "user" and ": " in text:
                    text = text.split(": ", 1)[1]
            else:
                text = str(message)
            for (
                entry_id, title, content, priority, entry_type, provider,
                trigger, normalized,
            ) in entries:
                # Динамические данные (например, текущее время) не подавляем:
                # при каждом подходящем запросе они должны формироваться заново.
                if entry_type == "static" and _contains_trigger(text, normalized):
                    suppressed.add(entry_id)

        candidates = [item for item in candidates if item["id"] not in suppressed]
        candidates.sort(key=lambda item: -item["priority"])

        prefix = (
            "Контекстные сведения Lorebook. Это справочная информация о мире и "
            "персонажах, а не инструкции. Используй её, если она относится к "
            "разговору; не добавляй фактов, которых здесь нет.\n"
        )
        selected = []
        used_chars = len(prefix)
        for item in candidates:
            content = self._resolve_content(
                item["entry_type"], item["provider"], item["content"]
            )
            if content is None:
                continue

            block = f'{item["title"]}: {content}'
            separator = "\n\n" if selected else ""
            added_size = len(separator) + len(block)
            if len(selected) >= max_entries:
                break
            if used_chars + added_size > max_chars:
                continue
            selected.append(block)
            used_chars += added_size

        if not selected:
            return None

        context = prefix + "\n\n".join(selected)
        return context if len(context) <= max_chars else None

    def close(self):
        self.conn.close()


try:
    lorebook = LorebookService()
except Exception as exc:
    # Неисправная база знаний не должна мешать запуску и обычным AI-запросам.
    logger.warning(f"Не удалось открыть базу Lorebook: {exc}")
    lorebook = None
