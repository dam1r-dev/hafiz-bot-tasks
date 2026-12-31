"""Бот целиком, но вместо Telegram — заглушка, которая записывает исходящие запросы."""
import asyncio
import json
from datetime import datetime, timedelta

import pytest
from telegram import Update
from telegram.error import NetworkError
from telegram.request import BaseRequest

import bot
import config
import db
import keyboards as kb
import reminders

OWNER = 42
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=config.TZ)  # среда


class FakeTelegram(BaseRequest):
    def __init__(self):
        self.calls = []
        self.last_id = 0
        self.documents = []  # (имя файла, содержимое, параметры) отправленных документов
        self.files = {}      # file_id -> содержимое для getFile и скачивания
        self.fail = set()    # методы Bot API, которые должны упасть

    read_timeout = 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kwargs):
        name = url.rsplit("/", 1)[1]
        if "/file/bot" in url:  # скачивание файла
            return 200, self.files[name]
        params = request_data.parameters if request_data else {}
        self.calls.append((name, params))
        if name in self.fail:
            raise NetworkError("нет сети")
        if name == "getFile":
            file_id = params["file_id"]
            path = f"https://api.telegram.org/file/bot123:fake/documents/{file_id}"
            result = {"file_id": file_id, "file_unique_id": "u", "file_path": path,
                      "file_size": len(self.files[file_id])}
        elif name == "sendDocument":
            for filename, content, _ in request_data.multipart_data.values():
                self.documents.append((filename, content, params))
            self.last_id += 1
            result = {"message_id": self.last_id, "date": 0, "chat": {"id": OWNER, "type": "private"}}
        elif name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "H", "username": "hafiz_bot"}
        elif name in ("sendMessage", "editMessageText", "sendPhoto"):
            self.last_id += 1
            result = {"message_id": self.last_id, "date": 0, "chat": {"id": OWNER, "type": "private"}}
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


class Chat:
    """Один чат: шлёт боту текст и нажатия, отдаёт последний ответ."""

    def __init__(self, loop, app, telegram):
        self.loop, self.app, self.telegram, self.n = loop, app, telegram, 0

    def _process(self, payload):
        self.n += 1
        self.telegram.calls.clear()
        self.telegram.documents.clear()
        update = Update.de_json({"update_id": self.n, **payload}, self.app.bot)
        self.loop.run_until_complete(self.app.process_update(update))
        out = [p for name, p in self.telegram.calls if name in ("sendMessage", "editMessageText")]
        return out[-1] if out else None

    def _message(self, text, chat_id):
        entities = []
        if text.startswith("/"):
            entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
        return {"message_id": self.n + 1, "date": 0, "text": text, "entities": entities,
                "chat": {"id": chat_id, "type": "private"},
                "from": {"id": chat_id, "is_bot": False, "first_name": "D"}}

    def say(self, text, chat_id=OWNER):
        return self._process({"message": self._message(text, chat_id)})

    def send_file(self, content, name="hafiz-2026-12-13.db", caption=None, size=None, chat_id=OWNER):
        """Пользователь присылает документ."""
        file_id = f"f{self.n + 1}"
        self.telegram.files[file_id] = content
        message = self._message("", chat_id)
        message.pop("text"), message.pop("entities")
        message["document"] = {"file_id": file_id, "file_unique_id": "u", "file_name": name,
                               "file_size": len(content) if size is None else size}
        if caption:
            message["caption"] = caption
        return self._process({"message": message})

    def edit_old(self, text):
        return self._process({"edited_message": self._message(text, OWNER)})

    def press(self, data, chat_id=OWNER):
        assert len(data.encode()) <= 64
        return self._process({"callback_query": {
            "id": "1", "chat_instance": "1", "data": data,
            "from": {"id": chat_id, "is_bot": False, "first_name": "D"},
            "message": self._message("x", chat_id)}})

    def alert(self):
        return next(p for name, p in self.telegram.calls if name == "answerCallbackQuery").get("text")


