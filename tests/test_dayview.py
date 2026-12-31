"""Картинка дня: список дел, раскладка по колонкам, PNG."""
from datetime import datetime, time
from io import BytesIO

from PIL import Image

import chart
import config
import dayview
import habits
from reminders import TaskState


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=config.TZ)


def habit(n, title, when, target=None, fasting=False):
    return habits.Habit(n, title, tuple(range(7)), when, False, at(1, 12), target, fasting)


def plan():
    day_habits = [
        (habit(1, "Азкары", time(7)), habits.Mark("done", 1, None)),
        (habit(2, "Тренировка", time(19)), habits.Mark("missed", 1, None)),
        (habit(3, "Садака", time(12)), None),
        (habit(4, "Истигфар 100 раз", time(21), 100), habits.Mark("asked", 0, None, 133)),
        (habit(5, "Пост", time(8), fasting=True), habits.Mark("skipped", 1, None)),
    ]
    open_tasks = [TaskState(1, "Отчёт", at(16, 13), 0, None),
                  TaskState(2, "Старое", at(14, 10), 0, None),
                  TaskState(3, "Завтрашнее", at(17, 10), 0, None)]
    done = [("Видео", at(16, 15)), ("Вчерашнее", at(15, 15)), ("Без срока", None)]
    return dayview.day_plan(day_habits, open_tasks, done, at(16, 16, 20))


def test_day_items():
    items = {i.title: i for i in plan()}
    assert {t: i.status for t, i in items.items() if i.kind == "habit"} == {
        "Азкары": "done", "Тренировка": "missed", "Садака": "late", "Истигфар 100 раз": "open",
        "Пост": "skipped"}
    assert items["Истигфар 100 раз"].extra == "100/100"  # сверх нормы не показываем
    assert (items["Отчёт"].kind, items["Отчёт"].status) == ("task", "open")
    assert items["Видео"].status == "done" and items["Старое"].kind == "tail"
    assert not {"Завтрашнее", "Вчерашнее", "Без срока"} & set(items)


def test_same_time_items_go_to_columns_without_overlap():
    items = [chart.DayItem("habit", time(7, m), f"Д{n}") for n, m in enumerate((0, 0, 10, 0, 0))]
    items.append(chart.DayItem("task", time(12), "Одна"))
    placed = chart.layout_day(items)
    assert {p.columns for p in placed if p.item.title != "Одна"} == {chart.MAX_COLUMNS}
    assert next(p.columns for p in placed if p.item.title == "Одна") == 1
    for i, a in enumerate(placed):
        assert a.top >= a.item.at.hour * 60 + a.item.at.minute
        for b in placed[i + 1:]:
            assert a.column != b.column or abs(a.top - b.top) >= chart.SLOT_MIN


def test_render_day_png():
    for items, now in ((plan(), at(16, 16, 20)), ([], at(16, 3)),
                       ([chart.DayItem("task", time(23, 59), "🚀 " + "длинное " * 30)], at(16, 23, 59))):
        data = chart.render_day(items, now)
        assert data.startswith(b"\x89PNG")
        width, height = Image.open(BytesIO(data)).size
        assert width == chart.DAY_W and height < 4000
