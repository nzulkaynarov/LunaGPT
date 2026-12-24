# Эксплуатация LunaGPT

## Резервные копии

Каждую ночь в 03:55 таймер `lunagpt-db-backup.timer` запускает `scripts/backup-postgres.sh`:

- выгружает четыре базы (`lunagpt`, `litellm`, `langfuse`, `openwebui`) в `/data/backups/lunagpt/<база>-<дата>.dump`;
- проверяет каждую выгрузку;
- восстанавливает семейную базу во временную и сверяет число людей;
- складывает папку проектов CAD (`/data/cad-projects`, без очереди задач) в `cad-projects-<дата>.tar.gz` и проверяет, что в архиве есть проекты;
- копирует свежий набор на Pi в `~/backups/lunagpt`.

На этом компьютере хранятся 14 копий, на Pi 7.

Установка на новом компьютере:

```bash
ln -sf ~/projects/LunaGPT/deploy/pc/lunagpt-db-backup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now lunagpt-db-backup.timer
```

Настройки (необязательно) задаются в `~/.config/lunagpt-backup.env`, переменные перечислены в начале скрипта.

Проверить последний запуск: `journalctl --user -u lunagpt-db-backup.service -n 20`.

## Здоровье ПК

`scripts/hw-monitor.py` (user-сервис `hw-monitor.service`, только стандартная библиотека Python):

- каждые 10 секунд пишет температуры, загрузку, память и самый тяжёлый процесс в
  `~/.local/share/hw-monitor/<дата>.csv` (14 дней, каждая строка сразу на диск — после внезапного
  выключения файл кончается последним замером);
- раз в минуту отправляет сводку в HomeSec на Pi (`POST /api/luna/v1/host`, токен `LUNA_PI_API_TOKEN`
  из `.env`, остальные ключи файла не читаются): пики за минуту, свободное место, остановленные сервисы,
  возраст последних резервных копий, аппаратные ошибки в журнале ядра, сколько дней осталось ключу
  Tailscale;
- при старте сообщает, как закончилась прошлая загрузка: остановка сервиса помечает файл состояния
  `~/.local/state/hw-monitor/state.json` чистым, пропадание питания оставляет его грязным.

Pi хранит сводки неделю, владельцу в боте HomeSec доступна кнопка «🖥 Сервер», а предупреждения
приходят сами: перегрев, мало места, память, остановленный сервис, старая копия, ключ Tailscale,
ошибки ядра, ПК молчит, ПК выключился не штатно. Пороги — в `backend/app/services/hosts.py` HomeSec.

Установка:

```bash
ln -sf ~/projects/LunaGPT/deploy/pc/hw-monitor.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now hw-monitor.service
loginctl enable-linger "$USER"   # работать без входа в систему
```

Что смотреть после внезапного выключения: `tail -30 ~/.local/share/hw-monitor/$(date +%F).csv`.

## Память ПК: кто ждёт и кто уступает

На ПК одновременно работают сессии Claude нескольких проектов, приёмочные стенды в Docker, виртуальная
машина Home Assistant и сама Luna. 22 декабря 2026 память кончилась шесть раз за час, и ядро убило
Claude одной из сессий. С тех пор порядок такой, три части:

- **Очередь тяжёлых запусков** — `heavy -- <команда>` (`scripts/heavy.py`, ссылка `~/.local/bin/heavy`).
  Полные наборы тестов, сборки, e2e, рендеры идут через неё: запуск ждёт, пока свободно памяти на него
  (по умолчанию 8 ГБ, `--mem 4` для лёгкого) плюс 2 ГБ запаса для дома и процессор не завален. За уже
  идущими запусками держится то, что они запросили и ещё не заняли: 24 декабря 2026 три запуска вошли при
  17 ГБ свободных, разрослись позже и исчерпали память. Контейнеры Docker в занятое запуском не
  засчитываются, поэтому такие запуски идут по одному. RailTech впереди остальных, дальше по времени
  прихода. Через 20 минут ожидания (`--wait`) запуск стартует в любом случае; за идущим запуском — через
  60. `heavy --status` — кто идёт и кто ждёт.
  `HEAVY_OFF=1` — мимо очереди. Очередь добровольная: сессия пользуется ею, только если это записано в
  её инструкциях.