def buttons(reply):
    markup = reply["reply_markup"]
    if isinstance(markup, str):
        markup = json.loads(markup)
    return {b["text"]: b["callback_data"] for row in markup["inline_keyboard"] for b in row}


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(config, "BOT_TOKEN", "123:fake")
    monkeypatch.setattr(config, "OWNER_CHAT_ID", OWNER)
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "")  # настоящий ключ из .env тестам не нужен
    monkeypatch.setattr(bot, "now", lambda: NOW)
    db.init_db()
    loop = asyncio.new_event_loop()
    telegram = FakeTelegram()
    app = bot.build_app(telegram)
    errors = []

    async def collect(update, context):
        errors.append(context.error)

    app.add_error_handler(collect)
    loop.run_until_complete(app.initialize())
    yield Chat(loop, app, telegram)
    loop.run_until_complete(app.shutdown())
    loop.close()
    assert errors == []


def deadline(task_id=1):
    return db.from_iso(db.get_task(task_id)["deadline_at"])


def test_quick_add_saves_at_once(chat):
    reply = chat.say("Сдать <отчёт> завтра 17:00")
    assert "Сдать &lt;отчёт&gt;" in reply["text"] and "завтра, 17:00" in reply["text"]
    assert deadline() == datetime(2026, 12, 17, 17, 0, tzinfo=config.TZ)
    assert "Осталось" in chat.press(buttons(reply)["✅ Верно"])["text"]


def test_add_without_date_then_button(chat):
    reply = chat.say("Купить молоко")
    assert "Когда дедлайн?" in reply["text"]
    chat.press(buttons(reply)["Завтра, 23:59"])
    assert deadline() == datetime(2026, 12, 17, 23, 59, tzinfo=config.TZ)


def test_add_without_date_then_text(chat):
    chat.say("/add Купить молоко")
    assert "Не понял дату" in chat.say("абракадабра")["text"]
    chat.say("пятница 10:00")
    assert deadline() == datetime(2026, 12, 18, 10, 0, tzinfo=config.TZ)
    assert len(db.list_open_tasks()) == 1


def test_new_task_while_waiting_for_date(chat):
    chat.say("Купить молоко")
    chat.say("Сдать отчёт завтра")
    assert [t["title"] for t in db.list_open_tasks()] == ["Купить молоко", "Сдать отчёт"]
    assert deadline(1) is None


def test_past_time_is_not_saved(chat):
    assert "уже прошло" in chat.say("Отчёт сегодня 10:00")["text"]
    assert deadline() is None


def test_done_without_id_and_undo(chat):
    chat.say("Отчёт завтра")
    reply = chat.press(buttons(chat.say("/done"))["✅ Отчёт"])
    assert "Готово" in reply["text"] and db.get_task(1)["done_at"]
    chat.press(buttons(reply)["↩️ Вернуть"])
    assert db.get_task(1)["done_at"] is None


def test_hour_and_move(chat):
    chat.say("Отчёт завтра 17:00")
    chat.press("hour:1")
    assert deadline().hour == 18
    chat.press(buttons(chat.press("move:1"))["Через неделю, 18:00"])
    assert deadline() == datetime(2026, 12, 23, 18, 0, tzinfo=config.TZ)


def test_hour_for_overdue_counts_from_now(chat):
    db.add_task("Старая", NOW)
    db.set_deadline(1, NOW - timedelta(days=2), 9)
    chat.press("hour:1")
    assert deadline() == NOW + timedelta(hours=1)


def test_stale_date_button_warns(chat):
    chat.say("Отчёт завтра")
    before = deadline()
    chat.press(f"set:1:{int((NOW - timedelta(hours=1)).timestamp())}")
    assert "прошло" in chat.alert() and deadline() == before


def test_rename_category_delete(chat):
    chat.say("Отчёт завтра")
    chat.press("name:1")
    assert "Новый отчёт" in chat.say("Новый отчёт")["text"]
    assert "Учёба" in chat.press(buttons(chat.press("cat:1"))["Учёба"])["text"]
    chat.press(buttons(chat.press("del:1"))["🗑 Да, удалить"])
    assert db.get_task(1) is None
    assert "уже нет" in chat.press("done:1")["text"]


