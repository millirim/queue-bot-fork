"""Общие экраны бота и веба. Действия разрешаются заново по текущему состоянию."""
import hashlib
import random
from datetime import date, timedelta

from common import esc, is_creator, send, short_name, web_role
from db import UNDO_SECONDS, local_now
from ranking import custom_order, tag_effect


class Invalid(ValueError):
    pass


def check(condition, message="Действие недоступно или кнопка устарела"):
    if not condition:
        raise Invalid(message)


def number(value, minimum, maximum):
    try:
        n = int(value)
    except ValueError:
        n = minimum - 1
    check(minimum <= n <= maximum, f"Введите целое число от {minimum} до {maximum}")
    return n


async def screen(db, bot, chat, code="home", value=None, view=None):
    check(isinstance(code, str) and code.isascii() and len(code) <= 61)
    check(value is None or isinstance(value, str))
    async with db.custom_lock:
        student = await db.student_by_chat(chat)
        role = web_role(chat, student)
        roles = ("user", "starosta", "admin")
        check(role and (view is None or view in roles and roles.index(view) <= roles.index(role)))
        current = view or role

        async def allowed(key):
            return (is_creator(chat) and role == current) or await db.feature_on(key, current)

        panel = Panel()
        panel.db = db
        panel.manage = current != "user" and await allowed("custom_queue")
        panel.force = current != "user" and await allowed("force_swap")
        panel.swap = await allowed("swap")
        panel.me = str(student.id) if student else ""
        panel.name = student.name if student else f"Создатель (ID {chat})"
        panel.people = {str(s.id): s for s in await db.students()}
        panel.subjects = {f"s{s.id}": s.title for s in await db.subjects()}
        panel.state = await db.custom_state()
        panel.queues = panel.state["queues"]
        panel.tags = panel.state["tags"]
        panel.now = local_now()
        panel.today = panel.now.date().isoformat()
        panel.outbox = []
        route, _, action = code.partition("~")
        await panel.draw(route, action, value)
        if action:
            check(panel.matched)
            if panel.prompt:
                return {"title": panel.prompt, "lines": [], "prompt": panel.prompt,
                        "buttons": [{"label": "Отмена", "code": route}]}
            await db.save_custom(panel.state)
            await db.log_action(chat, panel.name, f"{panel.title} · {panel.matched} {panel.detail}"
                                + (" · веб" if view else ""))
            await panel.draw(panel.after)
        result = dict(title=panel.title, lines=panel.lines, buttons=panel.buttons)
    for recipient, text in panel.outbox:
        await send(bot, recipient, esc(text))
    return result


