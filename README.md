# ml-lab — учебный стенд ML-инженера

Рабочее место ML-инженера у вас на компьютере: данные в PostgreSQL, Jupyter для обучения, MLflow для экспериментов и реестра моделей, MinIO как S3 для артефактов и датасетов и сервис модели на FastAPI. Всё как на работе, только локально: модель проходит весь путь от SQL-витрины признаков до ответа сервиса. Первое задание — [`tasks/ML-021-churn.md`](tasks/ML-021-churn.md).

| Сервис | Адрес | Вход |
|---|---|---|
| PostgreSQL (для DBeaver) | `127.0.0.1:5432`, база `ml` | `student` / `STUDENT_PASSWORD` из `.env` |
| Jupyter | http://127.0.0.1:8888/lab?token=mllab | токен — `JUPYTER_TOKEN` из `.env` |
| MLflow | http://127.0.0.1:5050 | без пароля |
| MinIO (консоль S3) | http://127.0.0.1:9001 | `student` / `STUDENT_S3_PASSWORD` из `.env` |
| model-api | http://127.0.0.1:8000/docs | без пароля |

```
             DBeaver ──► PostgreSQL ◄── model-api ◄── POST /predict
                         база ml        (признаки)        │
                         │  ▲                             │ модель по алиасу
                         ▼  │                             ▼ models:/churn@champion
   Jupyter ──────────────┘  └── база mlflow ◄──────── MLflow ──► MinIO (S3)
      │  обучение, run'ы, реестр ──────────────────────►  │       бакет mlflow
      └── обучающая выборка (parquet) ──────────────────────────► бакет datasets
```

## Требования

- **Docker Desktop** (macOS, Windows) или Docker Engine с плагином Compose (Linux). На Windows Docker Desktop работает через **WSL 2** — включите его при установке.
- Память для Docker — **4 ГБ** (Settings → Resources → Memory). Стенд в покое занимает ~1,3 ГБ, во время обучения Jupyter добирает ещё 0,5–1 ГБ. Ноутбука с 8 ГБ хватает, если не держать открытыми десятки вкладок браузера. GPU не нужен.
- ~9 ГБ на диске под образы (больше всего весит Jupyter).
- **DBeaver Community** — клиент SQL на компьютере.
- Git — чтобы скачать репозиторий и сохранять свою работу.

## Первый запуск

Команды выполняются из папки репозитория. Первый запуск скачивает и собирает образы (5–15 минут), следующие — секунды.

**macOS / Linux (bash, zsh):**

```bash
git clone <адрес репозитория> ml-lab
cd ml-lab
cp .env.example .env
docker compose up -d --build
docker compose ps -a
```

**Windows (PowerShell):**

```powershell
git clone <адрес репозитория> ml-lab
cd ml-lab
Copy-Item .env.example .env
docker compose up -d --build
docker compose ps -a
```

Готово, когда `postgres`, `minio`, `mlflow`, `jupyter` и `model-api` в статусе `healthy`, а `db-init` и `minio-init` — `Exited (0)`. Лог инициализации данных: `docker compose logs db-init` — в конце должно быть «Проверки пройдены: стенд готов».

До первой зарегистрированной модели `model-api` работает, но на `/predict` отвечает `503`: модели `churn@champion` в реестре ещё нет. Это нормально — её вы и сделаете в задании.

Пароли в `.env` можно оставить как есть: стенд слушает только `127.0.0.1` и снаружи недоступен. Если меняете — только латинские буквы и цифры, пароли MinIO — не короче 8 символов.

Остановить стенд: `docker compose stop`. Запустить снова: `docker compose up -d`. Данные базы, эксперименты, модели в реестре и файлы в MinIO сохраняются между перезапусками.

## Что внутри

```
compose.yaml              сервисы: postgres, db-init, minio, minio-init, mlflow, jupyter, model-api
.env.example              шаблон паролей и портов
images/                   Dockerfile Jupyter (+ mlflow, boto3, psycopg) и MLflow (+ драйверы PostgreSQL и S3)
bootstrap/                db-init: роли, базы, схемы, загрузка данных, проверки; minio-init: бакеты и права
services/model-api/       сервис модели на FastAPI
data/generate.py          генератор учебных данных (seed 2026)
data/v1/                  CSV версии v1 + SHA256SUMS
data/manifest.json        версия, seed, число строк, контрольные суммы, срезы, порог качества, контрольные пользователи
notebooks/                ваши notebooks (стартовый — churn_model.ipynb)
tasks/                    карточки заданий
scripts/check.py          проверка задания
```

**Почему сервисов именно столько.** Это то, с чем ML-инженер работает каждый день: SQL-источник данных, трекинг экспериментов и реестр моделей, объектное хранилище для файлов и сервис, в котором модель отвечает на запросы. Мониторинг (Prometheus и Grafana) — следующий шаг стенда.

