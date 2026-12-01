import re
from datetime import timedelta
from html.parser import HTMLParser
from functools import lru_cache
from time import monotonic
from urllib.parse import quote
from urllib.error import URLError
from urllib.request import Request, urlopen

from .schedule import SourceError, Trip, at, normalize_stop

class RouteStops(HTMLParser):
    """Порядок остановок в каждом направлении выбранного маршрута."""
    def __init__(self, route_url):
        super().__init__()
        self.pattern = re.compile(re.escape(route_url) + r'/([a-z0-9-]+)/stop-(\d+)')
        self.current = None
        self.directions = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            match = self.pattern.fullmatch(dict(attrs).get('href') or '')
            self.current = (match.groups(), []) if match else None

    def handle_data(self, data):
        if self.current:
            self.current[1].append(data)

    def handle_endtag(self, tag):
        if tag == 'a' and self.current:
            (direction, stop_id), parts = self.current
            self.directions.setdefault(direction, []).append((' '.join(''.join(parts).split()), stop_id))
            self.current = None

    def destinations(self, origin, stop):
        for direction, stops in self.directions.items():
            boarded = False
            for name, stop_id in stops:
                if boarded and normalize_stop(name) == normalize_stop(stop):
                    yield direction, stop_id
                if normalize_stop(name) == normalize_stop(origin):
                    boarded = True


class ScheduleLinks(HTMLParser):
    def __init__(self, prefix, stop_id, weekday):
        super().__init__()
        self.pattern = re.compile(re.escape(prefix) + rf'/([1-7]+)/stop-{stop_id}/(\d{{1,2}})/(\d{{1,2}})')
        self.weekday = str(weekday)
        self.found = False
        self.links = {}

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        attrs = dict(attrs)
        href = attrs.get('href') or ''
        match = self.pattern.fullmatch(href)
        if not match or not attrs.get('data-time'):
            return
        self.found = True
        days, hour, minute = match.groups()
        hour, minute = int(hour), int(minute)
        if self.weekday in days and hour < 24 and minute < 60:
            self.links[href] = f'{hour:02d}:{minute:02d}'


class StopTimes(HTMLParser):
    def __init__(self):
        super().__init__()
        self.row = None
        self.cell = None
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag == 'td' and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag == 'td' and self.cell is not None:
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if len(self.row) == 2 and re.fullmatch(r'\d{2}:\d{2}', self.row[1]):
                self.rows.append((normalize_stop(self.row[0]), self.row[1]))
            self.row = self.cell = None


@lru_cache(maxsize=256)
def _fetch_page(url, interval):
    try:
        with urlopen(Request(url, headers={'User-Agent': 'BSUIR Commute Bot/1.0'}), timeout=8) as response:
            return response.read().decode('utf-8')
    except (URLError, OSError, UnicodeError):
        raise SourceError('ZippyBus: не удалось прочитать расписание') from None


def fetch_page(url):
    return _fetch_page(url, int(monotonic() // 600))


def timed_trip(html, day, route, stop, arrival, origin):
    table = StopTimes()
    table.feed(html)
    origin, destination = normalize_stop(origin), normalize_stop(stop)
    departed = None
    for name, clock in table.rows:
        when = at(day, clock)
        if name == origin:
            departed = when
        elif name == destination and when == arrival and departed and departed < arrival:
            return Trip(route, departed, arrival, stop, 'ZippyBus')
    return None


def route_stops(mode, route, load=fetch_page):
    slug = route.lower().translate(str.maketrans({'а': 'a', 'б': 'b', 'в': 'v', 'д': 'd',
                                                 'к': 'k', 'с': 's', 'т': 't', 'э': 'e'}))
    url = f'https://zippybus.com/by/minsk/{mode}/{quote(slug)}'
    stops = RouteStops(url)
    stops.feed(load(url))
    if not stops.directions:
        raise SourceError('Остановки маршрута не найдены')
    return url, stops


def stop_sequences(mode, routes):
    directions = {}
    for route in routes:
        _, stops = route_stops(mode, route)
        directions[route] = [[name for name, _ in seq] for seq in stops.directions.values()]
    return directions


def published_trips(lesson, stop, routes, settings, mode, origin, load=fetch_page):
    day = lesson.start.date()
    deadline = lesson.start - timedelta(minutes=settings['arrival'] + settings['campus'])
    cutoffs = {deadline - timedelta(minutes=extra) for extra in (0, settings['rain'], settings['snow'])}
    trips, issues = {}, []
    for route in routes:
        try:
            route_url, stops = route_stops(mode, route, load)
            for direction, stop_id in stops.destinations(origin, stop):
                prefix = f'{route_url}/{direction}'
                links = ScheduleLinks(prefix, stop_id, day.isoweekday())
                links.feed(load(f'{prefix}/stop-{stop_id}'))
                if not links.found:
                    raise SourceError('ZippyBus: изменился формат расписания')
                times = sorted(((at(day, clock), href) for href, clock in links.links.items()), reverse=True)
                for cutoff in sorted(cutoffs, reverse=True):
                    candidates = [(arrival, href) for arrival, href in times if arrival <= cutoff][:2]
                    for arrival, href in candidates:
                        if href not in trips:
                            trips[href] = timed_trip(load(href), day, route, stop, arrival, origin)
                        if trips[href]:
                            break
        except SourceError as error:
            issues.append(error)
    result = [trip for trip in trips.values() if trip]
    if not result and issues:
        raise issues[0]
    return result