def test_categories(chat):
    chat.say("Отчёт завтра")
    chat.press("catnew")
    assert "Спорт" in chat.say("Спорт")["text"]
    cat = db.find_category("спорт")["id"]
    chat.press(f"setcat:1:{cat}")
    chat.press(f"catdel:{cat}")
    chat.press(f"catdelyes:{cat}")
    assert db.find_category("Спорт") is None and db.get_task(1)["category_id"] is None


def test_menu_and_list(chat):
    assert kb.MENU_LIST in json.dumps(chat.say("/start")["reply_markup"], ensure_ascii=False)
    assert "Задач нет" in chat.say(kb.MENU_LIST)["text"]
    chat.say("Отчёт завтра 10:00")
    reply = chat.say(kb.MENU_LIST)
    assert "🟡 Завтра</b>\n• 10:00 Отчёт" in reply["text"] and "#1" not in reply["text"]
    assert buttons(reply)["Отчёт"] == "task:1"
    assert len(db.list_open_tasks()) == 1  # кнопки меню не стали задачами


def test_long_list_fits_telegram_limit(chat):
    for _ in range(45):
        db.add_task("Щ" * 200, NOW)
    reply = chat.say("/list")
    assert len(reply["text"]) < 4096 and "и ещё 15" in reply["text"]


def test_yes_is_not_a_task(chat):
    chat.say("Отчёт завтра")
    chat.say("Да")
    chat.edit_old("Отчёт послезавтра")
    assert len(db.list_open_tasks()) == 1


def test_old_commands_still_work(chat):
    chat.say("Отчёт завтра")
    chat.say("/edit 1 Доклад")
    chat.say("/deadline 1 20.12 18:00")
    chat.say("/setcat 1 работа")
    task = db.get_task(1)
    assert (task["title"], task["category"], deadline().day) == ("Доклад", "Работа", 20)
    chat.say("/done 1")
    assert db.get_task(1)["done_at"]


def test_stranger_is_ignored(chat):
    chat.say("Отчёт завтра")
    assert chat.say("Чужая завтра", chat_id=7) is None
    assert chat.press("delyes:1", chat_id=7) is None
    assert [t["title"] for t in db.list_open_tasks()] == ["Отчёт"]


def test_reminder_and_digest_have_buttons(chat, monkeypatch):
    chat.say("Отчёт завтра 17:00")
    monkeypatch.setattr(bot, "now", lambda: datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ))
    chat.telegram.calls.clear()

    class Context:
        bot = chat.app.bot

    chat.loop.run_until_complete(bot.reminder_job(Context))
    sent = [p for name, p in chat.telegram.calls if name in ("sendMessage", "sendPhoto")]
    assert [list(buttons(p)) for p in sent] == [["☀️ Сегодня"]]  # до «3 ч» ещё далеко
    monkeypatch.setattr(bot, "now", lambda: datetime(2026, 12, 17, 14, 0, tzinfo=config.TZ))
    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))
    sent = [p for name, p in chat.telegram.calls if name == "sendMessage"]
    assert [list(buttons(p)) for p in sent] == [["✅ Готово", "⏰ +1 ч", "📅 Дата"]]
    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))
    assert chat.telegram.calls == []

    # следующая ступень заменяет прошлое напоминание, а не копится в чате
    first = db.get_meta("msg:task:1")
    monkeypatch.setattr(bot, "now", lambda: datetime(2026, 12, 17, 5, 0, tzinfo=config.TZ) + timedelta(hours=11, minutes=30))
    chat.loop.run_until_complete(bot.reminder_job(Context))
    deleted = [p for name, p in chat.telegram.calls if name == "deleteMessage"]
    assert [str(p["message_id"]) for p in deleted] == [first]
    assert db.get_meta("msg:task:1") != first


