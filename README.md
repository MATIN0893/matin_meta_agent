# MATIN META — Autonomous Engineering OS 2.0

Telegram-бот, который работает как автономная инженерная платформа: понимает задачу на естественном языке, планирует её, правит код в GitHub-репозитории, деплоит на Render и сам себя лечит по логам.

## Что умеет

- **Agent Factory** — генерирует нового AI-агента по текстовому описанию (`engine/agent_factory.py`), складывает его в `agents/<id>/` и регистрирует в `agents/registry.json`.
- **GitHub Engine** — список репозиториев, метаданные, дерево файлов, чтение файлов, нечёткий поиск репозитория, коммит и пуш изменений (`services/github_service.py`).
- **Оркестратор задач** — конвейер `planner → modifier → engineer → reviewer → fixer` с восстановлением после прерывания (`core/orchestrator.py`, `core/task_engine.py`).
- **LLM Router** — Groq (основной) с fallback на OpenRouter, парсинг «грязного» JSON через `json-repair` (`core/llm_client.py`, `core/model_router.py`).
- **Render Engine** — список сервисов, логи, рестарт, деплой (`services/render_service.py`).
- **SRE Patrol 2.0** — фоновый цикл каждые 15 минут: читает логи сервисов, классифицирует сбой (TOKEN / CODE_CRASH / NETWORK), запускает Self-Heal, при неудаче перезапускает сервис (`services/patrol_service.py`, `services/patrol_supervisor.py`, `engine/self_heal.py`).
- **Security Guard** — подтверждение деструктивных действий и маскировка секретов (`core/security.py`).
- **Engineering Memory** — задачи, проекты и баги в `data/*.json` (`core/memory.py`).
- **Continuous Learning** — ежедневный цикл изучения источников, постоянная база знаний, практики, weekly-отчёт в воскресенье (`core/knowledge.py`, `core/learning.py`, `core/scheduler.py`, `core/kb_sync.py`).
- **Health-сервер** — HTTP-эндпоинты `/ping`, `/health`, `/status`, `/json` для Render health check (`services/health_service.py`).

## Команды бота

| Команда | Назначение |
|---|---|
| `/start` | Приветствие и список возможностей |
| `/status` | Отчёт о здоровье системы, активной задаче и сервисах Render |
| `/repos` | Список репозиториев GitHub |
| `/agents` | Реестр созданных агентов |
| `/stop` | Остановить текущую задачу |
| `/cancel` | Отменить задачу (алиас остановки) |
| `/help` | Подсказка по работе на естественном языке |
| `/learn` | Владелец: запустить цикл обучения сейчас |
| `/knowledge [запрос]` | Владелец: поиск по базе знаний |
| `/report` | Владелец: отправить еженедневный отчёт |

Любое текстовое сообщение — задача: «проверь репозиторий X», «исправь ошибку 429 в Y», «создай агента для мониторинга», «задеплой Z».

## Структура

```
main.py                     точка входа: health-сервер, восстановление задач, Telegram polling, патруль
config/settings.py          конфигурация из .env
bot/handlers/               команды и обработка текстовых задач
core/                       оркестратор, планировщик, LLM-клиент, роутер моделей, безопасность, память
services/                   GitHub, Render, health-сервер, SRE-патруль
engine/                     Agent Factory, реестр агентов, Self-Heal
agents/                     сгенерированные агенты + registry.json
tests/                      регрессионные тесты (unittest/pytest)
render.yaml                 манифест деплоя на Render
```

## Запуск локально

Требуется Python 3.11+ (проверено на 3.13).

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
# заполнить .env
python main.py
```

На Windows можно запустить `СТАРТ_БОТА.bat` — он сам подхватит `.venv`, если он есть.

## Переменные окружения

Минимум для старта: `TELEGRAM_BOT_TOKEN` и один LLM-ключ (`GROQ_API_KEY` или `OPENROUTER_API_KEY`). Полный список — в `.env.example`.

| Переменная | Назначение |
|---|---|
| `TELEGRAM_BOT_TOKEN` | токен бота от @BotFather (алиас `TG_BOT_TOKEN`) |
| `ALLOWED_USERS` | ID пользователей через запятую; пусто = доступ всем |
| `TELEGRAM_ADMIN_ID` | ID админа для алертов патруля (алиас `ADMIN_ID`) |
| `GROQ_API_KEY` / `GROQ_MODEL` | основной LLM |
| `OPENROUTER_API_KEY` / `OPENROUTER_MODEL` | резервный LLM |
| `GITHUB_TOKEN` | PAT с правами `repo` |
| `GITHUB_USERNAME` | владелец репозиториев (по умолчанию `MATIN0893`) |
| `RENDER_API_KEY` | API Render для сервисов и логов |
| `RENDER_DEPLOY_HOOK` | deploy hook Render |
| `PORT` | порт health-сервера (Render задаёт сам) |

## Тесты

```powershell
pip install -r requirements-dev.txt
pytest
```

Тесты изолированы в `tests/` (см. `pytest.ini`): каталог `agents/` содержит шаблон сгенерированного агента со своими тестами и не должен собираться из корня.

## Деплой на Render

`render.yaml` описывает web-сервис `matin-meta-agent`:

- build: `pip install -r requirements.txt`
- start: `python main.py`
- health check: `/health`
- секреты (`TELEGRAM_BOT_TOKEN`, ключи LLM, `GITHUB_TOKEN`, `RENDER_API_KEY`) задаются в Environment на Render, в репозиторий не попадают.

## Замечания

- `data/` — локальное состояние (задачи, память), в git не хранится.
- Логи патруля и действия задач пишутся в консоль и в `data/`.
- Если консоль Windows показывает «кракозябры», это кодировка терминала, а не файлов: исходники в UTF-8, `.bat` переключает кодовую страницу на 65001.
