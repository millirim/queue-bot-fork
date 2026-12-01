"""Личный раздел поездок группы 513802 в Telegram."""
import asyncio
import logging
import re
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery

from common import btn, esc, feature_allowed, kb, show
from . import metro
from .planner import HOME_ROW, LABELS, MENU, MODES, RULES, Planner
from .schedule import DEFAULTS, MINSK, SourceError, normalize_stop

router = Router()
log = logging.getLogger(__name__)
BACK = [[('⬅️ Моё', 'my')]]
BUILDINGS = {'1': 'Корпуса 1–3', '4': 'Корпуса 4–5'}


class Input(StatesGroup):
    value = State()


def markup(rows):
    return kb(*[[btn(label, action if action == 'my' else 'cm:' + action)
                 for label, action in row] for row in rows])


async def screen(target, text, rows):
    await show(target, esc(text), markup(rows), ack=False)


async def profile(target, db):
    message = target.message if isinstance(target, CallbackQuery) else target
    if message.chat.type != 'private':
        return None
    chat = target.from_user.id
    student = await db.student_by_chat(chat)
    if not student or not await feature_allowed(db, 'commute', chat, student):
        await screen(target, 'Раздел недоступен.', BACK)
        return None
    if student.subgroup not in (1, 2):
        await screen(target, 'Попроси старосту указать твою подгруппу в профиле.', BACK)
        return None
    return Planner(student.subgroup, await db.commute_preferences(chat))


def route_menu(p):
    lines = ['🚍 Личные маршруты', 'Выбери корпуса, чтобы задать поездку.']
    rows = []
    for key, title in BUILDINGS.items():
        rows.append([(title, 'build:' + key)])
        route = p.state.get('routes', {}).get(key)
        if route:
            lines.append(f"{title}: {MODES[route['mode']]} №{', '.join(route['lines'])}, "
                         f"{route['origin']} → {route['stop']}")
            walks = p.settings | p.state.get('walk_' + key, {})
            rows.append([(f"До посадки · {walks['home']} мин", f'walk:{key}:home'),
                         (f"До корпуса · {walks['campus']} мин", f'walk:{key}:campus')])
    return '\n'.join(lines), rows + [HOME_ROW]


def metro_picker(args):
    """Короткие индексы станций в callback_data позволяют выбрать маршрут без ввода текста."""
    building, *path = args
    if building not in BUILDINGS or len(path) > 4:
        raise ValueError
    stations = []
    for line, index in zip(path[::2], path[1::2]):
        if line not in metro.STATIONS or not index.isdecimal() or int(index) >= len(metro.STATIONS[line]):
            raise ValueError
        stations.append(metro.STATIONS[line][int(index)])
    if len(stations) == 2:
        if stations[0] == stations[1]:
            raise ValueError
        return dict(mode='metro', lines=list(dict.fromkeys(path[::2])), origin=stations[0], stop=stations[1])
    prefix = 'metro:' + ':'.join(args)
    side = 'посадки' if not stations else 'выхода'
    if len(path) % 2 == 0:
        return f'Выбери линию {side}', [[(name, f'{prefix}:{line}')] for line, name in metro.NAMES.items()] + [HOME_ROW]
    choices = [(name, f'{prefix}:{i}') for i, name in enumerate(metro.STATIONS[path[-1]]) if name not in stations]
    return f'Выбери станцию {side}', [choices[i:i+2] for i in range(0, len(choices), 2)] + [HOME_ROW]