def test_profile_setup_uploads_avatar_once(chat, tmp_path, monkeypatch):
    avatar = tmp_path / "a.jpg"
    avatar.write_bytes(b"\xff\xd8\xff\xe0jpeg")
    monkeypatch.setattr(bot, "AVATAR", avatar)
    for expected in (1, 0):
        chat.telegram.calls.clear()
        chat.loop.run_until_complete(bot.post_init(chat.app))
        assert [n for n, _ in chat.telegram.calls].count("setMyProfilePhoto") == expected


def test_update_command_stops_bot(chat, monkeypatch):
    stopped = []
    monkeypatch.setattr(type(chat.app), "stop_running", lambda self: stopped.append(True))
    assert "Обновляюсь" in chat.say("/update")["text"]
    assert stopped == [True] and db.get_meta("updating") == "1"
    assert chat.say("/update", chat_id=7) is None and stopped == [True]


def test_post_init_reports_update(chat, monkeypatch):
    monkeypatch.setenv("HAFIZ_VERSION", "abc123 <фикс>")
    db.set_meta("updating", "1")
    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.post_init(chat.app))
    sent = [p for name, p in chat.telegram.calls if name == "sendMessage"]
    assert sent[-1]["text"] == "✅ Обновился: abc123 &lt;фикс&gt;"
    assert db.get_meta("updating") is None
    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.post_init(chat.app))
    assert not [p for name, p in chat.telegram.calls if name == "sendMessage"]


# ---------- хвосты ----------

def morning(chat, monkeypatch, at):
    """Утренний проход фоновой задачи; возвращает отправленные сообщения."""
    monkeypatch.setattr(bot, "now", lambda: at)
    chat.telegram.calls.clear()

    class Context:
        bot = chat.app.bot

    chat.loop.run_until_complete(bot.reminder_job(Context))
    return [{**p, "text": p.get("text", p.get("caption", ""))}
            for name, p in chat.telegram.calls if name in ("sendMessage", "sendPhoto")]


def rows(reply):
    markup = reply["reply_markup"]
    if isinstance(markup, str):
        markup = json.loads(markup)
    return [[(b["text"], b["callback_data"]) for b in row] for row in markup["inline_keyboard"]]


def overdue_task(title, when):
    task_id = db.add_task(title, NOW)
    db.set_deadline(task_id, when, reminders.OVERDUE_STAGE)
    db.save_reminder_state(task_id, reminders.OVERDUE_STAGE, when)  # «Просрочено» уже приходило
    return task_id


def test_tails_sent_once_in_the_morning(chat, monkeypatch):
    overdue_task("Очень длинное название задачи про отчёт", datetime(2026, 12, 16, 18, 0, tzinfo=config.TZ))
    sent = morning(chat, monkeypatch, datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ))
    assert len(sent) == 1 and "Вчера не сделал — почему?" in sent[0]["text"]  # сводке писать не о чем
    assert rows(sent[0]) == [[("✅ Очень длинное назва…", "tl_done:1"),
                              ("📅 Сегодня", "tl_today:1"), ("🗓", "move:1")], [("☀️ Сегодня", "today")]]
    assert db.get_meta("last_digest") == "2026-12-17" and db.get_meta("msg:tails")
    assert morning(chat, monkeypatch, datetime(2026, 12, 17, 9, 1, tzinfo=config.TZ)) == []
    again = morning(chat, monkeypatch, datetime(2026, 12, 18, 9, 0, tzinfo=config.TZ))
    assert len(again) == 1 and "висит 2 дня" in again[0]["text"]
    assert [name for name, _ in chat.telegram.calls] == ["sendPhoto", "deleteMessage"]


def test_morning_is_one_photo_with_digest_and_tails(chat, monkeypatch):
    overdue_task("Старое", datetime(2026, 12, 15, 18, 0, tzinfo=config.TZ))
    chat.say("Новое завтра 17:00")
    at = datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ)
    monkeypatch.setattr(bot, "now", lambda: at)

    class Context:
        bot = chat.app.bot

    chat.telegram.fail |= {"sendMessage", "sendPhoto"}
    with pytest.raises(NetworkError):
        chat.loop.run_until_complete(bot.reminder_job(Context))
    assert db.get_meta("last_digest") is None
    chat.telegram.fail.clear()
    [sent] = morning(chat, monkeypatch, at)
    assert [name for name, _ in chat.telegram.calls] == ["sendPhoto"]
    text = sent["caption"]
    assert text.index("Доброе утро") < text.index("Хвосты") and "Старое" not in text.split("Хвосты")[0]
    assert [data for row in rows(sent) for _, data in row] == ["tl_done:1", "tl_today:1", "move:1", "today"]
    assert db.get_meta("msg:digest") == db.get_meta("msg:tails")


