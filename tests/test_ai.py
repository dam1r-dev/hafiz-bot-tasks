"""AI-помощник: сеть заменена заглушкой, настоящих запросов нет."""
import asyncio
from datetime import time, timedelta
from types import SimpleNamespace

import pytest

import ai
import bot
import config
import db
import keyboards as kb
from test_bot import NOW, buttons, chat  # noqa: F401  (chat — фикстура)


class FakeRouter:
    """Вместо ai.request_json: записывает запросы и отдаёт заготовки."""

    def __init__(self):
        self.calls = []    # (метод, url, заголовки, тело)
        self.replies = []  # строка — ответ модели, исключение — ошибка
        self.models = {"data": [{"id": "x/one:free"}]}

    async def __call__(self, method, url, headers=None, body=None):
        self.calls.append((method, url, headers, body))
        if method == "GET":
            return self.models
        reply = self.replies.pop(0) if self.replies else "Начни с отчёта."
        if isinstance(reply, Exception):
            raise reply
        return {"choices": [{"message": {"content": reply}}]}

    def asked(self):
        return [body for method, _, _, body in self.calls if method == "POST"]


@pytest.fixture
def router(monkeypatch):
    fake = FakeRouter()
    monkeypatch.setattr(ai, "request_json", fake)
    monkeypatch.setattr(ai, "_models", None)
    monkeypatch.setattr(config, "OPENROUTER_MODELS", ())
    return fake


@pytest.fixture
def ai_chat(chat, router, monkeypatch):
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "test-key")
    return chat


def titles():
    return [t["title"] for t in db.list_open_tasks()]


def add_task(title, deadline):
    db.set_deadline(db.add_task(title, NOW), deadline, 0)


def test_without_key_bot_works_as_before(chat, router):
    assert chat.say("/ask что важнее?")["text"] == ai.OFF
    assert chat.say("/ask")["text"] == ai.OFF
    chat.press("ask")
    chat.say("Купить хлеб?")
    assert titles() == ["Купить хлеб?"]
    assert router.calls == []


def test_question_goes_to_ai_and_plain_text_is_task(ai_chat, router):
    router.replies = ["Сначала <отчёт> & звонок"]
    assert ai_chat.say("Что мне сегодня важнее?  ")["text"] == "🤖 Сначала &lt;отчёт&gt; &amp; звонок"
    assert titles() == []
    assert any(name == "sendChatAction" for name, _ in ai_chat.telegram.calls)
    ai_chat.say("Сдать отчёт завтра 17:00")
    assert titles() == ["Сдать отчёт"]
    assert len(router.asked()) == 1
    _, _, headers, body = router.calls[-1]
    assert headers["Authorization"] == "Bearer test-key" and headers["X-Title"] == "Hafiz"
    assert body["model"] == "x/one:free"
    assert body["messages"][0]["content"].startswith(ai.SYSTEM)


def test_pending_flows_have_priority(ai_chat, router):
    ai_chat.say("Позвонить маме")  # бот спросил дату
    ai_chat.say("когда?")
    ai_chat.press("catnew")
    ai_chat.say("Дом?")
    assert db.find_category("Дом?") is not None
    assert router.calls == []


def test_ask_alone_and_button_set_pending(ai_chat, router):
    for start in (lambda: ai_chat.say("/ask"), lambda: ai_chat.press("ask")):
        assert start()["text"] == ai.PROMPT
        assert ai_chat.say("помоги спланировать вечер")["text"].startswith("🤖 ")
    assert titles() == [] and len(router.asked()) == 2
    ai_chat.say("/ask")
    ai_chat.say(kb.MENU_LIST)  # меню отменяет ожидание
    ai_chat.say("Купить хлеб")
    assert titles() == ["Купить хлеб"]


def test_today_has_ask_button(chat):
    assert buttons(chat.say("/today"))["🤖 Спросить"] == "ask"


def test_fallback_to_next_model(ai_chat, router):
    router.models = {"data": [{"id": f"x/m{i}:free"} for i in range(5)]}
    router.replies = [TimeoutError(), "Ответ второй"]
    assert ai_chat.say("/ask что делать")["text"] == "🤖 Ответ второй"
    assert [b["model"] for b in router.asked()] == ["x/m0:free", "x/m1:free"]


def test_all_models_fail(ai_chat, router):
    router.models = {"data": [{"id": f"x/m{i}:free"} for i in range(5)]}
    router.replies = [OSError(), "  ", "<think>мысли</think>"]
    assert ai_chat.say("что делать?")["text"] == ai.FAILED
    assert len(router.asked()) == ai.MAX_TRIES
    assert titles() == []


