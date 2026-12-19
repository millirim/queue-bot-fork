"""Постоянная очередь: желающие выше, затем меньше сдано и сохранённый приоритет.

При обновлении db.py фиксирует прежний жребий желающих и алфавит остальных.
Будущая сдача ставит человека в конец группы с новым числом сданных.
Отмена и −1 возвращают сохранённый приоритет. Обмены применяются поверх порядка.
"""
import random
from dataclasses import dataclass, replace

WANT = "🙋"
FULL = "⭐"   # сдано всё по предмету


def is_full(done: int, total: int) -> bool:
    """Сдал все работы по предмету (total = 0 — предмет без работ, звёздочку не даём)."""
    return total > 0 and done >= total
LOT_BITS = 62  # помещается в INTEGER SQLite

_rnd = random.SystemRandom()

RULES = (
    f"{WANT} <b>Сверху</b> — кто нажал «Хочу сдать следующее». Среди них раньше тот, у кого "
    "<b>меньше сдано</b>, а при равенстве — по сохранённому приоритету.\n"
    "⬇️ <b>Ниже</b> — все остальные: у кого меньше сдано, тот выше; при равенстве — по сохранённому приоритету.\n"
    "❌ <b>В самом низу</b> — кто ещё не зашёл в бота: у них нет приоритета.\n"
    "✅ Сдал работу — жми «Сдал»: счётчик +1, а отметка «хочу сдать» снимается. "
    "Ошибся — «Отменить» в течение минуты, позже — «🙏 Попросить −1» (решает староста).\n"
    "📌 Текущие места сохранены. После новой сдачи — в конец группы с таким числом сданных. Приоритет не меняется в полночь или от поднятия руки.\n"
    "↩️ Отмена и −1 возвращают прежний сохранённый приоритет. Старосты и админы могут поставить себе −1 без заявки.\n"
    "🔁 <b>Обмен</b>: двое по обоюдному согласию меняются местами по предмету — места остальных не двигаются. "
    "Обмен действует, пока кто-то из двоих не сдал; потом оба на своих местах. Обмен — один на каждую работу: "
    "следующий можно после того, как сдано на одну больше.\n"
    f"{FULL} Сдал все работы по предмету — звёздочка у имени."
)


def draw_lot() -> int:
    """Жребий: равномерное случайное целое от 0 до 2^62 − 1."""
    return _rnd.getrandbits(LOT_BITS)


@dataclass
class Row:
    student_id: int
    name: str
    done: int          # сколько работ сдано
    wants: bool        # нажал «хочу сдать следующее»
    lot: int | None    # жребий среди желающих с равным числом сданных
    in_bot: bool = True  # False — ещё не зашёл в бота, без приоритета
    subgroup: int = 0    # 1, 2; 0 — не указана (подгруппа — только фильтр просмотра, на порядок не влияет)
    swapped: bool = False  # стоит на чужом месте по обмену (apply_swaps)
    plain_rank: int | None = None
    want_rank: int | None = None
    effect: tuple[int, str] = (0, '')


def order(rows: list[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: (
        not r.wants,
        not r.wants and not r.in_bot,
        -r.effect[0],
        r.done,
        (r.want_rank if r.want_rank is not None else (r.lot or 0)) if r.wants
        else (r.plain_rank if r.plain_rank is not None else 0),
        r.name.casefold(),
    ))


def apply_swaps(rows: list[Row], pairs: list[tuple[int, int]]) -> list[Row]:
    """Обмен местами: каждая пара (a, b) меняется местами в уже готовой очереди. Место любого третьего не меняется.
    Обмен «спит» (ничего не меняет), пока двое не в одном блоке очереди — оба с 🙋 или оба без и оба в боте:
    так блоки «хотят сдать» и «остальные» не перемешиваются. У человека не больше одного обмена на предмет
    (это следит db), поэтому цепочек нет."""
    rows = list(rows)
    at = {r.student_id: i for i, r in enumerate(rows)}
    for a, b in pairs:
        if a not in at or b not in at:
            continue
        i, j = at[a], at[b]
        ra, rb = rows[i], rows[j]
        if not (ra.in_bot and rb.in_bot) or ra.wants != rb.wants:
            continue
        rows[i], rows[j] = replace(rb, swapped=True), replace(ra, swapped=True)
        at[a], at[b] = j, i
    return rows


def tag_effect(tags, scope, person, today):
    score, marks = 0, []
    for tag in tags.values():
        if scope not in tag["scopes"] or (tag["until"] and tag["until"] < today):
            continue
        if person in tag["assigned"].get(scope, []) or person in tag["assigned"].get("*", []):
            score += tag["points"]
            if tag["public"]:
                marks.append(tag["icon"])
    return score, "".join(marks)


def custom_order(queue, people, effects):
    """Сначала сумма, затем порядок добавления. Ручные места занимают слоты до обменов."""
    entries = queue["entries"]
    active = [p for p in entries if p in people and not entries[p].get("done")]
    active.sort(key=lambda p: -entries[p]["score"] - effects[p][0])
    fixed = sorted((entries[p]["place"], p) for p in active if entries[p].get("place"))
    free = [p for p in active if not entries[p].get("place")]
    for place, person in fixed:
        free.insert(place - 1, person)
    for pair in queue["swaps"].values():
        a, b = pair["a"], pair["b"]
        if pair["status"] == "active" and a in free and b in free:
            i, j = free.index(a), free.index(b)
            free[i], free[j] = b, a
    finished = sorted((e["done"], p) for p, e in entries.items() if p in people and e.get("done"))
    return free, [p for _, p in finished]