def test_morning_long_caption_falls_back_to_text(chat, monkeypatch):
    for i in range(10):
        overdue_task(f"Задача {i} " + "х" * 80, datetime(2026, 12, 15, 10, i, tzinfo=config.TZ))
    at = datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ)
    photo, text = morning(chat, monkeypatch, at)
    assert photo["caption"] == "☀️ <b>План на 17 декабря</b>" and not photo.get("reply_markup")
    assert "Хвосты" in text["text"] and rows(text)[-1] == [("☀️ Сегодня", "today")]
    assert db.get_meta("msg:digest") != db.get_meta("msg:tails")
    old = {db.get_meta("msg:digest"), db.get_meta("msg:tails")}
    morning(chat, monkeypatch, at + timedelta(days=1))
    assert {str(p["message_id"]) for name, p in chat.telegram.calls if name == "deleteMessage"} == old


def test_morning_without_picture_goes_as_text(chat, monkeypatch):
    overdue_task("Старое", datetime(2026, 12, 15, 18, 0, tzinfo=config.TZ))
    chat.telegram.fail.add("sendPhoto")
    sent = morning(chat, monkeypatch, datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ))
    assert [name for name, _ in chat.telegram.calls] == ["sendPhoto", "sendMessage"]
    assert "Хвосты" in sent[-1]["text"] and db.get_meta("last_digest") == "2026-12-17"


def test_tails_button_on_photo_sends_fresh_text(chat, monkeypatch):
    overdue_task("Первое", datetime(2026, 12, 15, 18, 0, tzinfo=config.TZ))
    overdue_task("Второе", datetime(2026, 12, 15, 19, 0, tzinfo=config.TZ))
    morning(chat, monkeypatch, datetime(2026, 12, 17, 9, 0, tzinfo=config.TZ))
    photo_id = db.get_meta("msg:digest")
    size = [{"file_id": "p", "file_unique_id": "u", "width": 9, "height": 9}]
    chat.telegram.calls.clear()
    message = {**chat._message("x", OWNER), "message_id": int(photo_id), "photo": size}
    message.pop("text"), message.pop("entities")
    reply = chat._process({"callback_query": {
        "id": "1", "chat_instance": "1", "data": "tl_done:1", "message": message,
        "from": {"id": OWNER, "is_bot": False, "first_name": "D"}}})
    names = [name for name, _ in chat.telegram.calls]
    assert "sendMessage" in names and "editMessageText" not in names and "deleteMessage" not in names
    assert "• Второе" in reply["text"] and "• Первое" not in reply["text"]
    markup = next(p for name, p in chat.telegram.calls if name == "editMessageReplyMarkup")
    assert rows(markup) == [[("☀️ Сегодня", "today")]]
    assert db.get_meta("msg:digest") == photo_id != db.get_meta("msg:tails")


def test_day_button_replaces_previous_picture(chat):
    chat.press("dayimg")
    first = db.get_meta("msg:dayimg")
    chat.press("dayimg")
    names = [name for name, _ in chat.telegram.calls]
    assert names[:2] == ["sendPhoto", "deleteMessage"] and db.get_meta("msg:dayimg") != first


def test_quiet_toggle(chat):
    assert "🔕 Тише" in buttons(chat.say("/today"))
    reply = chat.press("quiet")
    assert reply["text"].startswith(bot.QUIET_ON) and db.is_quiet() and "🔔 Обычно" in buttons(reply)
    assert chat.say("/quiet")["text"] == bot.QUIET_OFF and not db.is_quiet()
    assert chat.say("/quiet")["text"] == bot.QUIET_ON and db.is_quiet()


