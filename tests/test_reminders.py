import asyncio
from datetime import datetime, timedelta

import pytest

from config import TZ
from reminders import (
    ALL_STAGES_DONE,
    OVERDUE_STAGE,
    STAGES,
    TaskState,
    defer_quiet,
    digest_due,
    digest_text,
    in_quiet_hours,
    initial_stage,
    next_reminder,
    overdue_tasks,
    stage_time,
    tails_text,
)

IDX = {s.key: i for i, s in enumerate(STAGES)}


def at(m, d, h, mi=0, y=2026):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


def task(deadline, stage=0, last=None, title="Курсовая"):
    return TaskState(id=7, title=title, deadline=deadline, reminder_stage=stage, last_reminder_at=last)


# Дедлайн: воскресенье 20.12 18:00
DL = at(12, 20, 18)


# ---------- время ступеней ----------

def test_day_stages_at_10am():
    assert stage_time(DL, IDX["5d"]) == at(12, 15, 10)
    assert stage_time(DL, IDX["3d"]) == at(12, 17, 10)
    assert stage_time(DL, IDX["1d"]) == at(12, 19, 10)


def test_hour_stages():
    assert stage_time(DL, IDX["12h"]) == at(12, 20, 7)   # 06:00 — тихие часы → 07:00
    assert stage_time(DL, IDX["6h"]) == at(12, 20, 12)
    assert stage_time(DL, IDX["3h"]) == at(12, 20, 15)
    assert stage_time(DL, IDX["1h"]) == at(12, 20, 17)
    assert stage_time(DL, IDX["30m"]) == at(12, 20, 17, 30)


def test_stage_times_are_ordered_for_normal_deadline():
    times = [stage_time(DL, i) for i in range(len(STAGES))]
    assert times == sorted(times)


# ---------- тихие часы ----------

@pytest.mark.parametrize("h, mi, quiet", [(22, 59, False), (23, 0, True), (3, 0, True),
                                          (6, 59, True), (7, 0, False)])
def test_in_quiet_hours(h, mi, quiet):
    assert in_quiet_hours(at(12, 20, h, mi)) is quiet


def test_defer_quiet():
    assert defer_quiet(at(12, 20, 23, 30)) == at(12, 21, 7)
    assert defer_quiet(at(12, 21, 2, 0)) == at(12, 21, 7)
    assert defer_quiet(at(12, 21, 12, 0)) == at(12, 21, 12)


def test_30m_stage_ignores_quiet_hours():
    dl = at(12, 21, 3)                           # дедлайн в 03:00
    assert stage_time(dl, IDX["30m"]) == at(12, 21, 2, 30)
    r = next_reminder(task(dl, stage=IDX["6h"] + 1), at(12, 21, 2, 30))
    assert r is not None and "30 минут" in r.text
    assert r.new_stage == ALL_STAGES_DONE


def test_quiet_stage_waits_until_7():
    dl = at(12, 21, 12)                          # 12h → 00:00, 6h → 06:00
    t = task(dl, stage=IDX["12h"])
    assert next_reminder(t, at(12, 21, 0, 30)) is None
    assert next_reminder(t, at(12, 21, 6, 30)) is None
    r = next_reminder(t, at(12, 21, 7))
    assert r is not None and "Через 5 часов" in r.text   # 12h и 6h сошлись в 07:00 → одна, ближайшая


def test_missed_window_at_night_waits_until_morning():
    dl = at(12, 21, 23, 50)                      # 3h → 20:50, 1h → 22:50, 30m → 23:20
    t = task(dl, stage=IDX["3h"])                # бот лежал, включился в 23:10
    assert next_reminder(t, at(12, 21, 23, 10)) is None   # 1h пропущена, ночь — молчим
    r = next_reminder(t, at(12, 21, 23, 20))     # а 30m приходит всегда
    assert r is not None and "30 минут" in r.text


# ---------- пропуск прошедших ступеней ----------

def test_initial_stage_skips_passed():
    created = at(12, 16, 12)                     # после 5d (15.12 10:00), до 3d (17.12 10:00)
    assert initial_stage(DL, created) == IDX["3d"]


def test_initial_stage_nothing_passed():
    assert initial_stage(DL, at(12, 1, 12)) == 0


def test_initial_stage_all_passed():
    assert initial_stage(DL, at(12, 20, 17, 45)) == ALL_STAGES_DONE


def test_skipped_stage_is_not_sent():
    created = at(12, 16, 12)
    t = task(DL, stage=initial_stage(DL, created))
    assert next_reminder(t, created) is None
    assert next_reminder(t, at(12, 16, 12, 1)) is None


def test_regular_stage_sent_once():
    t = task(DL, stage=IDX["3d"])
    r = next_reminder(t, at(12, 17, 10))
    assert r.text == "🗓 <b>Курсовая</b>\nДедлайн через 3 дня · вс, 20 декабря в 18:00"
    assert r.new_stage == IDX["3d"] + 1
    t2 = task(DL, stage=r.new_stage, last=at(12, 17, 10))
    assert next_reminder(t2, at(12, 17, 10, 1)) is None


def test_catch_up_sends_only_closest_stage():
    # бот лежал с 16.12, включился 20.12 в 13:00: прошли 3d, 1d, 12h, 6h
    t = task(DL, stage=IDX["3d"])
    r = next_reminder(t, at(12, 20, 13))
    assert r.text == "❗️ <b>Курсовая</b>\nЧерез 5 часов · сегодня в 18:00"
    assert r.new_stage == IDX["6h"] + 1


