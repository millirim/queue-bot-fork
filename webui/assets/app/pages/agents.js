// Доступ к MCP выдаёт только создатель из собственной сессии панели.
import { h, fill, state, api } from "../core.js";
import { button, confirm, field, pageHead, row, sheet, toast, toggle } from "../ui.js";

const endpoint = "/api/agents";
const post = (body) => api(endpoint, { method: "POST", body });
const stamp = (n) => n ? new Date(n * 1000).toLocaleString("ru-RU") : "ещё не обращался";

export async function page(el, params, token) {
  let auth;
  if (params[0]) {
    const encoded = params[0].replace(/-/g, "+").replace(/_/g, "/");
    auth = Object.fromEntries(new URLSearchParams(atob(encoded)));
  }

  async function draw() {
    const data = await api(endpoint);
    if (token !== state.route) return;
    const save = async (body) => { await post(body); await draw(); return true; };
    function edit(a) {
      const name = h("input", { class: "input", maxlength: 60, placeholder: "Dots", value: a?.name || "" });
      const signature = h("input", { class: "input", maxlength: 60, value: a?.signature || "" });
      const instructions = h("textarea", { class: "input", maxlength: 1500, rows: 4, value: a?.instructions || "" });
      const rights = new Set(a?.rights || []);
      const switches = Object.entries(data.rights).map(([key, title]) =>
        row({ title, end: toggle(rights.has(key), (on) => {
          if (on) rights.add(key); else rights.delete(key);
        }, title) }));
      return sheet({
        title: a ? "Настройки агента" : "Новый агент",
        body: h("div", { class: "stack" },
          field("Название", name), field("Подпись в уведомлениях", signature, "По умолчанию используется название."),
          field("Дополнительные инструкции", instructions, "Без паролей и токенов. Передаются агенту при подключении."),
          h("p", { class: "muted", text: "Без прав доступны ваши места и список очередей. Для управления участниками нужен основной список." }),
          h("div", { class: "list card" }, switches)),
        actions: [{ label: "Отмена", value: false }, { label: "Сохранить", kind: "primary",
          onClick: () => save({ op: a ? "edit" : "create", id: a?.id, name: name.value,
            signature: signature.value, instructions: instructions.value, rights: Array.from(rights) }) }],
      });
    }
    const card = (a) => {
      const status = a.revoked ? "Доступ отозван" : a.paused ? "На паузе" : !a.connected ? "Ждёт подключения" :
        data.enabled ? "Подключён" : "MCP выключен";
      const permissions = a.rights.map((key) => data.rights[key]).join(" · ") || "Свои места и список очередей";
      const history = () => {
        let dismiss;
        return sheet({ title: "Журнал · " + a.name, bind: (close) => { dismiss = close; },
          body: a.history.length ? h("div", { class: "list card" }, a.history.map((x) => row({
            title: "#" + x.id + " · " + x.operation, sub: x.at.replace("T", " "),
            end: x.reversible && !a.revoked ? button("Откатить", { kind: "sm", onClick: async () => {
              if (!await confirm("Отменить действие №" + x.id + "?", "Вернётся состояние особых очередей до этой операции.", "Отменить операцию", true)) return;
              await save({ op: "undo", id: a.id, action_id: x.id });
              dismiss();
              toast("Изменения отменены");
            } }) : null,
          }))) : "Пока нет операций" });
      };
      const connect = async () => {
        if (!await confirm("Разрешить доступ ChatGPT?", permissions + ". Старое подключение этого профиля перестанет работать.", "Разрешить")) return;
        const { redirect } = await post({ op: "connect", id: a.id, auth });
        location.replace(redirect);
      };
      return h("section", { class: "card" },
        row({ title: a.name, sub: status + " · Запросов: " + a.calls }),
        h("div", { class: "card-body stack-sm" }, h("span", { text: permissions }),
          h("small", { class: "muted", text: "Последний запрос · " + stamp(a.last) }),
          auth && data.enabled && !a.paused && !a.revoked ? button("Подключить к ChatGPT", { kind: "primary", onClick: connect }) : null),
        h("div", { class: "card-foot" },
          button("Журнал", { kind: "sm", onClick: history }),
          a.revoked ? null : [
            button("Настроить", { kind: "sm", onClick: () => edit(a) }),
            button(a.paused ? "Возобновить" : "Пауза", { kind: "sm", onClick: () => save({ op: "pause", id: a.id, paused: !a.paused }) }),
            button("Отозвать", { kind: "sm danger", onClick: async () => {
              if (await confirm("Отозвать доступ?", "Токены будут аннулированы. Для повторного входа создайте новый профиль.", "Отозвать", true))
                await save({ op: "revoke", id: a.id });
            } }),
          ]));
    };
    fill(el, pageHead("Agents", { actions: [button("Добавить", { kind: "primary", onClick: () => edit() })] }),
      auth ? h("div", { class: "notice brand" }, h("div", { class: "grow", text:
        "Запрос ChatGPT. Выберите профиль ниже, только если сами начали подключение. Проверьте его права." }),
        button("Отмена", { href: "#/agents" })) : null,
      h("div", { class: "card list" }, row({ title: "Доступ всех агентов",
        sub: data.enabled ? "Новые запросы разрешены" : "MCP выключен для всех",
        end: toggle(data.enabled, (enabled) => save({ op: "master", enabled }), "Доступ всех агентов") })),
      h("div", { class: "card pad stack-sm" },
        h("b", { text: "Адрес MCP для ChatGPT" }),
        h("input", { readonly: true, class: "input", value: data.url, "aria-label": "Адрес MCP", onclick: e => e.target.select() }),
        h("span", { class: "muted", text: "Создайте профиль, включите доступ и добавьте этот адрес в ChatGPT с OAuth. Подтвердите подключение в браузере, где открыт /web." })),
      data.agents.map(card));
  }
  await draw();
}
