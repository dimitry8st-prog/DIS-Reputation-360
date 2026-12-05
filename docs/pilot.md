# Закрытый пилот DIS‑Reputation‑360

Один клиент, один оператор. Рабочий сервер клиента и слияние в `main` — отдельный этап.

## База и ветка

- Проверенная база: `a70e99642f3c101ba9ac276bbf2a8ace76cf18da`
- Рабочая ветка пилота: `pilot/closed-one-client`
- Режим стенда: `APP_ENV=production`
- Черновики готовятся локально (без OpenAI или с тестовым ключом), публикация только оператором

## Обязательные ворота production

1. `OPERATOR_TOKEN` задан и **отличается** от `WORKER_API_TOKEN`
2. Секреты БД и токены не равны демо-значениям
3. Любой тон → черновик в очереди. Ручное подтверждение обязательно в `production`
4. Публичная лента показывает только `processed`
5. Воркер получает задание и сохраняет черновик. Публикация и изменения опубликованных ответов требуют токена оператора
6. Два одновременных подтверждения → одна публикация и одно событие `published`
7. После рестарта `web`/`worker` очередь и журнал `review_events` сохраняются в PostgreSQL
8. Веб-сервис доступен прокси на `127.0.0.1:18000`. PostgreSQL работает во внутренней сети Compose

## Чеклист приёмки стенда

### A. Подъём

- [x] `cp .env.example .env` и заполнены разные `WORKER_API_TOKEN` / `OPERATOR_TOKEN`
- [x] `APP_ENV=production`, `OPENAI_API_KEY` пустой (локальные черновики)
- [x] `docker compose -p dis-rep-pilot up --build -d`
- [x] `db`, `web`, `worker` в статусе `healthy`
- [x] `GET /health` → `{"status":"ok","api":"ok","database":"ok"}`

### B. Полный путь

- [x] `POST /api/reviews` с тестовым негативным/нейтральным/положительным текстом
- [x] Через несколько секунд статус `pending`, черновик есть у воркера/оператора
- [x] Публичный `GET /api/reviews` **не** отдаёт черновик (`response` отсутствует, pending скрыт)
- [x] `PATCH /api/operator/reviews/{id}` с `OPERATOR_TOKEN` и `status=processed`
- [x] Отзыв появляется в публичной ленте с ответом

### C. Безопасность и гонки

- [x] `PATCH /api/reviews/{id}` с `WORKER_API_TOKEN` и `status=processed` → `403`
- [x] Воркер-токен не открывает `/api/operator/reviews`
- [x] Два параллельных `PATCH` publish → один `processed`, одно новое событие `published`
- [x] `docker compose -p dis-rep-pilot restart web worker` → очередь и журнал на месте

### D. Тесты и резерв

- [x] `pytest` полностью зелёный, включая PostgreSQL-сценарий
- [x] `scripts/backup_db.sh` / `scripts/backup_db.ps1` создаёт дамп
- [x] Восстановление в отдельную БД, сверка `reviews` и `review_events`
- [x] HTTPS-прокси из `deploy/nginx-pilot.conf` готов к стенду
- [x] Порядок отката из раздела ниже понятен оператору

### Зафиксированный прогон стенда на коммите `cd21c80`

- Каталог: `C:\Users\user\Desktop\DIS-Reputation-360`
- Compose project: `dis-rep-pilot`, порт сайта `18000`, Postgres `15432`
- `pytest`: 18 passed
- Backup/restore hashes совпали для `reviews` и `review_events`
- Для HTTP-проверок с кириллицей использовать UTF-8 клиент (`scripts/pilot_utf8_check.py`); PowerShell `ConvertTo-Json` может испортить текст

### Интеграционные тесты

Интеграционные тесты создают таблицы и записывают тестовые отзывы, поэтому задайте в `PILOT_DATABASE_URL` адрес отдельной PostgreSQL с драйвером `postgresql+asyncpg`. Запустите `pytest -q -rs` и убедитесь, что проверки `test_postgres_operator_only_publication` для всех трёх тональностей выполнены.

## Порядок отката

1. Остановить приём формы на прокси (`return 503` для `POST /api/reviews`) или `docker compose -p dis-rep-pilot stop web worker`
2. Снять свежий дамп: `scripts/backup_db.sh`
3. Вернуть предыдущий образ/коммит ветки пилота
4. При необходимости восстановить БД: `scripts/restore_db.sh <dump> <target_db>`
5. Поднять сервисы и проверить `/health` + один тестовый отзыв без публикации клиенту
6. Только после проверки снять блокировку формы

## Что не входит в этот этап

- Слияние в `main`
- Рабочий сервер клиента
- Реальные клиентские аккаунты и Telegram production-бот
- Следующие проекты очереди: KPI‑Pulse, затем AutoSfera AI