def test_stage_texts():
    def text(stage, now):
        return next_reminder(task(DL, IDX[stage]), now).text

    assert text("1d", at(12, 19, 10)) == "⏰ <b>Курсовая</b>\nДедлайн завтра в 18:00"
    assert text("1h", at(12, 20, 17)) == "🚨 <b>Курсовая</b>\nЧерез час · сегодня в 18:00"
    assert text("30m", at(12, 20, 17, 30)) == "🚨 <b>Курсовая</b>\nЧерез 30 минут · сегодня в 18:00"
    # пришло с опозданием — срок всё равно настоящий
    assert "Через 40 минут" in text("1h", at(12, 20, 17, 20))
    # проверка раз в минуту: секунды опоздания не превращаются в «5 часов 59 минут»
    assert "Через 6 часов" in text("6h", at(12, 20, 12, 0) + timedelta(seconds=40))


def test_title_is_escaped():
    r = next_reminder(task(DL, IDX["1h"], title="a<b & c"), at(12, 20, 17))
    assert "a&lt;b &amp; c" in r.text


def test_30m_repeats_every_30_minutes():
    dl = at(12, 20, 18)
    t = task(dl, stage=ALL_STAGES_DONE, last=at(12, 20, 17, 0))
    assert next_reminder(t, at(12, 20, 17, 29)) is None
    r = next_reminder(t, at(12, 20, 17, 30))
    assert r is not None and "30 минут" in r.text and r.new_stage == ALL_STAGES_DONE


# ---------- просрочка ----------

def test_overdue_only_once():
    t = task(DL, stage=IDX["1h"] + 1)
    r = next_reminder(t, at(12, 20, 18))
    assert r.text.startswith("‼️ <b>Курсовая</b>\nПросрочено, дедлайн был сегодня в 18:00") and r.new_stage == OVERDUE_STAGE
    sent = task(DL, stage=OVERDUE_STAGE, last=at(12, 20, 18))
    assert next_reminder(sent, at(12, 21, 18)) is None  # суточных повторов нет
    assert next_reminder(sent, at(12, 27, 12)) is None


def test_overdue_respects_quiet_hours():
    dl = at(12, 20, 23, 30)
    t = task(dl, stage=ALL_STAGES_DONE, last=at(12, 20, 23, 0))
    assert next_reminder(t, at(12, 20, 23, 31)) is None
    assert next_reminder(t, at(12, 21, 7)).text.startswith("‼️ <b>Курсовая</b>\nПросрочено")


# ---------- утренняя сводка ----------

def test_digest_window():
    assert not digest_due(at(12, 20, 8, 59), None)
    assert digest_due(at(12, 20, 9), None)
    assert digest_due(at(12, 20, 9), "2026-12-19")
    assert not digest_due(at(12, 20, 9, 1), "2026-12-20")
    assert not digest_due(at(12, 20, 12), None)


def test_digest_groups():
    tasks = [task(at(12, 21, 10), title="Завтрашняя"), task(DL, title="Сегодняшняя"),
             task(at(12, 19, 10), title="Старая"), task(at(12, 25, 10), title="Далёкая")]
    text = digest_text(tasks, at(12, 20, 9))
    assert text.index("18:00 Сегодняшняя") < text.index("10:00 Завтрашняя")
    assert "Далёкая" not in text and "Старая" not in text and "Просрочено" not in text
    assert digest_text([task(at(12, 25, 10))], at(12, 20, 9)) is None


# ---------- хвосты ----------

def test_tails_yesterday_asks_why_and_counts_days():
    now = at(12, 20, 9)
    items = overdue_tasks(
        [task(at(12, 19, 10), title="Вчерашняя <x>"), task(at(12, 17, 10), title="Давняя"),
         task(at(12, 21, 10), title="Будущая")], now)
    text = tails_text(items, now)
    assert text.startswith("🧾 <b>Хвосты</b>\nВчера не сделал — почему? Сделай сегодня или перенеси.")
    assert "• Вчерашняя &lt;x&gt; · вчера, 10:00" in text and "Будущая" not in text
    assert "10:00 · висит 3 дня" in text and text.count("висит") == 1
    assert text.index("Давняя") < text.index("Вчерашняя")


def test_tails_without_yesterday_and_limit():
    now = at(12, 20, 9)
    items = [task(at(12, 15, 10), title=f"Дело {i}") for i in range(12)]
    text = tails_text(items, now)
    assert "Не сделано вовремя. Сделай сегодня или перенеси." in text
    assert "висит 5 дней" in text and text.endswith("…и ещё 2") and text.count("•") == 10


# ---------- цикл отправки (без Telegram) ----------

def test_check_and_send_updates_db(tmp_path, monkeypatch):
    import config
    import db
    import reminders

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    tid = db.add_task("Отчёт", at(12, 16, 12))
    db.set_deadline(tid, DL, initial_stage(DL, at(12, 16, 12)))

    sent = []

    async def send(reminder):
        sent.append(reminder)

    assert asyncio.run(reminders.check_and_send(at(12, 17, 10), send)) == 1
    assert asyncio.run(reminders.check_and_send(at(12, 17, 10, 1), send)) == 0
    assert db.get_task(tid)["reminder_stage"] == IDX["3d"] + 1
    db.set_done(tid, at(12, 17, 11))
    assert asyncio.run(reminders.check_and_send(at(12, 20, 17, 30), send)) == 0
    assert len(sent) == 1


def test_default_categories_seeded_once(tmp_path, monkeypatch):
    import config
    import db

    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    assert {c["name"] for c in db.list_categories()} == {"Учёба", "Проекты", "Работа", "Личное"}
    db.delete_category(db.find_category("работа")["id"])
    db.init_db()
    assert db.find_category("Работа") is None
