import csv
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from http.client import InvalidURL
from functools import lru_cache
from time import monotonic
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    MINSK = ZoneInfo('Europe/Minsk')
except ZoneInfoNotFoundError:
    MINSK = timezone(timedelta(hours=3))

IIS = 'https://iis.bsuir.by/api/v1'
GROUP = '513802'
DAYS = ('Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье')
HOME_STOP = 'Поликлиника №18'
class SourceError(Exception):
    pass


def request_json(source, url, body=None, headers=None, timeout=12):
    headers = dict(headers or {})
    payload = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        payload = json.dumps(body).encode()
    try:
        with urlopen(Request(url, payload, headers), timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        raise SourceError(f'{source}: HTTP {error.code}') from None
    except (URLError, OSError, ValueError, InvalidURL):
        raise SourceError(f'{source}: нет ответа или пришли неверные данные') from None


def parse_date(value):
    if not value:
        return None
    if '.' in value:
        return datetime.strptime(value, '%d.%m.%Y').date()
    return date.fromisoformat(value[:10])


def at(day, clock):
    return datetime.combine(day, time.fromisoformat(clock), MINSK)


@dataclass(frozen=True)
class Lesson:
    start: datetime
    subject: str
    kind: str
    rooms: tuple
    exam: bool = False

    @property
    def building(self):
        numbers = set()
        for room in self.rooms:
            match = re.search(r'[-–]\s*(\d+)\s*(?:к(?:орп(?:ус)?)?\.?|$)', room, re.I)
            if match:
                numbers.add(int(match[1]))
            else:
                match = re.search(r'корп(?:ус|\.)?\s*№?\s*(\d+)', room, re.I)
                if match:
                    numbers.add(int(match[1]))
        return next(iter(numbers)) if len(numbers) == 1 else None

    @property
    def rule(self):
        return stable_key(self.subject.casefold(), self.kind.casefold())

    @property
    def key(self):
        return stable_key(self.start.isoformat(), self.rule, *sorted(self.rooms))


def stable_key(*items):
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()[:16]


def lessons_for(data, day, week, subgroup):
    if not isinstance(data, dict) or not {'schedules', 'exams'} & data.keys():
        raise SourceError('ИИС: неожиданный формат расписания')
    rows = []
    session_start = parse_date(data.get('startExamsDate'))
    session_end = parse_date(data.get('endExamsDate'))
    session = session_start is not None and session_end is not None and session_start <= day <= session_end
    schedule_sources = (('schedules', 'startDate', 'endDate'),
                        ('nextSchedules', 'startDateNextSemester', 'endDateNextSemester'))
    for name, first, last in schedule_sources:
        schedule = data.get(name) or {}
        if not schedule:
            continue
        start = parse_date(data.get(first))
        end = parse_date(data.get(last))
        if (name == 'nextSchedules' and start is None) or (name == 'schedules' and session):
            continue
        if (start and day < start) or (end and day > end):
            continue
        schedule_week = week
        if name == 'nextSchedules' and start:
            week_start = start - timedelta(days=start.weekday())
            schedule_week = ((day - week_start).days // 7) % 4 + 1
        for row in schedule.get(DAYS[day.weekday()], []) or []:
            if int(row.get('numSubgroup') or 0) not in (0, subgroup) or row.get('announcement'):
                continue
            weeks = row.get('weekNumber') or []
            lower = parse_date(row.get('startLessonDate'))
            upper = parse_date(row.get('endLessonDate'))
            if (lower and day < lower) or (upper and day > upper):
                continue
            if weeks and schedule_week is None:
                raise SourceError('ИИС: не удалось определить учебную неделю')
            if not weeks or schedule_week in map(int, weeks):
                rows.append((row, False))

    for row in data.get('exams') or []:
        if parse_date(row.get('dateLesson') or row.get('startLessonDate')) == day:
            rows.append((row, True))

    lessons = {}
    for row, exam in rows:
        if int(row.get('numSubgroup') or 0) not in (0, subgroup) or row.get('announcement'):
            continue
        if not row.get('startLessonTime'):
            raise SourceError('ИИС: в занятии отсутствует время начала')
        lesson = Lesson(at(day, row['startLessonTime']), row.get('subject') or 'Занятие',
                        row.get('lessonTypeAbbrev') or ('Экзамен' if exam else 'Пара'),
                        tuple(row.get('auditories') or ()), exam)
        lessons[lesson.key] = lesson
    return sorted(lessons.values(), key=lambda lesson: (lesson.start, not lesson.exam, lesson.subject))


@lru_cache(maxsize=32)
def _cached_json(source, url, interval):
    return request_json(source, url)


def public_json(source, url):
    return _cached_json(source, url, int(monotonic() // 600))


def get_schedule():
    return public_json('ИИС', f'{IIS}/schedule?studentGroup={GROUP}')


def lessons_tomorrow(data, today, subgroup):
    tomorrow = today + timedelta(days=1)
    try:
        raw_week = public_json('ИИС, учебная неделя', f'{IIS}/schedule/current-week')
        week = int(raw_week)
    except (SourceError, TypeError, ValueError):
        week = 0
    if week in range(1, 5):
        week = (week - 1 + (today.weekday() == 6)) % 4 + 1
    start = parse_date(data.get('startDate')) if isinstance(data, dict) else None
    if start and today < start <= tomorrow:
        week = 1
    return lessons_for(data, tomorrow, week or None, subgroup)


def first_lesson_options(lessons, rules):
    choices = []
    for lesson in lessons:
        rule = 'required' if lesson.exam else rules.get(lesson.rule, 'required')
        if rule == 'skip':
            continue
        choices.append(lesson)
        if rule == 'required':
            return choices, False
    return choices, True


@dataclass(frozen=True)
class Trip:
    route: str
    depart: datetime
    arrive: datetime
    stop: str
    source: str


@dataclass(frozen=True)
class Plan:
    leave: datetime
    reach: datetime
    trip: Trip
    before: int
    after: int


DEFAULTS = {'home': 10, 'campus': 20, 'boarding': 5, 'arrival': 5,
            'rain': 5, 'snow': 10, 'evening': '21:00'}


def get_weather(day):
    params = urlencode({'latitude': 53.90, 'longitude': 27.61, 'timezone': 'Europe/Minsk',
                        'hourly': 'weather_code,precipitation_probability',
                        'start_date': day, 'end_date': day})
    result = public_json('Open-Meteo', 'https://api.open-meteo.com/v1/forecast?' + params)
    hourly = result['hourly']
    forecast = {}
    columns = zip(hourly['time'], hourly['weather_code'], hourly['precipitation_probability'], strict=True)
    for stamp, code, probability in columns:
        hour = datetime.fromisoformat(stamp).replace(tzinfo=MINSK)
        forecast[hour] = (code, probability)
    if len(forecast) != 24 or any(code is None for code, _ in forecast.values()):
        raise SourceError('Open-Meteo: неполный прогноз')
    return forecast


def weather_pad(forecast, start, end, settings):
    if start >= end:
        return 0
    padding = [0]
    hour = start.replace(minute=0, second=0, microsecond=0)
    while hour < end:
        code, probability = forecast.get(hour, (None, 0))
        if code in (71, 73, 75, 77, 85, 86):
            padding.append(settings['snow'])
        elif code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99) or (probability or 0) >= 60:
            padding.append(settings['rain'])
        hour += timedelta(hours=1)
    return max(padding)


def best_plan(lesson, trips, forecast, settings):
    deadline = lesson.start - timedelta(minutes=settings['arrival'])
    candidates = []
    for trip in trips:
        boarding = trip.depart - timedelta(minutes=settings['boarding'])
        leave = boarding - timedelta(minutes=settings['home'])
        reach = trip.arrive + timedelta(minutes=settings['campus'])
        before = after = 0
        while True:
            new_before = weather_pad(forecast, leave - timedelta(minutes=before), boarding, settings)
            new_after = weather_pad(forecast, trip.arrive, reach + timedelta(minutes=after), settings)
            if (before, after) == (new_before, new_after):
                break
            before, after = new_before, new_after
        reach += timedelta(minutes=after)
        if reach <= deadline:
            candidates.append(Plan(leave - timedelta(minutes=before), reach, trip, before, after))
    return max(candidates, key=lambda p: (p.leave, -p.reach.timestamp()), default=None)


def csv_trips(path, day, stop, routes, mode, origin):
    trips = []
    with Path(path).open(encoding='utf-8-sig', newline='') as file:
        for row in csv.DictReader(file):
            if row['date'] != day.isoformat() or row['route'] not in routes or row['stop'] != stop:
                continue
            if (row.get('mode') or 'tram') != mode or normalize_stop(row.get('origin') or HOME_STOP) != normalize_stop(origin):
                continue
            depart, arrive = at(day, row['depart']), at(day, row['arrive'])
            if arrive <= depart:
                raise ValueError('время прибытия должно быть позже посадки')
            trips.append(Trip(row['route'], depart, arrive, stop, 'таблица рейсов'))
    return trips


def google_trips(key, lesson, stop, routes, settings, mode, origin):
    url = 'https://routes.googleapis.com/directions/v2:computeRoutes'
    headers = {'X-Goog-Api-Key': key, 'X-Goog-FieldMask': 'routes.legs.steps.transitDetails'}
    deadline = lesson.start - timedelta(minutes=settings['arrival'] + settings['campus'])
    trips = {}
    for minutes in dict.fromkeys((0, settings['rain'], settings['snow'])):
        target = deadline - timedelta(minutes=minutes)
        result = request_json('Google Routes', url, {
            'origin': {'address': f'{origin}, остановка, Минск, Беларусь'},
            'destination': {'address': f'{stop}, остановка, Минск, Беларусь'},
            'travelMode': 'TRANSIT', 'computeAlternativeRoutes': True, 'languageCode': 'ru',
            'transitPreferences': {'allowedTravelModes': [{'tram': 'LIGHT_RAIL', 'bus': 'BUS', 'trolleybus': 'BUS'}[mode]]},
            'arrivalTime': target.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
        }, headers)
        for route in result.get('routes', []):
            steps = [step['transitDetails'] for leg in route.get('legs', [])
                     for step in leg.get('steps', []) if step.get('transitDetails')]
            if len(steps) != 1:
                continue
            details = steps[0]
            transit_line = details.get('transitLine', {})
            line = transit_line.get('nameShort', '').strip()
            vehicle = transit_line.get('vehicle', {}).get('type')
            if line not in routes or vehicle != {'tram': 'TRAM', 'bus': 'BUS', 'trolleybus': 'TROLLEYBUS'}[mode]:
                continue
            stops = details.get('stopDetails', {})
            departure = stops.get('departureStop', {}).get('name', '')
            arrival = stops.get('arrivalStop', {}).get('name', '')
            if normalize_stop(origin) != normalize_stop(departure) or normalize_stop(stop) != normalize_stop(arrival):
                continue
            depart = datetime.fromisoformat(stops['departureTime']).astimezone(MINSK)
            arrive = datetime.fromisoformat(stops['arrivalTime']).astimezone(MINSK)
            if depart.date() == lesson.start.date() and depart < arrive:
                trips[(line, depart, arrive)] = Trip(line, depart, arrive, stop, 'Google Maps')
    return list(trips.values())


def normalize_stop(name):
    name = name.casefold().replace('паліклініка', 'поликлиника')
    name = name.replace('берасцянская', 'берестянская').replace('хмяльніцкага', 'хмельницкого')
    return re.sub(r'[^а-яёіўa-z0-9]', '', name)