def test_daily_limit(ai_chat, router):
    db.set_meta("ai_day", NOW.date().isoformat())
    db.set_meta("ai_count", str(ai.DAY_LIMIT - 1))
    assert ai_chat.say("раз?")["text"] == "🤖 Начни с отчёта."
    assert ai_chat.say("два?")["text"] == ai.LIMIT
    assert len(router.asked()) == 1
    assert ai.used_today(NOW + timedelta(days=1)) == 0


def test_env_models_skip_list(ai_chat, router, monkeypatch):
    monkeypatch.setattr(config, "OPENROUTER_MODELS", ("my/model:free",))
    ai_chat.say("что?")
    assert [c[0] for c in router.calls] == ["POST"]
    assert router.asked()[0]["model"] == "my/model:free"


def test_free_models_filter_and_order():
    ids = ["a/other:free", "mistralai/mistral:free", "google/gemma:free", "meta/llama:free",
           "meta/llama-guard:free", "qwen/qwen:free", "deepseek/paid", "deepseek/r1:free"]
    assert ai.free_models({"data": [{"id": i} for i in ids]}) == [
        "deepseek/r1:free", "qwen/qwen:free", "meta/llama:free", "google/gemma:free",
        "mistralai/mistral:free", "a/other:free",
    ]


def test_model_list_cached_for_12_hours(router):
    def get(at):
        return asyncio.run(ai.get_models(at))

    get(NOW)
    get(NOW + timedelta(hours=11))
    assert len(router.calls) == 1
    router.models = {"data": []}
    assert get(NOW + timedelta(hours=13)) == ["x/one:free"]  # пусто — остаётся старый
    assert len(router.calls) == 2


def test_context(chat):
    habit_id = db.add_habit("Таджвид", "0123456", "20:00", NOW - timedelta(days=9))
    for ago in (2, 1, 0):
        db.mark_habit(habit_id, NOW.date() - timedelta(days=ago), "done")
    add_task("Сдать отчёт", NOW + timedelta(hours=3))
    add_task("Курсовая", NOW + timedelta(days=5))
    add_task("Не скоро", NOW + timedelta(days=9))
    add_task("Долг", NOW - timedelta(days=2))
    text = ai.build_context(NOW)
    assert "среда, 16.12.2026" in text
    assert "20:00 Таджвид — сделано, серия 3" in text
    assert "сегодня 15:00 Сдать отчёт" in text and "Курсовая" in text
    assert "Долг" in text and "просрочено 2 дня" in text
    assert "Не скоро" not in text


def test_context_hides_count_above_norm_and_is_short(chat):
    habit_id = db.add_habit("Истигфар", "0123456", time(21).isoformat("minutes"), NOW)
    db.set_habit_target(habit_id, 100)
    db.mark_habit(habit_id, NOW.date(), "done", count=150)
    for i in range(60):
        add_task(f"Задача {i} " + "д" * 80, NOW + timedelta(days=1))
        add_task(f"Хвост {i} " + "д" * 80, NOW - timedelta(days=1))
    text = ai.build_context(NOW)
    assert "счётчик 100/100" in text and "150" not in text
    assert len(text) <= ai.MAX_CONTEXT


def test_memory_trimmed_and_reset(ai_chat, router):
    for i in range(5):
        ai_chat.say(f"вопрос {i}?")
    messages = router.asked()[-1]["messages"]
    assert len(messages) == 1 + ai.HISTORY + 1
    assert messages[1]["content"] == "вопрос 1?"
    assert ai_chat.say("/ask сброс")["text"] == ai.FORGOT
    ai_chat.say("новый?")
    assert len(router.asked()[-1]["messages"]) == 2


def test_memory_expires_after_idle():
    data = {}
    ai.remember(data, "q", "a", NOW)
    assert len(ai.recall(data, NOW + timedelta(hours=2))) == 2
    assert ai.recall(data, NOW + timedelta(hours=2, minutes=1)) == []


def test_long_answer_cut(ai_chat, router):
    router.replies = ["я" * 5000]
    assert len(ai_chat.say("что?")["text"]) == ai.MAX_ANSWER


def test_running_bot_answers_in_background(monkeypatch):
    """Пока модель думает, обработчик уже свободен."""
    tasks, answered = [], []

    async def answer(update, context, question):
        answered.append(question)

    monkeypatch.setattr(bot, "answer_question", answer)
    application = SimpleNamespace(running=True, create_task=lambda coroutine, update: tasks.append(coroutine))
    context = SimpleNamespace(application=application, user_data={"pending": {"kind": "ai"}})
    asyncio.run(bot.ask_ai(None, context, "что?"))
    assert answered == [] and context.user_data == {}
    asyncio.run(tasks[0])
    assert answered == ["что?"]
