"""Экраны раздела и расчёт поездки по личным настройкам студента."""
import os
from pathlib import Path
from datetime import timedelta

from . import metro
from .schedule import (DEFAULTS, GROUP, SourceError, best_plan, csv_trips, first_lesson_options,
                       get_schedule, get_weather, google_trips, lessons_tomorrow, stable_key)
from .zippy import published_trips

MODES = {'bus': 'Автобус', 'tram': 'Трамвай', 'trolleybus': 'Троллейбус', 'metro': 'Метро'}
HOME_ROW = [('⬅️ Когда выходить', 'home')]
MENU = [[('📅 Завтра', 'tomorrow')], [('🚍 Маршрут', 'routes'), ('📚 Посещаемость', 'rules:0')],
        [('⚙️ Настройки', 'settings')], [('⬅️ Моё', 'my')]]
RULES = {'required': 'Обязательная', 'ask': 'Спросить вечером', 'skip': 'Всегда пропускать'}
RULE_ICONS = {'required': '✅', 'ask': '🤔', 'skip': '⏭️'}
LABELS = {'home': 'До остановки', 'campus': 'От остановки до корпуса', 'boarding': 'Запас на посадку',
          'arrival': 'Запас до начала пары', 'rain': 'Дождь', 'snow': 'Снег', 'evening': 'Время уведомления'}
SETTING_ICONS = {'home': '🚶', 'campus': '🏫', 'boarding': '🚋', 'arrival': '⏱️',
                 'rain': '🌧️', 'snow': '❄️', 'evening': '🔔'}



