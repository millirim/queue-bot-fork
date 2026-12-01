"""Оценка дневной поездки по схеме и интервалам Минского метрополитена.

Источник: https://metropoliten.by/information/schedule/ (график с 24.08.2026).
Поездка между соседними станциями оценена по среднему времени перегона линии.
"""
from datetime import timedelta
from math import ceil

from .schedule import Trip

NAMES = {'1': 'Московская', '2': 'Автозаводская', '3': 'Зеленолужская'}
STATIONS = {
    '1': ('Малиновка', 'Петровщина', 'Михалово', 'Грушевка', 'Институт культуры', 'Площадь Ленина',
          'Октябрьская', 'Площадь Победы', 'Площадь Якуба Коласа', 'Академия наук', 'Парк Челюскинцев',
          'Московская', 'Восток', 'Борисовский тракт', 'Уручье'),
    '2': ('Могилёвская', 'Автозаводская', 'Партизанская', 'Тракторный завод', 'Пролетарская',
          'Первомайская', 'Купаловская', 'Немига', 'Фрунзенская', 'Молодёжная', 'Пушкинская',
          'Спортивная', 'Кунцевщина', 'Каменная горка'),
    '3': ('Слуцкий Гостинец', 'Неморшанский Сад', 'Аэродромная', 'Ковальская Слобода',
          'Вокзальная', 'Площадь Франтишка Богушевича', 'Юбилейная площадь'),
}
END_TO_END = {'1': 28, '2': 27, '3': 12.5}
TRANSFERS = {(1, 2): ('Октябрьская', 'Купаловская'), (1, 3): ('Площадь Ленина', 'Вокзальная'),
             (2, 3): ('Фрунзенская', 'Юбилейная площадь')}
TRANSFER_MINUTES = 5

# Верхние границы часовых интервалов в минутах, начиная с 06:00:
# понедельник–четверг, пятница, выходные. Для линии 3 все будни одинаковы.
HEADWAYS = {
    '1': (
        (6, 2, 2, 4.5, 5, 5, 5, 5, 5, 5, 4.5, 2.5, 2.5, 5, 6.5, 10, 12),
        (6, 2, 2, 4.5, 5, 5, 5, 5, 5, 4, 2.5, 2.5, 4, 5, 6.5, 10, 12),
        (7.5, 6, 6, 6, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 5.5, 6, 8.5, 12),
    ),
    '2': (
        (6, 2, 3, 5, 6, 6, 6, 6, 5, 4.5, 3, 2.5, 3, 5, 7, 9, 10),
        (6, 2, 3, 5, 6, 6, 6, 6, 4.5, 3, 2.5, 2.5, 3.5, 6, 7, 10, 11),
        (7, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6, 6.5, 8, 10, 11.5),
    ),
    '3': (
        (7, 5, 5, 7, 7, 7, 7, 7, 7, 7, 7, 5, 5, 8, 9, 11, 13),
        (7, 5, 5, 7, 7, 7, 7, 7, 7, 7, 7, 5, 5, 8, 9, 11, 13),
        (7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 7, 8, 8, 10, 12),
    ),
}


CAMPUS_STATIONS = {'1': 'Академия наук', '4': 'Площадь Якуба Коласа'}


def campus_route(building, line, origin):
    return dict(mode='metro', lines=[line] if line == '1' else [line, '1'],
                origin=origin, stop=CAMPUS_STATIONS[building])


def segments(route):
    first, last = route['lines'][0], route['lines'][-1]
    if first == last:
        return [(first, route['origin'], route['stop'])]
    pair = tuple(sorted((int(first), int(last))))
    a, b = TRANSFERS[pair]
    if int(first) != pair[0]:
        a, b = b, a
    return [(first, route['origin'], a), (last, b, route['stop'])]


def ride_minutes(line, start, end):
    stations = STATIONS[line]
    count = abs(stations.index(start) - stations.index(end))
    return ceil(count * END_TO_END[line] / (len(stations) - 1))


def estimates(lesson, route, settings):
    """Generate candidate platform arrival times; these are not train departures."""
    legs = segments(route)
    date = lesson.start.date()
    day = 2 if date.weekday() >= 5 else int(date.weekday() == 4)
    latest = lesson.start - timedelta(minutes=settings['campus'] + settings['arrival'])
    # Covers the maximum ride, two waits, transfer, and the configured weather buffer.
    earliest = latest - timedelta(minutes=150 + settings['snow'] + settings['rain'])
    ready = earliest
    while ready <= latest:
        end = ready
        for i, (line, start, stop) in enumerate(legs):
            if i:
                end += timedelta(minutes=TRANSFER_MINUTES)
            duration = ride_minutes(line, start, stop)
            if duration:
                if not 6 <= end.hour < 23 or end.date() != date:
                    break
                wait = ceil(HEADWAYS[line][day][end.hour - 6])
                end += timedelta(minutes=wait + duration)
        else:
            if end <= latest and ready.date() == date and 6 <= ready.hour < 23:
                yield Trip(' → '.join(route['lines']), ready, end, route['stop'], 'интервалы метро')
        ready += timedelta(minutes=1)