class Panel:
    def next_id(self):
        self.state["next"] += 1
        return str(self.state["next"] - 1)

    def link(self, label, code):
        self.buttons.append(dict(label=label, code=code))

    def do(self, label, key, prompt=""):
        self.buttons.append(dict(label=label, code=self.route + "~" + key, prompt=prompt))
        if key != self.action:
            return False
        self.matched = label
        if prompt and self.value is None:
            self.prompt = prompt
            return False
        if prompt:
            self.value = " ".join(self.value.split())
            check(0 < len(self.value) <= 60, "Нужно от 1 до 60 символов")
            self.detail = self.value
        return True

    def notify(self, p, text):
        if p in self.people and self.people[p].linked:
            self.outbox.append((self.people[p].chat_id, text))

    async def draw(self, route, action="", value=None):
        self.route = self.after = route
        self.action, self.value = action, value
        self.matched = self.prompt = self.detail = ""
        self.buttons, self.lines = [], []
        kind, scope, arg, extra = (route.split(".") + [""] * 3)[:4]
        self.visible = {k: q for k, q in self.queues.items()
                        if self.manage or (not q["hidden"] and self.me in q["entries"])}
        if kind == "home":
            self.title = "Особые очереди"
            for k, q in self.visible.items():
                self.link(("🔒 " if q["hidden"] else "📋 ") + q["name"], "q." + k)
            if not self.visible:
                self.lines.append("Пока нет доступных очередей.")
            if self.manage:
                if self.do("＋ Создать очередь", "new", "Название очереди"):
                    k = "q" + self.next_id()
                    self.queues[k] = dict(name=self.value, hidden=True, entries={}, swaps={})
                    self.after = "add." + k
                self.link("🏷 Настроить параметры", "tags")
            if self.force or self.manage or any(t["scopes"] for t in self.tags.values() if t["public"]):
                self.link("📚 Предметы · параметры и обмены", "subjects")
            return
        if kind == "subjects":
            self.title = "Обычные очереди"
            for k, title in self.subjects.items():
                self.link(title, "subject." + k)
        elif kind in ("tags", "tag", "attach"):
            check(self.manage)
            self.settings(kind, scope)
        elif kind == "assign":
            check(scope in self.visible or scope in self.subjects)
            self.assign(scope, arg, extra)
        elif scope in self.subjects:
            self.title = self.subjects[scope]
            if kind == "subject":
                self.tag_links(scope)
            else:
                check(kind == "exchange")
            if kind == "exchange":
                check(self.force and arg and (not extra or extra != arg))
            if self.force:
                await self.subject_swaps(scope, arg, extra)
        else:
            check(scope in self.visible)
            self.queue_page(kind, scope, arg, extra)
        self.link("‹ Все особые очереди", "home")

    def queue_page(self, kind, scope, arg, extra):
        q = self.visible[scope]
        self.title = q["name"]
        entries = q["entries"]
        effects = {p: tag_effect(self.tags, scope, p, self.today) for p in entries}
        active, finished = custom_order(q, self.people, effects)
        back = "q." + scope
        if kind in ("q", "preview"):
            if kind == "preview":
                check(self.manage)
                self.title += " · вид студента"
            elif q["hidden"]:
                self.lines.append("🔒 Скрыта от студентов")
            self.lines.append(f"Сдали {len(finished)} из {len(active + finished)}")
            exchanged = {w[k] for w in q["swaps"].values() if w["status"] == "active" for k in ("a", "b")}
            for i, p in enumerate(active, 1):
                marks = ("📌" if entries[p].get("pin") else "") + effects[p][1] + ("🔁" if p in exchanged else "")
                self.lines.append(f"{i}. {marks} {short_name(self.people[p].name)}" + (" 👈" if p == self.me else ""))
            if finished:
                self.lines.append("Сдали")
                for i, p in enumerate(finished, 1):
                    self.lines.append(f"⭐ {i}. {short_name(self.people[p].name)}")
            if kind == "preview":
                self.link("‹ Управление", back)
                return
            if self.me in active:
                self.lines[0] += f" · Твоё место — {active.index(self.me)+1} из {len(active)}"
            if self.me in entries:
                self.completion(q, self.me, False)
            self.link("↻ Обновить", back)
            self.tag_links(scope)
            if self.manage:
                self.link("👥 Состав и места", "people." + scope)
                self.link("＋ Добавить", "add." + scope)
                self.link("🎲 Перемешать", "shuffle." + scope)
                self.link("👁 Предпросмотр", "preview." + scope)
                if self.do("Открыть студентам" if q["hidden"] else "Скрыть", "show" if q["hidden"] else "hide"):
                    q["hidden"] = not q["hidden"]
                if self.do("Переименовать", "rename", "Новое название"):
                    q["name"] = self.value
            self.exchanges(q, scope, active)
            return

        if kind != "shuffle":
            self.link("‹ В очередь", back)
        if kind == "pair":
            self.exchanges(q, scope, active, arg, extra)
            return
        check(self.manage)
        if kind == "shuffle":
            self.link("Отмена", back)
            groups = {}
            for p in entries:
                if p in active and not entries[p].get("place"):
                    groups.setdefault(entries[p]["score"] + effects[p][0], []).append(p)
            groups = [g for g in groups.values() if len(g) > 1]
            if not groups:
                self.lines.append("Нет двух ожидающих с одинаковым приоритетом и свободными местами.")
                return
            self.lines.extend([
                "⚠️ Перемешать очередь? Вернуть прежний порядок одной кнопкой нельзя.",
                f"Участников жеребьёвки — {sum(map(len, groups))}. Перемешаются только ожидающие с равным приоритетом.",
                "Ручные места и порядок сдавших сохранятся. Обмены применятся поверх нового порядка.",
            ])
            # Повторное нажатие и подтверждение после изменения списка недействительны.
            snapshot = repr((q, groups, active, self.me)).encode()
            version = hashlib.sha256(snapshot).hexdigest()[:16]
            if self.do("🎲 Да, перемешать", "confirm" + version):
                replacements = {}
                for group in groups:
                    shuffled = group.copy()
                    random.SystemRandom().shuffle(shuffled)
                    replacements.update(zip(group, shuffled))
                # custom_order разрешает равенство по порядку записей в снимке.
                order = [replacements.get(p, p) for p in entries]
                q["entries"] = {p: entries[p] for p in order}
                q["draw"] = self.next_id()
                self.after = back
        elif kind == "add":
            self.lines.append("Добавление сохраняет текущие места и сдачи.")
            for group in range(3):
                if self.do(f"Подгруппа {group}" if group else "Вся группа", f"g{group}"):
                    for p, person in self.people.items():
                        if not group or person.subgroup == group:
                            entries.setdefault(p, dict(score=0))
                    self.after = back
            for p, person in self.people.items():
                if p not in entries and self.do("＋ " + person.name, p):
                    entries[p] = dict(score=0)
        elif kind == "people":
            for i, p in enumerate(active + finished, 1):
                prefix = f"⭐ {i-len(active)}. " if p in finished else f"{i}. "
                suffix = "" if self.people[p].linked else " · нет в боте"
                self.link(prefix + self.people[p].name + suffix, f"person.{scope}.{p}")
        else:
            check(kind == "person" and arg in entries and arg in self.people)
            self.title += " · " + self.people[arg].name
            e = entries[arg]
            self.completion(q, arg, True)
            if arg in active:
                self.lines += [f"Место {active.index(arg)+1} из {len(active)}",
                               f"Личный приоритет {e['score']} · параметры {effects[arg][0]:+d}"]
                if self.do("Изменить личный приоритет", "score", "От −999 до 999"):
                    e["score"] = number(self.value, -999, 999)
                for key, title in (("pin", "📌 Закрепить"), ("move", "Переместить скрыто")):
                    if self.do(title, key, f"Место 1–{len(active)}, +N вниз, -N вверх, <N перед номером, >N после"):
                        op = self.value[0]
                        if op in "+-":
                            place = active.index(arg) + 1 + number(self.value, -len(active), len(active))
                        elif op in "<>":
                            target = number(self.value[1:], 1, len(active)) - 1
                            check(active[target] != arg, "Выберите другого участника")
                            place = target + 1 - int(active.index(arg) < target) + int(op == ">")
                        else:
                            place = number(self.value, 1, len(active))
                        check(1 <= place <= len(active), "Позиция вне очереди")
                        self.detail = f"место №{place}"
                        check(not any(entries[p].get("place") == place and p != arg for p in active),
                              "Место уже закреплено. Сначала освободите его.")
                        e.update(place=place, pin=key == "pin")
                if e.get("place") and self.do(f"Освободить место №{e['place']}", "release"):
                    e.update(place=0, pin=False)
                if self.do("Убрать из очереди", "remove"):
                    del entries[arg]
                    for w in q["swaps"].values():
                        if arg in (w["a"], w["b"]):
                            w["status"] = "cancelled"
                    self.after = back
            self.link("‹ Состав", "people." + scope)

    def completion(self, q, p, staff):
        e = q["entries"][p]
        if not e.get("done"):
            if self.do("✅ Отметить сдачу" if staff else "✅ Сдал", "done"):
                e["done"] = int(self.next_id())
                e["until"] = "" if staff else (self.now + timedelta(seconds=UNDO_SECONDS)).isoformat()
                for w in q["swaps"].values():
                    if p not in (w["a"], w["b"]):
                        continue
                    if w["status"] == "active":
                        w.update(status="used", ended=p, completion=e["done"])
                        self.notify(w["b"] if p == w["a"] else w["a"], f"🔁 {q['name']} · обмен завершён после сдачи.")
                    elif w["status"] == "pending":
                        w["status"] = "cancelled"
        elif staff or e["until"] >= self.now.isoformat():
            if self.do("↩️ Отменить сдачу", f"undo{e['done']}"):
                completion = e.pop("done")
                if e.get("place") and any(x != p and x in self.people and not other.get("done")
                                          and other.get("place") == e["place"] for x, other in q["entries"].items()):
                    e.update(place=0, pin=False)
                if not staff:
                    for w in q["swaps"].values():
                        if w["status"] == "used" and w.get("ended") == p and w.get("completion") == completion and all(
                            x in self.people and x in q["entries"] and not q["entries"][x].get("done") for x in (w["a"], w["b"])
                        ):
                            w["status"] = "active"

    def swap_notice(self, title, a, b, forced, before, after):
        for p, other in ((a, b), (b, a)):
            actor = f"Вас поменял(а) {self.name}" if forced else "Обмен принят"
            change = (f"{before.index(p)+1} → {after.index(p)+1}" if before != after
                      else "обмен начнёт действовать в одном блоке")
            self.notify(p, f"🔁 {actor}\n{title}\nС кем: {self.people[other].name}\nМесто: {change}")

    async def subject_swaps(self, scope, a, b):
        sid = int(scope[1:])
        rows = await self.db.queue(sid)
        order = [str(r.student_id) for r in rows]
        if a:
            check(a in order and a in self.people)
            self.lines.append("Первый участник · " + self.people[a].name)
        if b:
            check(b in order and b != a and b in self.people)
            self.lines.append("Второй участник · " + self.people[b].name)
            if self.do("🔁 Подтвердить обмен без согласия", "force"):
                result = await self.db.force_swap(int(a), int(b), sid)
                check(not isinstance(result, str), str(result))
                new = [str(r.student_id) for r in await self.db.queue(sid)]
                self.swap_notice(self.title, a, b, True, order, new)
                self.detail = " ↔ ".join(self.people[x].name for x in (a, b))
                self.after = "subject." + scope
        else:
            for w in await self.db.active_swaps(sid):
                pair = [str(w.from_id), str(w.to_id)]
                names = " ↔ ".join(self.people[x].name for x in pair if x in self.people)
                if self.do("Отменить обмен " + names, f"cancel{w.id}"):
                    check(await self.db.end_swap(w.id, "cancelled"))
                    for p in pair:
                        self.notify(p, f"Обмен по {self.title} отменил(а) {self.name}")
            self.lines.append("🔁 Обмен без согласия · выберите участника")
            for i, p in enumerate(order, 1):
                if p != a and p in self.people and self.people[p].linked:
                    self.link(f"{i}. {self.people[p].name}", f"exchange.{scope}." + (a+"." if a else "") + p)
        if a:
            self.link("‹ Назад к предмету", "subject." + scope)

    def exchanges(self, q, scope, active, a="", b=""):
        swaps = q["swaps"]
        busy = set()
        for key, w in swaps.items():
            x, y = w["a"], w["b"]
            if x not in self.people or y not in self.people:
                continue
            if w["status"] == "pending" and w["expires"] <= self.now.isoformat():
                continue
            if w["status"] in ("active", "used"):
                busy.update((x, y))
            if a or w["status"] not in ("active", "pending"):
                continue
            if self.force or self.me in (x, y):
                names = self.people[x].name + " ↔ " + self.people[y].name
                if self.do(("Отклонить " if w["status"] == "pending" else "Отменить обмен ") + names, "end" + key):
                    w["status"] = "cancelled"
                    for p in (x, y):
                        self.notify(p, f"{self.title} · обмен отменил(а) {self.name}")
                if w["status"] == "pending" and self.me == y and self.swap and self.do("Принять " + names, "yes"+key):
                    check(x in active and y in active)
                    self.activate(q, x, y, active, False)
                    return
        free = [p for p in active if p not in busy]
        available = [p for p in free if self.people[p].linked]
        if not a:
            if self.swap and self.me in available and len(available) > 1:
                self.link("🔁 Предложить обмен", f"pair.{scope}.me")
            if self.force and len(free) > 1:
                self.link("🔁 Обмен без согласия", f"pair.{scope}.admin")
            return
        if a == "admin":
            check(self.force)
            for p in free:
                self.link(self.people[p].name + ("" if self.people[p].linked else " · нет в боте"), f"pair.{scope}.{p}")
            return
        forced = a != "me"
        if forced:
            available = free
        else:
            a = self.me
        check(a in available and (self.force if forced else self.swap))
        self.lines.append("Первый участник · " + self.people[a].name)
        if not b:
            for p in available:
                if p != a:
                    self.link(self.people[p].name, self.route + "." + p)
            return
        check(b in available and a != b)
        if forced and not all(self.people[x].linked for x in (a, b)):
            self.lines.append("⚠️ Участник без Telegram не получит уведомление.")
        names = self.people[a].name + " ↔ " + self.people[b].name
        if self.do(("Поменять " if forced else "Предложить ") + names, "go"):
            if forced:
                self.activate(q, a, b, active, True)
            else:
                for w in swaps.values():
                    if w["status"] == "pending" and w["a"] == a:
                        w["status"] = "cancelled"
                swaps[self.next_id()] = dict(a=a, b=b, status="pending",
                                              expires=(self.now+timedelta(days=1)).isoformat())
                self.notify(b, f"🔁 {self.name} предлагает обмен. Откройте «Особые очереди» → {q['name']}.")
            self.after = "q." + scope

    def activate(self, q, a, b, active, forced):
        for w in q["swaps"].values():
            if {a, b}.intersection((w["a"], w["b"])):
                check(w["status"] not in ("active", "used"))
                w["status"] = "cancelled"
        q["swaps"][self.next_id()] = dict(a=a, b=b, status="active")
        new = [b if p == a else a if p == b else p for p in active]
        self.swap_notice(q["name"], a, b, forced, active, new)

    def settings(self, kind, key):
        self.title = "🏷 Параметры очередей"
        if kind == "tags":
            for k, t in self.tags.items():
                self.link(t["icon"] + " " + t["name"], "tag." + k)
            if self.do("＋ Новый параметр", "new", "Значок и название через пробел, например 🏠 Уезжаю домой"):
                icon, _, name = self.value.partition(" ")
                check(name and len(icon) <= 8, "Введите значок и название через пробел")
                k = self.next_id()
                self.tags[k] = dict(icon=icon, name=name, scopes=[], points=0, public=True,
                                    until="", mode="admin", assigned={}, votes={})
                self.after = "tag." + k
            return
        check(key in self.tags)
        t = self.tags[key]
        self.title = t["icon"] + " " + t["name"]
        if kind == "attach":
            self.lines.append("Выберите очереди. Повторное нажатие отключает параметр.")
            for k, title in {**self.subjects, **{i: q["name"] for i, q in self.queues.items()}}.items():
                on = k in t["scopes"]
                if self.do(("✓ " if on else "○ ") + title, ("off" if on else "on") + k):
                    if on:
                        t["scopes"].remove(k)
                    else:
                        t["scopes"].append(k)
            self.link("‹ К параметру", "tag." + key)
            return
        self.link(f"Очереди · {len(t['scopes'])}", "attach." + key)
        if self.do(f"Баллы · {t['points']:+d}", "points", "Приоритет от −999 до 999. Ноль — только значок"):
            t["points"] = number(self.value, -999, 999)
        if self.do("Скрыть значок" if t["public"] else "Показывать значок", "visibility"):
            t["public"] = not t["public"]
        if self.do("До " + (t["until"] or "отмены"), "until", "Последний день ГГГГ-ММ-ДД или 0 для бессрочного"):
            try:
                t["until"] = "" if self.value == "0" else date.fromisoformat(self.value).isoformat()
            except ValueError:
                raise Invalid("Некорректная дата")
        self.lines.append("Кто назначает · скрытые параметры доступны только управляющим.")
        for mode, label in (("admin", "Администрация"), ("self", "Сам участник"),
                            ("approve", "По заявке"), ("vote", "Голосование · большинство группы")):
            if self.do(("✓ " if mode == t["mode"] else "") + label, mode) and mode != t["mode"]:
                t.update(mode=mode, votes={})
        self.link("‹ Параметры", "tags")

    def tag_links(self, scope):
        for k, t in self.tags.items():
            if scope not in t["scopes"] or (t["until"] and t["until"] < self.today):
                continue
            if self.manage or t["public"] and self.me and t["mode"] != "admin":
                self.link(t["icon"] + " " + t["name"], f"assign.{scope}.{k}")

    def assign(self, scope, key, extra):
        check(key in self.tags)
        t = self.tags[key]
        check(extra in ("", "all"))
        check(scope in t["scopes"] and (not t["until"] or t["until"] >= self.today))
        check(self.manage or t["public"] and self.me and t["mode"] != "admin")
        self.title = t["icon"] + " " + t["name"]
        origin = self.subjects[scope] if scope in self.subjects else self.queues[scope]["name"]
        self.title += " · " + origin + (" · глобально" if extra else "")
        members = self.queues[scope]["entries"] if scope in self.queues else self.people
        target = "*" if extra == "all" else scope
        route = f"assign.{scope}.{key}"
        self.lines.append("Во всех подключённых очередях" if extra else "Только в этой очереди")
        self.link("Только здесь" if extra else "Во всех подключённых", route if extra else route + ".all")
        assigned = t["assigned"].setdefault(target, [])
        votes = t["votes"].setdefault(target, {})
        electorate = {p for p, s in self.people.items() if s.linked}
        threshold = len(electorate) // 2 + 1
        for p, person in self.people.items():
            if p not in members:
                continue
            on = p in assigned
            ballot = [v for v in votes.get(p, []) if v in electorate]
            if self.manage or (self.me == p and t["mode"] == "self"):
                label = "Снять" if on else "Назначить"
                if t["mode"] == "approve" and ballot:
                    label = "Одобрить заявку"
                    if self.do("Отклонить · " + person.name, "reject"+p):
                        votes.pop(p, None)
                if self.do(f"{label} · {person.name}", ("del" if on else "set")+p):
                    if on:
                        assigned.remove(p)
                    else:
                        assigned.append(p)
                    votes.pop(p, None)
            if not on and self.me in electorate and self.me in members and (t["mode"] == "vote" or t["mode"] == "approve" and p == self.me):
                label = f"За {person.name} · {len(ballot)}/{threshold}" if t["mode"] == "vote" else "Подать заявку"
                voted = self.me in ballot
                if self.do(("Отозвать · " if voted else "") + label, ("unvote" if voted else "vote")+p):
                    if voted:
                        ballot.remove(self.me)
                    else:
                        ballot.append(self.me)
                    votes[p] = ballot
                    if t["mode"] == "vote" and len(set(ballot) & self.people.keys()) >= threshold:
                        assigned.append(p)
                        votes.pop(p)
        self.link("‹ К очереди", ("q." if scope in self.queues else "subject.") + scope)