class Planner:
    def __init__(self, subgroup, state):
        self.subgroup = subgroup
        self.state = dict(state)
        routes = dict(state.get('routes', {}))
        for group, route in list(routes.items()):
            if route['mode'] == 'metro':
                for target in metro.CAMPUS_STATIONS:
                    if target == group or target not in routes:
                        routes[target] = metro.campus_route(target, route['lines'][0], route['origin'])
        self.state['routes'] = routes
        self.settings = DEFAULTS | state.get('settings', {})
        self.trip_file = Path(os.getenv('COMMUTE_TRIPS_FILE', 'trips.csv'))
        self.google_key = os.getenv('GOOGLE_ROUTES_KEY')

    def catalog(self):
        catalog = {}
        data = get_schedule()
        for name in ('schedules', 'nextSchedules'):
            for day in (data.get(name) or {}).values():
                for row in day or []:
                    subject, kind = row.get('subject'), row.get('lessonTypeAbbrev') or 'Пара'
                    if subject and int(row.get('numSubgroup') or 0) in (0, self.subgroup) and not row.get('announcement'):
                        catalog[stable_key(subject.casefold(), kind.casefold())] = f'{subject} · {kind}'
        return sorted(catalog.items(), key=lambda entry: entry[1].casefold())

    def rule_menu(self, page):
        catalog = self.catalog()
        rules = self.state.get('rules', {})
        rows = []
        for key, label in catalog[page * 7:page * 7 + 7]:
            mode = rules.get(key, 'required')
            rows.append([(f'{RULE_ICONS[mode]} {label[:42]}', f'rule:{key}')])
        navigation = []
        if page:
            navigation.append(('⬅️ Назад', f'rules:{page - 1}'))
        if len(catalog) > (page + 1) * 7:
            navigation.append(('➡️ Дальше', f'rules:{page + 1}'))
        title = '📚 Посещаемость\n✅ Обязательная · 🤔 Спросить вечером · ⏭️ Пропускать'
        return (title if catalog else 'В ИИС нет предметов для настройки.',
                  rows + ([navigation] if navigation else []) + [HOME_ROW])

    def settings_menu(self):
        settings = self.settings
        rows = [[(f'{SETTING_ICONS[key]} {LABELS[key]} · {value}' + (' мин' if key != 'evening' else ''), f'setting:{key}')]
                for key, value in settings.items()]
        rows.append([('🔔 Уведомления: ' + ('вкл' if self.state.get('notify') else 'выкл'), 'notify')])
        return ('⚙️ Настройки\nНоль отключает запас.', rows + [HOME_ROW])

    def trips(self, lesson, route, settings):
        stop, routes = route['stop'], route['lines']
        mode, origin = route['mode'], route['origin']
        if mode == 'metro':
            return metro.estimates(lesson, route, settings)
        matches = csv_trips(self.trip_file, lesson.start.date(), stop, routes, mode, origin) if self.trip_file.exists() else []
        if matches:
            return matches
        try:
            matches = published_trips(lesson, stop, routes, settings, mode, origin)
        except SourceError:
            if not self.google_key:
                raise
        if matches or not self.google_key:
            return matches
        return google_trips(self.google_key, lesson, stop, routes, settings, mode, origin)

    def make_tomorrow(self, now):
        target = now.date() + timedelta(days=1)
        lessons = lessons_tomorrow(get_schedule(), now.date(), self.subgroup)
        rules = self.state.get('rules', {})
        choices, stay = first_lesson_options(lessons, rules)
        if not choices:
            reason = 'В расписании нет пар.' if not lessons else 'Все пары отмечены как пропускаемые.'
            return f'📅 Завтра, {target:%d.%m}. Можно остаться дома.\n{reason}', [HOME_ROW]

        weather_issue = ''
        try:
            forecast = get_weather(target)
        except (SourceError, KeyError, ValueError, TypeError):
            forecast = {}
            weather_issue = 'Прогноз недоступен. Время рассчитано без поправки на погоду.'

        picked = self.state.get('choice:' + target.isoformat())
        valid = {lesson.key for lesson in choices} | ({'stay'} if stay else set())
        if picked not in valid:
            picked = None
        lines = [f'📅 Завтра, {target:%d.%m} · {GROUP} · подгруппа {self.subgroup}']
        if len(choices) > 1 or stay:
            if picked == 'stay':
                lines.append('Выбрано: остаться дома.')
            elif picked:
                selected = next(lesson for lesson in choices if lesson.key == picked)
                lines.append(f'Выбрано: ехать к {selected.start:%H:%M}.')
            else:
                lines.append('Выбери, к какой паре ехать. По умолчанию — к первой из списка.')
        if weather_issue:
            lines.append(weather_issue)

        buttons = []
        for lesson in choices:
            mode = 'обязательная' if lesson.exam else RULES[rules.get(lesson.rule, 'required')].lower()
            where = f'корпус {lesson.building}' if lesson.building else 'корпус не указан однозначно'
            room = ', '.join(lesson.rooms) or 'без аудитории'
            lines.append(f'\n{lesson.start:%H:%M} · {lesson.subject} · {lesson.kind}\n{where}, {room} · {mode}')
            manual = self.state.get('route:' + lesson.key)
            group = ('1' if lesson.building <= 3 else '4') if lesson.building in (1, 2, 3, 4, 5) else manual
            route = self.state.get('routes', {}).get(group)
            if route:
                settings = self.settings | self.state.get(f'walk_{group}', {})
                stop, rides = route['stop'], route['lines']
                lines.append(f"{MODES[route['mode']]}: «{route['origin']}» → «{stop}» · №" + (' → №' if route['mode'] == 'metro' else ' или №').join(rides))
                try:
                    plan = best_plan(lesson, self.trips(lesson, route, settings), forecast, settings)
                except (SourceError, OSError, KeyError, TypeError, ValueError):
                    plan = None
                if plan:
                    if plan.trip.source == 'интервалы метро':
                        legs = metro.segments(route)
                        minutes = int((plan.trip.arrive - plan.trip.depart).total_seconds() // 60)
                        lines.append(f'Выйти в {plan.leave:%H:%M} · на платформе к {plan.trip.depart:%H:%M}.')
                        if len(legs) == 2:
                            lines.append(f'Переход: «{legs[0][2]}» → «{legs[1][1]}».')
                        lines.append(f'В метро ≈ {minutes} мин с ожиданием · выход на станции ≈ {plan.trip.arrive:%H:%M} · '
                                     f'у корпуса ≈ {plan.reach:%H:%M}.')
                    else:
                        lines.append(f'Выйти в {plan.leave:%H:%M} · №{plan.trip.route} в {plan.trip.depart:%H:%M} · '
                                     f'у корпуса в {plan.reach:%H:%M} (по расписанию, {plan.trip.source})')
                    if plan.before or plan.after:
                        lines.append(f'Запас по погоде: +{plan.before} мин до посадки, +{plan.after} мин после высадки.')
                else:
                    lines.append('Подтверждённого рейса нет. Проверь расписание транспорта вручную.')
            else:
                lines.append('Настрой поездку в разделе «Маршрут».')
            if lesson.building not in (1, 2, 3, 4, 5):
                buttons.append([(f'🚋 {lesson.start:%H:%M} · К корпусам 4–5', f'route:{target}:{lesson.key}:4'),
                                (f'🚋 {lesson.start:%H:%M} · К корпусам 1–3', f'route:{target}:{lesson.key}:1')])
            if len(choices) > 1 or stay:
                mark = '✅' if picked == lesson.key else '🚋'
                buttons.append([(f'{mark} Еду к {lesson.start:%H:%M} · {lesson.subject[:28]}',
                                 f'pick:{target.isoformat()}:{lesson.key}')])
        if stay:
            buttons.append([('✅ Остаться дома' if picked == 'stay' else '😴 Остаться дома',
                             f'pick:{target.isoformat()}:stay')])
        result = '\n'.join(lines)
        if len(result) > 3900:
            result = result[:3850] + '\n…'
        return result, buttons + [HOME_ROW]
