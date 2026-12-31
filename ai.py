"""AI-помощник через бесплатные модели OpenRouter. Telegram здесь не используется."""
import asyncio
import logging
import re
from datetime import datetime, timedelta
from html import escape

import httpx

import config
import db
import habits
import parsing
import reminders

log = logging.getLogger(__name__)

API = "https://openrouter.ai/api/v1"
TIMEOUT = 40                    # секунд на один запрос
MAX_TRIES = 3                   # моделей на один вопрос
DAY_LIMIT = 45                  # у бесплатного аккаунта около 50 запросов в день
CACHE_FOR = timedelta(hours=12)
PREFERRED = ("deepseek", "qwen", "llama", "gemma", "mistral")
NOT_CHAT = ("guard", "embed", "rerank")  # бесплатные, но на вопросы не отвечают
HISTORY = 6                     # сообщений, вопросы и ответы вместе
IDLE = timedelta(hours=2)
MAX_QUESTION = 2000
MAX_ANSWER = 3500
MAX_CONTEXT = 2500
MAX_LINES = 12                  # строк в одном разделе контекста

PREFIX = "🤖 "
OFF = "🤖 AI не подключён: нужен ключ OPENROUTER_API_KEY."
LIMIT = "🤖 На сегодня лимит вопросов исчерпан, завтра продолжим."
FAILED = "🤖 Модели сейчас не отвечают, попробуй через пару минут."
PROMPT = "Спроси что-нибудь, например: что мне сегодня важнее?"
FORGOT = "🤖 Разговор забыл, начнём заново."

SYSTEM = (
    "Ты Хафиз, личный помощник по задачам, привычкам и планированию времени. "
    "Твой хозяин — мусульманин, живёт в Алматы. Отвечай по-русски, коротко (до 8 строк), "
    "конкретно и по-доброму, обычным текстом без Markdown. Опирайся на данные ниже, "
    "предлагай конкретное время и шаги. Не придумывай задач и дел, которых там нет. "
    "Не давай фетв и религиозных постановлений: по вопросам фикха советуй спросить знающего учёного. "
    "Не называй и не обсуждай количество зикра сверх нормы."
)

WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
STATUSES = {"done": "сделано", "missed": "не сделано", "skipped": "пропуск"}

_models: tuple[datetime, list[str]] | None = None  # (когда получили, список)


def enabled() -> bool:
    return bool(config.OPENROUTER_API_KEY)


# ---------- контекст ----------

def _section(title: str, lines: list[str]) -> list[str]:
    if not lines:
        return [f"{title}: нет"]
    more = [f"…и ещё {len(lines) - MAX_LINES}"] if len(lines) > MAX_LINES else []
    return [f"{title}:", *lines[:MAX_LINES], *more]


def _habit_line(habit: habits.Habit, mark: habits.Mark | None, today) -> str:
    status = STATUSES.get(mark.status if mark else None, "ещё не отмечено")
    line = f"- {habit.at:%H:%M} {parsing.shorten(habit.title, 60)} — {status}"
    if habit.target:
        line += f", счётчик {min(mark.count if mark else 0, habit.target)}/{habit.target}"
    streak = habits.streak(habits.marks_of(habit.id), today)
    if streak > 1:
        line += f", серия {streak}"
    return line


def build_context(now: datetime) -> str:
    """Что модели знать о сегодняшнем дне: дела, просроченное и задачи на неделю."""
    now = now.astimezone(config.TZ)
    today = now.date()
    tasks = sorted(
        (reminders.state_from_row(row) for row in db.tasks_for_reminders()), key=lambda t: t.deadline
    )

    overdue = []
    for task in reminders.overdue_tasks(tasks, now):
        deadline = task.deadline.astimezone(config.TZ)
        days = (today - deadline.date()).days
        age = f"{days} {parsing.plural(days, ('день', 'дня', 'дней'))}" if days else "с сегодняшнего дня"
        overdue.append(f"- {parsing.shorten(task.title, 60)} (срок {deadline:%d.%m %H:%M}, просрочено {age})")

    upcoming = []
    for task in tasks:
        deadline = task.deadline.astimezone(config.TZ)
        if deadline <= now or (deadline.date() - today).days > 7:
            continue
        day = "сегодня" if deadline.date() == today else f"{deadline:%d.%m} {WEEKDAYS[deadline.weekday()]}"
        upcoming.append(f"- {day} {deadline:%H:%M} {parsing.shorten(task.title, 60)}")

    lines = [
        f"Сейчас: {WEEKDAYS[today.weekday()]}, {today:%d.%m.%Y}, {now:%H:%M} (Алматы)",
        *_section("Дела расписания на сегодня",
                  [_habit_line(h, m, today) for h, m in habits.day_items(today)]),
        *_section("Просроченные задачи", overdue),
        *_section("Задачи на сегодня и 7 дней", upcoming),
    ]
    text = "\n".join(lines)
    if len(text) > MAX_CONTEXT:
        text = text[:MAX_CONTEXT].rsplit("\n", 1)[0]
    return text


