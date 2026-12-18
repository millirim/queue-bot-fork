# Полигон очереди

На сервере с systemd запускай команды из SSH. Проверь `readlink -f /opt/queue-bot-lab/src` перед тестом — последний компонент пути должен совпадать с SHA тестируемого снимка. Обновление основного бота этот снимок не меняет.

```bash
sudo queue-lab status
sudo queue-lab test                          # весь pytest, отдельная временная служба
sudo queue-lab test tests/test_queue_priority.py
sudo queue-lab start
sudo queue-lab text 3 /start
sudo queue-lab press 3 s:1                   # открыть первый предмет
sudo queue-lab press 3 sw:1:1                # поднять руку
sudo queue-lab press 3 sd:1:1                # сдать работу
sudo queue-lab stop
sudo queue-lab status                        # inactive
```

В ответе JSON поле `messages` содержит адресатов, текст и пары «подпись, callback_data», а `alerts` — всплывающие ответы. Бери значения кнопок из актуального ответа. Профиль 1 — создатель, 2 — староста, 3 и 4 — студенты. Используй только вымышленные данные. Роутеры и SQLite настоящие, транспорт — `tests/harness.py`. Сеть Telegram, реальный polling и доставку этот тест не проверяет.

Сеанс общий. Если он уже идёт, выясни, чей он, прежде чем останавливать или менять снимок. Повторный start сохраняет состояние. В автоматизации после успешного запуска своего сеанса ставь `trap 'sudo queue-lab stop' EXIT`. Каждый корректный text или press запускает новый отсчёт 86 400 секунд. Status только показывает остаток. Test работает независимо, завершается сам, предел 15 минут.

Служба временная, без автозапуска. systemd выдаёт отдельного пользователя, изолирует сеть и домашние каталоги, скрывает код, настройки и БД основного бота. Команды идут через закрытый Unix-сокет. При остановке systemd удаляет каталог `/run/queue-lab` вместе с тестовой БД. В случае ошибок смотри `sudo journalctl -u queue-lab -n 30`.

## Установка и смена снимка

На сервере нужны systemd, Python 3.11+ с venv, git и curl. Из проверенного checkout без локальных правок выполни команды ниже. Используй отдельный checkout или передавай архив по SSH. В каталог работающего бота ничего писать не нужно. Перед сменой снимка заверши сеанс и дождись окончания тестов. Устанавливай только проверенный код и зависимости — управляющий скрипт запускается через sudo.

```bash
set -euo pipefail
base=/opt/queue-bot-lab
sha=$(git rev-parse HEAD)
if systemctl is-active --quiet queue-lab queue-lab-tests; then exit 1; fi
sudo install -d -m 755 "$base/$sha"
git archive "$sha" | sudo tar --no-same-owner -x -C "$base/$sha"
sudo python3 -m venv "$base/venv"
sudo "$base/venv/bin/python" -m pip install -r "$base/$sha/requirements.txt" pytest
sudo ln -sfn "$base/$sha" "$base/src"
sudo install -m 755 "$base/src/deploy/queue-lab" /usr/local/bin/queue-lab
sudo queue-lab test
```
