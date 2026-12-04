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
