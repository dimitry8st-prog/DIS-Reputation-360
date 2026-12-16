# ДИС Репутация 360

Учебный демонстрационный сервис поддержки: сайт принимает отзыв, worker определяет тональность и готовит ответ, а оператор публикует его с панели или из Telegram.

## Что уже работает

- приём отзывов через форму и `POST /api/reviews`;
- анализ тональности и черновик ответа через OpenAI, запасной ответ без ключа;
- все черновики направляются оператору, включая ответы на положительные отзывы. До включения внешних каналов требуется проверка прав оператора.
- панель `/operator` и кнопки Telegram: опубликовать, изменить, взять себе;
- состояние обработки и журнал действий в PostgreSQL;
- защита формы: лимит частоты, очистка текста, запрет имени `ДИС AI`;
- `/health` у сайта и worker, в Docker Compose сервисы переходят в `healthy`;
- промо-ролик на главной (`/static/dis-reputatsiya-360.mp4`).

## Что это не закрывает

Это не production. Нет HTTPS, полноценной авторизации пользователей, бэкапов, пагинации ленты и отдельного мониторинга. `state.json` остался только для Telegram offset. Перед боем нужны ограничение доступа, резервное копирование и нормальный секрет-менеджмент.

## Быстрый запуск через Docker

```bash
cp .env.example .env
```

Заполните `OPENAI_API_KEY`. Для уведомлений добавьте `TELEGRAM_BOT_TOKEN` и `TELEGRAM_USER_CHAT_ID`. Замените демонстрационные `POSTGRES_PASSWORD` и `WORKER_API_TOKEN`.

```bash
docker compose up --build -d
docker compose ps
```

Все три сервиса должны быть `healthy`. Сайт: [http://localhost:8000](http://localhost:8000). Панель: [http://localhost:8000/operator](http://localhost:8000/operator), вход по `WORKER_API_TOKEN` или `OPERATOR_TOKEN`.

Остановка:

```bash
docker compose stop
```

## Запуск без Docker

Нужен Python 3.12 и PostgreSQL 16.

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

В `.env` укажите `POSTGRES_HOST=127.0.0.1` и рабочие параметры базы.

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Во втором терминале:

```bash
cd worker
python worker.py
```

## Переменные окружения

| Переменная | Назначение |
|---|---|
| `POSTGRES_*` | Подключение к базе |
| `APP_PORT` | Порт сайта, по умолчанию `8000` |
| `WORKER_API_TOKEN` | Токен worker и вход в панель |
| `OPERATOR_TOKEN` | Отдельный токен панели, иначе используется worker |
| `OPENAI_API_KEY` | Генерация тона и ответа; без ключа работает fallback |
| `OPENAI_MODEL` | Модель OpenAI |
| `AI_AUTHOR_NAME` | Служебное имя ассистента, его нельзя указать в форме |
| `TELEGRAM_BOT_TOKEN` | Бот для уведомлений и кнопок |
| `TELEGRAM_USER_CHAT_ID` | Личный чат оператора |
| `REVIEW_RATE_LIMIT` | Сколько отзывов с одного IP за окно |
| `REVIEW_RATE_WINDOW_SECONDS` | Длина окна лимита |
| `WORKER_POLL_INTERVAL` | Пауза опроса сайта |

## Как проверить

1. `docker compose ps` — `db`, `web` и `worker` в статусе `healthy`.
2. Откройте главную страницу: форма, лента и маскот на месте.
3. `GET /health` возвращает `{"status":"ok","api":"ok","database":"ok"}`.
4. Оставьте положительный отзыв — через несколько секунд появится ответ системы.
5. Оставьте отрицательный отзыв — на сайте будет «на модерации», в панели и Telegram придёт черновик.
6. Опубликуйте черновик из панели или кнопкой в Telegram — ответ появится в ленте.
7. Попытка отправить отзыв от имени `ДИС AI` должна быть отклонена.

```bash
pip install -r requirements.txt
pytest
```

## Структура

- `app/` — FastAPI, шаблоны, PostgreSQL, панель оператора;
- `worker/` — опрос сайта, OpenAI, Telegram, health-сервер;
- `tests/` — тональность, fallback, защита формы, кнопки Telegram;
- `docker-compose.yml` — сайт, база и worker.

Автор: Степанов Д.А.
