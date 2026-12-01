import asyncio
from datetime import date, datetime

from commute import planner
from commute.schedule import MINSK, lessons_for
from commute.telegram import notify_one
from commute.zippy import published_trips
from commute.schedule import DEFAULTS, Lesson
from db import Database
from harness import Harness


def test_iis_subgroups_and_common_classes():
    rows = [dict(subject=name, numSubgroup=group, startLessonTime='09:00')
            for group, name in [(0, 'Лекция'), (1, 'Лаба А'), (2, 'Лаба Б')]]
    day = date(2026, 12, 2)
    data = {'schedules': {'Среда': rows}, 'exams': [dict(r, dateLesson=str(day)) for r in rows]}
    for subgroup, lab in [(1, 'Лаба А'), (2, 'Лаба Б')]:
        lessons = lessons_for(data, day, 1, subgroup)
        assert {l.subject for l in lessons} == {'Лекция', lab}
        assert any(l.exam for l in lessons)


def test_bus_trip_in_correct_direction():
    base = 'https://zippybus.com/by/minsk/bus/100'
    dest = base + '/forward/stop-2'
    run = base + '/forward/12345/stop-2/8/10'
    pages = {
        base: f'<a href="{base}/forward/stop-1">Дом</a><a href="{dest}">БГУИР</a>',
        dest: f'<a href="{run}" data-time="08:10">10</a>',
        run: '<tr><td>Дом</td><td>08:00</td></tr><tr><td>БГУИР</td><td>08:10</td></tr>',
    }
    lesson = Lesson(datetime(2026, 12, 2, 9, tzinfo=MINSK), 'Лаба', 'ЛР', ())
    trips = published_trips(lesson, 'БГУИР', ['100'], DEFAULTS, 'bus', 'Дом', pages.__getitem__)
    assert [t.depart.strftime('%H:%M') for t in trips] == ['08:00']
    assert not published_trips(lesson, 'Дом', ['100'], DEFAULTS, 'bus', 'БГУИР', pages.__getitem__)


def test_personal_section(tmp_path, monkeypatch):
    monkeypatch.setattr(planner, 'get_schedule', lambda: {})
    monkeypatch.setattr(planner, 'lessons_tomorrow', lambda data, today, subgroup: [])
    monkeypatch.setattr('commute.telegram.stop_sequences', lambda mode, routes: {'100': [['Дом', 'БГУИР']]})
    async def scenario():
        db = Database(str(tmp_path / 'test.db'))
        await db.connect()
        try:
            h = Harness()
            dp = h.dispatcher(db)
            await db.add_students(['А', 'Б'])
            for chat, student in enumerate(await db.students(), 1):
                await db.link(chat, None, student.id)
                await db.set_subgroup(student.id, chat)
                await h.press(dp, chat, 'my')
                assert h.buttons(chat)[-3:] == ['cm:home', 'help', 'menu']
                await h.press(dp, chat, 'cm:home')
                assert f'подгруппа {chat}' in h.last(chat)[1]
            await h.press(dp, 1, 'cm:routes')
            await h.press(dp, 1, 'cm:build:1')
            await h.press(dp, 1, 'cm:mode:1:bus')
            await h.text(dp, 1, '100')
            for label in ('Дом', 'БГУИР'):
                button = h.buttons(1)[h.labels(1).index(label)]
                await h.press(dp, 1, button)
            assert 'Автобус №100' in h.last(1)[1]
            assert not await db.commute_preferences(2)
            await h.press(dp, 1, 'cm:mode:1:metro')
            for button in ('cm:metro:1:1', 'cm:metro:1:1:0'):
                assert button in h.buttons(1)
                await h.press(dp, 1, button)
            assert 'Малиновка → Академия наук' in h.last(1)[1]
            assert 'Малиновка → Площадь Якуба Коласа' in h.last(1)[1]
            await h.press(dp, 1, 'cm:walk:1:campus')
            await h.text(dp, 1, '12')
            assert 'До корпуса · 12 мин' in h.labels(1)
            assert not await db.commute_preferences(2)
            await h.press(dp, 1, 'cm:notify')
            now = datetime(2026, 12, 1, 21, tzinfo=MINSK)
            await notify_one(h.bot, db, 1, now)
            assert 'нет пар' in h.last(1)[1]
            count = len(h.session.sent)
            await notify_one(h.bot, db, 1, now)
            assert len(h.session.sent) == count
            await db.set_feature('commute', 'user', False)
            await h.press(dp, 1, 'my')
            assert 'cm:home' not in h.buttons(1)
            await h.press(dp, 1, 'cm:home')
            assert 'недоступен' in h.last(1)[1]
        finally:
            await db.close()
    asyncio.run(scenario())


def test_metro_plan_with_transfer_and_weather(monkeypatch):
    now = datetime(2026, 12, 1, 21, tzinfo=MINSK)
    lesson = Lesson(datetime(2026, 12, 2, 9, tzinfo=MINSK), 'Предмет', 'ЛР', ('101-1',))
    monkeypatch.setattr(planner, 'get_schedule', lambda: {})
    monkeypatch.setattr(planner, 'lessons_tomorrow', lambda *args: [lesson])
    snow = {lesson.start.replace(hour=h): (71, 100) for h in range(6, 10)}
    monkeypatch.setattr(planner, 'get_weather', lambda day: snow)
    route = dict(mode='metro', lines=['2'], origin='Немига', stop='Каменная горка')
    p = planner.Planner(2, {'routes': {'1': route}, 'walk_1': {'home': 7, 'campus': 8}})
    result, _ = p.make_tomorrow(now)
    assert 'Переход: «Купаловская» → «Октябрьская»' in result
    assert 'В метро ≈ 19 мин' in result  # 3 + 6 минут в пути, 3 + 2 ожидания, 5 переход
    assert 'Выйти в 07:56' in result
    assert '+10 мин до посадки, +10 мин после высадки' in result
    assert 'у корпуса ≈ 08:55' in result


def test_metro_weekend_and_direct_route():
    from commute.metro import estimates
    route = dict(mode='metro', lines=['1'], origin='Уручье', stop='Малиновка')
    for day, minutes in [(2, 30), (5, 34)]:
        lesson = Lesson(datetime(2026, 12, day, 9, tzinfo=MINSK), 'Лекция', '', ())
        trip = list(estimates(lesson, route, DEFAULTS))[-1]
        assert (trip.arrive - trip.depart).total_seconds() == minutes * 60