def test_quiet_job(chat, monkeypatch):
    """Днём молчит; утро и итог дня приходят; после выключения — только ближайшая ступень."""
    db.set_meta("quiet", "1")
    chat.say("Отчёт завтра 17:00")
    db.add_habit("Азкары", "0123456", "14:00", NOW - timedelta(days=1))
    db.add_habit("Чтение", "0123456", "14:00", NOW - timedelta(days=1))

    def run(day, hour, minute=0):
        monkeypatch.setattr(bot, "now", lambda: datetime(2026, 12, day, hour, minute, tzinfo=config.TZ))
        chat.telegram.calls.clear()

        class Context:
            bot = chat.app.bot

        chat.loop.run_until_complete(bot.reminder_job(Context))
        return [p.get("text", p.get("caption", "")) for name, p in chat.telegram.calls
                if name in ("sendMessage", "sendPhoto")]

    assert run(16, 14) == []
    assert db.get_task(1)["reminder_stage"] == 1  # «1 д» уже прошла при создании
    [evening] = run(16, 22)
    assert "Азкары" in evening and "Чтение" in evening
    [digest] = run(17, 9)
    assert "Доброе утро" in digest
    assert run(17, 16, 45) == [] and db.get_task(1)["reminder_stage"] == 1
    db.delete_meta("quiet")
    [only] = run(17, 16, 46)  # Пора не досылается, из ступеней — только ближайшая
    assert only.startswith("🚨") and db.get_task(1)["reminder_stage"] == reminders.ALL_STAGES_DONE


def test_migration_of_reminder_stages(chat):
    stages = {0: 0, 1: 0, 2: 0, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 3, 9: 4}
    for old in stages:
        task_id = db.add_task(f"t{old}", NOW)
        db.save_reminder_state(task_id, old, NOW)
    db.delete_meta("stages_migrated")
    db.init_db()
    db.init_db()  # второй раз не пересчитывает
    got = {t["title"]: t["reminder_stage"] for t in db.list_open_tasks()}
    assert got == {f"t{old}": new for old, new in stages.items()}


def test_tails_today_keeps_time_or_2359(chat, monkeypatch):
    overdue_task("Вечер", datetime(2026, 12, 15, 18, 0, tzinfo=config.TZ))
    overdue_task("Утро", datetime(2026, 12, 15, 8, 0, tzinfo=config.TZ))
    reply = chat.press("tl_today:1")
    assert deadline(1) == datetime(2026, 12, 16, 18, 0, tzinfo=config.TZ)
    assert "Хвосты" in reply["text"] and "• Утро" in reply["text"] and "• Вечер" not in reply["text"]
    assert [data for row in rows(reply) for _, data in row] == ["tl_done:2", "tl_today:2", "move:2"]
    row = db.get_task(1)
    assert row["reminder_stage"] == reminders.initial_stage(deadline(1), NOW) and row["last_reminder_at"] is None
    reply = chat.press("tl_today:2")
    assert deadline(2) == datetime(2026, 12, 16, 23, 59, tzinfo=config.TZ)
    assert "Хвостов нет, машаАллах! 🎉" in reply["text"]
    # старая кнопка не тянет перенесённую задачу обратно на сегодня
    db.set_deadline(1, datetime(2026, 12, 20, 18, 0, tzinfo=config.TZ), 0)
    chat.press("tl_today:1")
    assert deadline(1).day == 20


def test_tails_done(chat):
    overdue_task("Первое", datetime(2026, 12, 15, 18, 0, tzinfo=config.TZ))
    overdue_task("Второе", datetime(2026, 12, 15, 19, 0, tzinfo=config.TZ))
    reply = chat.press("tl_done:1")
    assert db.get_task(1)["done_at"] and "• Второе" in reply["text"] and "• Первое" not in reply["text"]
    reply = chat.press("tl_done:2")
    assert "Хвостов нет, машаАллах! 🎉" in reply["text"] and not reply.get("reply_markup")
    assert "Хвостов нет" in chat.press("tl_done:2")["text"]  # повторное нажатие безвредно
