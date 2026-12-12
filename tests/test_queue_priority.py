"""Переход с прежней очереди без перестановок и история будущих сдач."""
import asyncio
import re
import sqlite3
from datetime import timedelta

from db import Database, SCHEMA, local_now
from ranking import Row, apply_swaps, order


def test_migration_preserves_both_blocks_people_progress_and_swaps(tmp_path):
    path = tmp_path / 'old.db'
    # Полная прежняя схема: ни приоритетов, ни триггеров этого обновления.
    schema = re.sub(r'CREATE TABLE IF NOT EXISTS queue_priority \(.*?\n\);', '', SCHEMA, flags=re.S)
    schema = re.sub(r'CREATE TRIGGER IF NOT EXISTS progress_priority_.*?\nEND;', '', schema, flags=re.S)
    day = local_now().date().isoformat()
    with sqlite3.connect(path) as conn:
        conn.executescript(schema)
        conn.execute('PRAGMA user_version = 4')
        conn.execute("INSERT INTO meta VALUES ('subjects-v2', 'done')")
        conn.execute("INSERT INTO subjects (id, name, total) VALUES (1, 'Предмет', 6)")
        specs = [(1, 'А', 1, True, True, 900), (2, 'Б', 1, True, True, 100),
                 (3, 'В', 1, False, True, 300), (4, 'Г', 1, False, True, 200),
                 (5, 'Д', 0, False, False, 800), (6, 'Е', 0, True, False, 700)]
        for sid, name, done, wants, linked, lot in specs:
            conn.execute('INSERT INTO students (id, name, chat_id) VALUES (?, ?, ?)',
                         (sid, name, sid + 100 if linked else None))
            conn.execute('INSERT INTO progress (student_id, subject_id, done, want_since) VALUES (?, 1, ?, ?)',
                         (sid, done, day if wants else None))
            conn.execute('INSERT INTO lots VALUES (?, 1, ?, ?, ?)', (sid, done + 1, day, lot))
        conn.execute("INSERT INTO swaps (subject_id, from_id, to_id, status, created_at, work_from, work_to) "
                     "VALUES (1, 1, 2, 'active', ?, 2, 2)", (day,))
        before_people = conn.execute('SELECT * FROM students ORDER BY id').fetchall()
        before_progress = conn.execute('SELECT * FROM progress ORDER BY student_id').fetchall()
        before_swaps = conn.execute('SELECT * FROM swaps ORDER BY id').fetchall()
    old = [Row(sid, name, done, wants, lot, linked) for sid, name, done, wants, linked, lot in specs]
    expected = [(r.student_id, r.swapped) for r in apply_swaps(order(old), [(1, 2)])]

    async def go():
        db = Database(str(path))
        await db.connect()
        try:
            assert [(r.student_id, r.swapped) for r in await db.queue(1)] == expected
            # Проверяем и исходный алфавит без желающих, и исходный жребий при поднятии руки.
            for sid in (1, 2):
                await db.set_want(sid, 1, False)
            assert [r.student_id for r in await db.queue(1) if r.done == 1] == [2, 1, 3, 4]
            for sid in (1, 2):
                await db.set_want(sid, 1, True)
            assert [(r.student_id, r.swapped) for r in await db.queue(1)] == expected
        finally:
            await db.close()
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT * FROM students ORDER BY id').fetchall() == before_people
            # Возвращаем проверенные флаги в исходное значение для сравнения без временных меток.
            progress = conn.execute('SELECT student_id, done, want_since IS NOT NULL FROM progress ORDER BY student_id').fetchall()
            assert progress == [(r[0], r[2], r[3] is not None) for r in before_progress]
            assert conn.execute('SELECT * FROM swaps ORDER BY id').fetchall() == before_swaps
        # Повторное подключение не перебрасывает исходный жребий и не меняет очередь.
        db = Database(str(path))
        await db.connect()
        try:
            assert [(r.student_id, r.swapped) for r in await db.queue(1)] == expected
        finally:
            await db.close()
    asyncio.run(go())


def test_new_completions_append_undo_and_minus_restore_history(tmp_path, monkeypatch):
    import db as dbmod
    clock = [local_now()]
    monkeypatch.setattr(dbmod, 'local_now', lambda: clock[0])

    async def go():
        db = Database(str(tmp_path / 'new.db'))
        await db.connect()
        try:
            await db.add_students(['Я', 'Б', 'А', 'В'])
            students = {s.name: s.id for s in await db.students()}
            subject = (await db.subjects())[0].id
            for i, sid in enumerate(students.values(), 100):
                await db.link(i, '', sid)
            initial = {r.student_id: (r.plain_rank, r.want_rank) for r in await db.queue(subject)}
            # Порядок сдач противоположен алфавиту.
            for name in ('Я', 'Б', 'А'):
                assert await db.mark_done(students[name], subject) == 1
            async def group(want=False):
                return [r.name for r in await db.queue(subject) if r.done == 1 and r.wants == want]
            assert await group() == ['Я', 'Б', 'А']
            for name in ('А', 'Я', 'Б'):
                await db.set_want(students[name], subject, True)
            assert await group(True) == ['Я', 'Б', 'А']
            await db.mark_done(students['Б'], subject)
            assert await db.undo_done(students['Б'], subject) == 1
            assert await group(True) == ['Я', 'Б', 'А']
            await db.mark_done(students['Б'], subject)
            assert await db.change_done(students['Б'], subject, -1) == 1
            await db.set_want(students['Б'], subject, True)
            assert await group(True) == ['Я', 'Б', 'А']
            clock[0] += timedelta(days=1)
            await db.set_want(students['Б'], subject, False)
            await db.set_want(students['Б'], subject, True)
            assert await group(True) == ['Я', 'Б', 'А']
            # Повторная настоящая сдача после −1 — новое место в конце.
            await db.change_done(students['Я'], subject, -1)
            row = (await db.get_row(subject, students['Я']))[1]
            assert (row.plain_rank, row.want_rank) == initial[students['Я']]
            await db.mark_done(students['Я'], subject)
            await db.set_want(students['Я'], subject, True)
            assert await group(True) == ['Б', 'А', 'Я']
            # Одновременные нажатия не дают одинаковых приоритетов.
            await asyncio.gather(*(db.mark_done(students[n], subject) for n in ('Я', 'А', 'Б')))
            ranks = [r.plain_rank for r in await db.queue(subject) if r.done == 2]
            assert len(ranks) == len(set(ranks)) == 3
            expected = [(r.student_id, r.done, r.plain_rank, r.want_rank) for r in await db.queue(subject)]
        finally:
            await db.close()
        await db.connect()
        try:
            assert [(r.student_id, r.done, r.plain_rank, r.want_rank) for r in await db.queue(subject)] == expected
        finally:
            await db.close()
    asyncio.run(go())