- **Подвижный лимит сессий** — `scripts/dev-budget.py` (`dev-budget.service`). Сессии живут в `dev.slice`
  (`deploy/pc/dev*.slice`: RailTech до 21 ГБ, остальные вместе до 8 ГБ, эти лимиты нарочно
  перекрываются). Служба каждые 5 секунд ставит общий лимит `dev.slice` равным «занято сессиями + ещё
  свободно на машине − 2,5 ГБ запаса», не выше 26 ГБ. Когда остальная машина занимает память, сессии
  перестают расти первыми; запуск, которому не хватило, упирается в лимит, и ядро останавливает один
  процесс внутри `dev.slice`, а не по всей машине. Лимит никогда не ставится ниже уже занятого: иначе
  ядро убивает процессы подряд, не дожидаясь освобождения памяти (проверено в песочнице).
- **Кого ядро останавливает первым** — `scripts/oom-priority.py` (`oom-priority.service`): всё, что
  запустили сессии (тесты, браузеры), помечено как первое на остановку; сам Claude, его терминал и его
  MCP-серверы — нет, и унаследованную метку служба с них снимает.

Установка служб:

```bash
ln -sf ~/projects/LunaGPT/deploy/pc/{dev.slice,dev-rt.slice,dev-other.slice,dev-budget.service,oom-priority.service} ~/.config/systemd/user/
ln -sf ~/projects/LunaGPT/scripts/heavy.py ~/.local/bin/heavy
systemctl --user daemon-reload && systemctl --user enable --now dev-budget oom-priority
```

Посмотреть: `heavy --status`; текущий лимит —
`cat /sys/fs/cgroup/user.slice/user-$UID.slice/user@$UID.service/dev.slice/memory.max`;
остановки по памяти — `journalctl -k | grep "Killed process"`.

Чего это не покрывает: контейнеры Docker (стенды RailTech) и виртуальная машина HA живут вне `dev.slice`,
ограничить их без root нельзя — подвижный лимит только учитывает, сколько они заняли.

## Служба CAD

`luna-cad` строит модели мебели для раздела «Проекты»: FreeCAD считает геометрию и файлы для цеха, Blender рисует картинки и 3D-файлы. Контейнер работает без сети и пишет только в `/data/cad-projects`.

```bash
scripts/cad-runtime.sh                      # FreeCAD 26.3 и Blender 5.3.0 в /data/luna-cad/runtime, папка проектов
uv run python scripts/cad-logo.py           # картинка бота из Telegram как логотип печатных листов
docker compose --profile cad up -d luna-cad # запуск; scripts/deploy.sh делает это сам, если программы установлены
uv run pytest tests/test_cad_live.py        # проверка на настоящих FreeCAD и Blender
```

- Версии программ и их контрольные суммы записаны в `scripts/cad-runtime.sh`; обновление — правка там.
- Очередь задач лежит в `/data/cad-projects/.queue`. Кто идёт первым на загруженном ПК, владелец выбирает в боте HomeSec: «🖥 Сервер» → «⚡ Приоритет ПК». Luna получает выбор в ответе на свой сигнал жизни и за полминуты записывает его в файл `priority`: `cad` запускает задачу сразу, `others` ждёт, пока на сервере освободится 4 ГБ памяти и спадёт нагрузка, но не дольше 15 минут.
- Эскиз (PDF A4 с видами) строится секунды, альбом с реалистичными картинками — около трёх минут и до 2 ГБ памяти.
- Журнал: `docker logs luna-cad`.

## Восстановление

Пример для семейной базы; для остальных баз заменить имя базы и файла. Сначала остановить тех, кто пишет в базу:

```bash
docker compose stop luna-assistant core
dump=$(ls -1t /data/backups/lunagpt/lunagpt-*.dump | head -1)   # или файл с Pi: scp znz@192.168.88.2:backups/lunagpt/<файл> .
docker exec -i lunagpt-postgres sh -c 'dropdb -U "$POSTGRES_USER" lunagpt && createdb -U "$POSTGRES_USER" lunagpt'
docker exec -i lunagpt-postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d lunagpt --no-owner --exit-on-error' < "$dump"
docker compose start core luna-assistant
```

Проекты CAD восстанавливаются распаковкой архива; служба `luna-cad` на это время останавливается:

```bash
docker stop luna-cad
archive=$(ls -1t /data/backups/lunagpt/cad-projects-*.tar.gz | head -1)
tar -xzf "$archive" -C /data/cad-projects
docker start luna-cad
```

Если умер весь диск `/data`, сначала `scripts/cad-runtime.sh` (FreeCAD, Blender и пустая папка проектов), затем архив. Файлы берутся с Pi, а Postgres поднимается заново через `docker compose up -d postgres`.

## Удаление данных

`make clean` удаляет все тома, поэтому сначала показывает последнюю копию и ждёт, пока вы напишете `DELETE`.