@router.callback_query(F.data.startswith('cm:'))
async def callback(cb, state, db):
    await cb.answer()
    await state.clear()
    p = await profile(cb, db)
    if not p:
        return
    chat = cb.from_user.id
    action, *args = cb.data[3:].split(':')
    now = datetime.now(MINSK)
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    result = ('Кнопка устарела. Открой раздел заново.', [HOME_ROW])
    try:
        if action == 'home':
            result = (f'🚍 Когда выходить\nБГУИР · 513802 · подгруппа {p.subgroup}', MENU)
        elif action == 'tomorrow':
            result = await asyncio.to_thread(p.make_tomorrow, now)
        elif action == 'routes':
            result = route_menu(p)
        elif action == 'build' and len(args) == 1 and args[0] in BUILDINGS:
            result = (BUILDINGS[args[0]] + ' · Выбери транспорт',
                      [[(label, f'mode:{args[0]}:{mode}')] for mode, label in MODES.items()] + [HOME_ROW])
        elif (action == 'mode' and len(args) == 2 and args[1] == 'metro') or (action == 'metro' and args):
            path = args[:1] if action == 'mode' else args
            selection = metro_picker(path)
            if isinstance(selection, dict):
                await db.set_commute_preference(chat, 'routes/' + path[0], selection)
                p.state.setdefault('routes', {})[path[0]] = selection
                result = route_menu(p)
            else:
                result = selection
        elif action == 'walk' and len(args) == 2 and args[0] in BUILDINGS and args[1] in ('home', 'campus'):
            await state.set_state(Input.value)
            await state.set_data({'setting': args[1], 'walk_group': args[0]})
            result = (LABELS[args[1]] + ' · Введи число минут пешком от 0 до 60.', [HOME_ROW])
        elif action == 'mode' and len(args) == 2 and args[0] in BUILDINGS and args[1] in MODES:
            await state.set_state(Input.value)
            await state.set_data({'building': args[0], 'mode': args[1]})
            result = ('Введи три строки: номера маршрутов через запятую, остановку посадки и остановку выхода. '
                      'Названия возьми из расписания Минска. Например:\n3, 6\nПоликлиника №18\nБерестянская', [HOME_ROW])
        elif action == 'settings':
            result = p.settings_menu()
        elif action == 'notify':
            p.state['notify'] = not p.state.get('notify')
            await db.set_commute_preference(chat, 'notify', p.state['notify'])
            result = p.settings_menu()
        elif action == 'setting' and len(args) == 1 and args[0] in DEFAULTS:
            await state.set_state(Input.value)
            await state.set_data({'setting': args[0]})
            prompt = 'Введи время по Минску в формате ЧЧ:ММ.' if args[0] == 'evening' else 'Введи число минут от 0 до 60.'
            result = (LABELS[args[0]] + '\n' + prompt, [HOME_ROW])
        elif action == 'rules' and len(args) == 1 and args[0].isdigit():
            result = await asyncio.to_thread(p.rule_menu, int(args[0]))
        elif action == 'rule' and len(args) == 1:
            title = dict(await asyncio.to_thread(p.catalog)).get(args[0])
            if title:
                result = (title, [[(label, f'save:{args[0]}:{key}')] for key, label in RULES.items()] + [HOME_ROW])
        elif action == 'save' and len(args) == 2 and re.fullmatch('[0-9a-f]{16}', args[0]) and args[1] in RULES:
            await db.set_commute_preference(chat, 'rules/' + args[0], args[1])
            result = ('Сохранено: ' + RULES[args[1]], [[('⬅️ К списку', 'rules:0')], HOME_ROW])
        elif action in ('pick', 'route') and args and args[0] == tomorrow:
            if action == 'pick' and len(args) == 2:
                key, value = 'choice:' + tomorrow, args[1]
            elif action == 'route' and len(args) == 3 and args[2] in BUILDINGS:
                key, value = 'route:' + args[1], args[2]
            else:
                return
            await db.set_commute_preference(chat, key, value)
            p.state[key] = value
            result = await asyncio.to_thread(p.make_tomorrow, now)
    except (SourceError, KeyError, ValueError, TypeError):
        result = ('Не удалось получить расписание. Попробуй ещё раз позже.', [HOME_ROW])
    await screen(cb, *result)


@router.message(Input.value, F.text, ~F.text.startswith('/'))
async def entered(msg, state, db):
    p = await profile(msg, db)
    if not p:
        await state.clear()
        return
    data = await state.get_data()
    text = msg.text.strip()
    try:
        if 'setting' in data:
            field = data['setting']
            if field == 'evening':
                value = datetime.strptime(text, '%H:%M').strftime('%H:%M')
            else:
                value = int(text)
                if not 0 <= value <= 60:
                    raise ValueError
            if 'walk_group' in data:
                section = 'walk_' + data['walk_group']
                key = section + '/' + field
                p.state.setdefault(section, {})[field] = value
                result = route_menu(p)
            else:
                key = 'settings/' + field
                p.settings[field] = value
                result = p.settings_menu()
        else:
            numbers, origin, stop = [part.strip() for part in text.splitlines()]
            lines = list(dict.fromkeys(n.strip().lower() for n in numbers.split(',')))
            if (len(lines) > 5 or not all(re.fullmatch(r'[0-9]{1,4}[а-яa-z]?', n) for n in lines)
                    or not all(normalize_stop(s) and len(s) <= 100 for s in (origin, stop))
                    or normalize_stop(origin) == normalize_stop(stop)):
                raise ValueError
            key = 'routes/' + data['building']
            value = dict(lines=lines, origin=origin, stop=stop, mode=data['mode'])
            p.state.setdefault('routes', {})[data['building']] = value
            result = route_menu(p)
    except ValueError:
        await screen(msg, 'Проверь формат и попробуй ещё раз.', [HOME_ROW])
        return
    await db.set_commute_preference(msg.from_user.id, key, value)
    await state.clear()
    await screen(msg, *result)


async def notify_one(bot, db, chat, now):
    student = await db.student_by_chat(chat)
    if not student or not student.subgroup or not await feature_allowed(db, 'commute', chat, student):
        return
    p = Planner(student.subgroup, await db.commute_preferences(chat))
    day = now.date().isoformat()
    if not p.state.get('notify') or p.state.get('sent') == day or now.strftime('%H:%M') < p.settings['evening']:
        return
    if now.timestamp() < p.state.get('retry', 0):
        return
    try:
        text, rows = await asyncio.to_thread(p.make_tomorrow, now)
        await bot.send_message(chat, esc(text), reply_markup=markup(rows))
    except (SourceError, KeyError, ValueError, TypeError, TelegramAPIError):
        await db.set_commute_preference(chat, 'retry', now.timestamp() + 900)
        if p.state.get('error_day') != day:
            await db.set_commute_preference(chat, 'error_day', day)
            await bot.send_message(chat, 'План пока недоступен. Повторю попытку через 15 минут.')
    else:
        await db.set_commute_preference(chat, 'sent', day)


async def reminders(bot, db):
    while True:
        for chat in await db.commute_subscribers():
            try:
                await notify_one(bot, db, chat, datetime.now(MINSK))
            except TelegramAPIError:
                log.info('Не удалось доставить уведомление о поездке')
        await asyncio.sleep(30)