**Один PostgreSQL на двоих.** Учебные данные лежат в базе `ml`, метаданные MLflow (эксперименты, run'ы, реестр) — в отдельной базе `mlflow` того же сервера со своим владельцем. Так легче, чем второй контейнер. Ученик к базе `mlflow` подключиться не может: с MLflow работают через его API.

**Файлы MLflow — в MinIO.** Модели и другие артефакты MLflow складывает в бакет `mlflow`. Клиенты (Jupyter, model-api) ключей от S3 не знают: файлы идут через сервер MLflow (режим `--serve-artifacts`). Ваш пользователь MinIO `student` может писать в бакет `datasets` и только читать `mlflow`.

**Образ MinIO.** С осени 2025 года MinIO не публикует готовые образы бесплатной версии, поэтому стенд использует community-сборку того же кода `pgsty/minio` с зафиксированной версией. Для учёбы разницы нет: тот же S3 API и та же консоль.

## Данные

Онлайн-кинотеатр с месячной подпиской: 3 906 пользователей, 126 916 событий, 16 576 попыток оплаты. Валюта RUB, всё время — в **UTC**. Период — 2026-06-01 … 2026-11-30.

| Таблица | Одна строка | Ключ | Колонки |
|---|---|---|---|
| `source_v1.users` | пользователь | `user_id` | `signup_at`, `city`, `age` (бывает пустым), `channel`, `payment_method` |
| `source_v1.events` | событие | `event_id` | `user_id`, `event_time`, `event_name` (`watch` / `support_ticket`), `watch_minutes` (только у `watch`) |
| `source_v1.payments` | попытка списания | `payment_id` | `user_id`, `paid_at`, `plan`, `amount`, `status` (`success` / `failed`) |

Списание — раз в месяц, неудачное повторяется на следующий день. Ушедший подписчик просто перестаёт платить. Шесть пользователей с `user_id` 900001–900006 — контрольные: их ответ известен заранее (см. задание). Описания колонок видны в DBeaver на вкладке «Свойства» таблицы.

## Роли и права

| Роль | Что может | Кто ей пользуется |
|---|---|---|
| `student` | читать `source_v1`, создавать что угодно в своей схеме `student` | вы: DBeaver и Jupyter |
| `model_api` | только читать таблицы схемы `student` | сервис модели (витрина признаков) |
| `mlflow` | владелец служебной базы `mlflow` | сам MLflow |
| `postgres` | всё | init и сброс практики; для заданий не нужен |

В MinIO: `student` — запись в `datasets`, чтение `mlflow`; `mlflow` — только бакет `mlflow`; `minioadmin` — администратор, для заданий не нужен.

Исходные данные изменить нельзя: ошибка в запросе не испортит источник. Новые таблицы без схемы создаются в `student` (так настроен `search_path`).

## DBeaver

Новое подключение → PostgreSQL:

- Host: `127.0.0.1`, Port: `5432` (или ваш `POSTGRES_PORT`)
- Database: `ml`
- Username: `student`, Password: `student` (значение `STUDENT_PASSWORD`)

**Часовой пояс.** DBeaver показывает время в поясе вашего компьютера. В данных и в задании — UTC: границы срезов и окон считайте в UTC, иначе ночные события попадут не в тот день.

## Jupyter

Откройте http://127.0.0.1:8888/lab?token=mllab. Папка репозитория видна в Jupyter как `work/`: notebooks лежат в `work/notebooks/` и сохраняются прямо в репозиторий на компьютере. Все подключения уже настроены через переменные окружения — пароли в notebook писать не нужно:

```python
import os
import boto3
import mlflow
import pandas as pd
from sqlalchemy import create_engine

engine = create_engine(os.environ["DATABASE_URL"])  # PostgreSQL под student
pd.read_sql("SELECT * FROM source_v1.users LIMIT 5", engine)

mlflow.get_tracking_uri()  # http://mlflow:5000 — MLflow внутри стенда
boto3.client("s3").list_buckets()  # MinIO под student
```

В образе — pandas, scikit-learn, matplotlib, MLflow, boto3. PyTorch в стенд не входит: он весит гигабайты, а задание решается на scikit-learn.

## MLflow

http://127.0.0.1:5050 — эксперименты, run'ы, графики метрик, вкладка **Models** — реестр. Из Jupyter MLflow доступен как `http://mlflow:5000` (уже записан в `MLFLOW_TRACKING_URI`). Ссылки, которые MLflow печатает в notebook (`http://mlflow:5000/#/…`), открывайте, заменив начало на `http://127.0.0.1:5050`.

## MinIO

http://127.0.0.1:9001 — консоль, логин `student`. Здесь видно, что лежит в бакетах: `mlflow` (модели и артефакты run'ов) и `datasets` (ваши выборки). Из Python — `boto3.client("s3")`, адрес и ключи уже в переменных окружения.

## model-api

http://127.0.0.1:8000/docs — Swagger, можно вызывать методы прямо из браузера.

| Метод | Что делает |
|---|---|
| `GET /health` | какая версия модели загружена, какие признаки она ждёт, ошибка загрузки |
| `POST /predict` | `{"user_ids": [900001, 900004], "cutoff_date": "2026-11-01"}` → вероятность ухода; признаки берёт из `student.churn_features` |
| `POST /reload` | перечитать алиас `champion` в реестре и загрузить модель заново |

Сервис берёт модель по алиасу **один раз** — при старте или по `/reload`. Перевесили `champion` на другую версию — перезагрузите модель, иначе сервис продолжит отвечать старой. Код сервиса — `services/model-api/main.py`; он работает на том же образе, что и Jupyter, поэтому версии scikit-learn при обучении и в сервисе совпадают. После правки кода: `docker compose restart model-api`.

## Проверка задания

```bash
docker compose exec jupyter python work/scripts/check.py
```

Скрипт сверяет витрину с независимым расчётом и контрольными пользователями, находит в реестре `churn@champion`, сам пересчитывает ROC-AUC на отложенном срезе, проверяет список на обзвон и сравнивает ответ `model-api` с моделью в pandas.

## Сброс личной практики

Удаляет **всё** из вашей схемы `student` (витрины, таблицы), исходные данные не трогает. Сначала сохраните SQL в репозиторий.

```bash
docker compose exec postgres psql -U postgres -d ml -c "DROP SCHEMA student CASCADE"
docker compose run --rm db-init
```

Эксперименты MLflow удаляются в его интерфейсе (корзина — **Experiments → Delete**). Полное восстановление стенда (база, MLflow, MinIO — всё с нуля; notebooks и файлы репозитория не удаляются):

```bash
docker compose down -v
docker compose up -d
```

## Частые проблемы

**`port is already allocated` / `address already in use`.** Порт занят другой программой — чаще всего локальным PostgreSQL на 5432, другим Jupyter на 8888 или запущенным рядом стендом `analytics-lab`. Поменяйте порт в `.env` (например, `POSTGRES_PORT=5433`), выполните `docker compose up -d` и укажите новый порт в DBeaver. MLflow по умолчанию на 5050, а не 5000: на macOS порт 5000 занимает AirPlay Receiver.

**`required variable ... is missing a value: заполните .env по README`.** Нет файла `.env`: выполните `cp .env.example .env` (PowerShell: `Copy-Item .env.example .env`).

**`Cannot connect to the Docker daemon` / `error during connect`.** Не запущен Docker Desktop — откройте его и дождитесь статуса «Engine running».

**`db-init` завершился с ошибкой `sha256sum: WARNING ... FAILED`.** CSV изменились при скачивании — обычно Git на Windows заменил переводы строк. В репозитории это запрещено через `.gitattributes`; если скачивали архивом или с `core.autocrlf=true`, склонируйте заново: `git clone --config core.autocrlf=false <адрес>`.

**`password authentication failed for user "student"`.** Пароль в DBeaver не совпадает с `.env`. Если меняли пароли в `.env` после первого запуска, примените их: `docker compose up -d` (db-init и minio-init обновят пароли).

**`/predict` отвечает 503.** В реестре нет `churn@champion` или модель не загрузилась — причина в `GET /health`, поле `error`. Зарегистрировали модель — вызовите `POST /reload`.

**`UntrustedTypesFoundException` при `mlflow.sklearn.log_model`.** MLflow сохраняет модели через skops и просит явно разрешить незнакомые типы — см. подсказку в задании.

**`Invalid Host header` в браузере у MLflow.** Открывайте MLflow по `127.0.0.1` или `localhost`: сервер отвечает только на известные имена (защита от DNS rebinding).

**Windows: всё очень медленно.** Держите репозиторий внутри WSL (например, `\\wsl$\Ubuntu\home\<вы>\ml-lab`) и запускайте команды из терминала WSL — диск Windows через WSL работает заметно медленнее.

**Jupyter: `Permission denied` при сохранении notebook (Linux).** Контейнер пишет в папку репозитория от пользователя с UID 1000. Если ваш UID другой (`id -u`), выполните `sudo chown -R 1000 notebooks` или запускайте от пользователя с UID 1000.

## Для команды курса

- Пересобрать данные: `python data/generate.py` (Python 3.11+, только стандартная библиотека). При том же seed CSV и контрольные суммы совпадают побайтно. Новая версия данных — новая папка `data/v2` и схема `source_v2`, чтобы не ломать уже сданные работы.
- Версии зафиксированы: `postgres:17.12`, `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, `ghcr.io/mlflow/mlflow:v3.18.0` (+ `psycopg2-binary==2.9.13`, `boto3==1.44.19`), `quay.io/jupyter/scipy-notebook:2026-12-06` (+ `mlflow==3.18.0`, `boto3==1.44.19`, `psycopg[binary]==3.3.9`). Клиент и сервер MLflow — одной версии. Обновлять вместе и проверять на чистом запуске (`docker compose down -v && docker compose up -d --build`, затем эталон и `scripts/check.py`).
- Эталон (`churn_features.sql`, `churn_model.ipynb`) — в приватном репозитории `ml-lab-solutions`: сюда его не кладём, шаблон получает каждый ученик.
- Следующие шаги: мониторинг (Prometheus + Grafana, отдельный `compose.monitoring.yaml`: задержка сервиса и дрейф признаков), расширение `pgvector` в том же PostgreSQL для RAG, Airflow для переобучения по расписанию.