# ---------- память разговора ----------

def recall(user_data: dict, now: datetime) -> list[dict]:
    """Прошлые сообщения; после двух часов тишины разговор начинается заново."""
    last = user_data.get("ai_at")
    if last is not None and now - last > IDLE:
        forget(user_data)
    return list(user_data.get("ai_history", []))


def remember(user_data: dict, question: str, answer: str, now: datetime) -> None:
    history = user_data.get("ai_history", []) + [
        {"role": "user", "content": question}, {"role": "assistant", "content": answer}
    ]
    user_data["ai_history"] = history[-HISTORY:]
    user_data["ai_at"] = now


def forget(user_data: dict) -> None:
    user_data.pop("ai_history", None)
    user_data.pop("ai_at", None)


# ---------- лимит ----------

def used_today(now: datetime) -> int:
    if db.get_meta("ai_day") != now.astimezone(config.TZ).date().isoformat():
        return 0
    return int(db.get_meta("ai_count") or 0)


def count_request(now: datetime) -> None:
    used = used_today(now)
    db.set_meta("ai_day", now.astimezone(config.TZ).date().isoformat())
    db.set_meta("ai_count", str(used + 1))


# ---------- OpenRouter ----------

async def request_json(method: str, url: str, headers: dict | None = None, body: dict | None = None) -> dict:
    """Единственное место, где ходим в сеть; в тестах подменяется."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.request(method, url, headers=headers, json=body)
        response.raise_for_status()
        return response.json()


def free_models(payload: dict) -> list[str]:
    """Бесплатные модели из ответа /models, сначала предпочтительные."""
    ids = [
        model["id"] for model in payload.get("data", [])
        if model.get("id", "").endswith(":free") and not any(word in model["id"] for word in NOT_CHAT)
    ]

    def rank(model_id: str) -> int:
        return next((i for i, name in enumerate(PREFERRED) if name in model_id), len(PREFERRED))

    return sorted(ids, key=rank)  # внутри группы порядок OpenRouter сохраняется


async def get_models(now: datetime) -> list[str]:
    global _models
    if config.OPENROUTER_MODELS:
        return list(config.OPENROUTER_MODELS)
    if _models is not None and now - _models[0] < CACHE_FOR:
        return _models[1]
    try:
        found = free_models(await request_json("GET", f"{API}/models"))
    except Exception as error:  # сеть, статус, неожиданный ответ
        log.warning("Не удалось получить список моделей: %s", type(error).__name__)
        found = []
    if not found:
        return _models[1] if _models else []  # лучше старый список, чем никакого
    _models = (now, found)
    return found


async def complete(model: str, messages: list[dict]) -> str:
    """Ответ модели без размышлений вслух; пустая строка — ответа нет."""
    data = await asyncio.wait_for(
        request_json(
            "POST", f"{API}/chat/completions",
            headers={
                "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
                "HTTP-Referer": "https://t.me/hafiz_tasks_bot",
                "X-Title": "Hafiz",
            },
            body={"model": model, "messages": messages},
        ),
        TIMEOUT,
    )
    content = data["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?(</think>|$)", "", content, flags=re.DOTALL).strip()


async def ask(question: str, user_data: dict, now: datetime) -> str:
    """Готовый текст ответа для Telegram (HTML). Ошибки превращаются в понятные сообщения."""
    if not enabled():
        return OFF
    question = question.strip()[:MAX_QUESTION]
    if used_today(now) >= DAY_LIMIT:
        return LIMIT
    messages = [
        {"role": "system", "content": f"{SYSTEM}\n\n{build_context(now)}"},
        *recall(user_data, now),
        {"role": "user", "content": question},
    ]
    for model in (await get_models(now))[:MAX_TRIES]:
        if used_today(now) >= DAY_LIMIT:  # каждая попытка тратит дневную квоту
            return LIMIT
        count_request(now)
        try:
            answer = await complete(model, messages)
        except Exception as error:  # в лог только тип: в запросе лежит ключ
            log.warning("Модель %s не ответила: %s", model, type(error).__name__)
            continue
        if not answer:
            continue
        remember(user_data, question, answer, now)
        return PREFIX + escape(answer[:MAX_ANSWER - len(PREFIX)], quote=False)
    return FAILED
