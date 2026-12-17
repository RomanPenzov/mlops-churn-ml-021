"""Проверка ML-021: витрина признаков, модель в реестре, качество на отложенном срезе и model-api.

Запуск (из папки репозитория):
    docker compose exec jupyter python work/scripts/check.py
Код возврата 0 — всё сошлось, 1 — есть расхождения.
"""

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import boto3
import mlflow
import numpy as np
import pandas as pd
import requests
from mlflow import MlflowClient
from sklearn.metrics import roc_auc_score
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
manifest = json.loads((ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))
quality, control = manifest["quality"], manifest["control"]
TEST = quality["cutoff_date"]
CUTOFFS = [c["cutoff_date"] for c in manifest["cutoffs"]]
SCORING = next(c["cutoff_date"] for c in manifest["cutoffs"] if c["role"] == "scoring")
DATA_END = pd.Timestamp(manifest["period"]["end"]) + pd.Timedelta(days=1)
MODEL, ALIAS = "churn", "champion"
FEATURES = ["user_id", "cutoff_date", "churned", "tenure_days", "plan", "watch_sessions_30d", "watch_minutes_30d",
            "watch_minutes_prev_30d", "days_since_last_watch", "support_tickets_90d", "payment_failures_90d"]

engine = create_engine(os.environ["DATABASE_URL"])
failures = []


def check(name, ok, detail=""):
    print(f"[{'OK' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)
    return ok


def done():
    print("\nВсё сошлось." if not failures else f"\nРасхождений: {len(failures)}.")
    sys.exit(1 if failures else 0)


# --- 1. Витрина признаков ---
print("Витрина student.churn_features")
if pd.read_sql("SELECT to_regclass('student.churn_features') AS t", engine)["t"].isna().all():
    sys.exit("Нет витрины student.churn_features — соберите её по tasks/ML-021-churn.md")
mart = pd.read_sql("SELECT * FROM student.churn_features", engine)
mart["cutoff_date"] = mart["cutoff_date"].astype(str)
missing_cols = [c for c in FEATURES if c not in mart.columns]
if not check("обязательные колонки есть", not missing_cols, f"нет {missing_cols}"):
    done()
check("одна строка на пользователя × срез", not mart.duplicated(["user_id", "cutoff_date"]).any())

# Независимо: кто активен на срез и ушёл ли он (успешная оплата в месяц до / после среза)
expected = pd.read_sql(text("""
    WITH c AS (SELECT unnest(CAST(:cutoffs AS date[])) AS cutoff_date)
    SELECT c.cutoff_date::text AS cutoff_date, u.user_id,
           CASE WHEN c.cutoff_date + interval '1 month' > CAST(:data_end AS date) THEN NULL
                ELSE NOT EXISTS (SELECT 1 FROM source_v1.payments p
                                 WHERE p.user_id = u.user_id AND p.status = 'success'
                                   AND p.paid_at >= c.cutoff_date AND p.paid_at < c.cutoff_date + interval '1 month')
           END AS churned_expected
    FROM c CROSS JOIN source_v1.users u
    WHERE EXISTS (SELECT 1 FROM source_v1.payments p
                  WHERE p.user_id = u.user_id AND p.status = 'success'
                    AND p.paid_at >= c.cutoff_date - interval '1 month' AND p.paid_at < c.cutoff_date)
"""), engine, params={"cutoffs": CUTOFFS, "data_end": DATA_END.date()})

for cutoff in CUTOFFS:
    got = set(mart.loc[mart["cutoff_date"] == cutoff, "user_id"])
    exp = set(expected.loc[expected["cutoff_date"] == cutoff, "user_id"])
    check(f"срез {cutoff}: ровно активные подписчики ({len(exp)})", got == exp,
          f"в витрине {len(got)}, лишних {len(got - exp)}, не хватает {len(exp - got)}")

both = mart.merge(expected, on=["cutoff_date", "user_id"])
known = both[both["cutoff_date"] != SCORING]
bad = known[known["churned"].astype("boolean") != known["churned_expected"].astype("boolean")]
check("метка churned совпадает с оплатами в следующем месяце", bad.empty,
      f"расходится {len(bad)} строк, например user_id {bad['user_id'].head(5).tolist()}")
check(f"срез {SCORING}: метка пустая (исход ещё неизвестен)",
      both.loc[both["cutoff_date"] == SCORING, "churned"].isna().all())

# Контрольные пользователи: признаки на срез известны заранее
for c in control["users"]:
    row = mart[(mart["user_id"] == c["user_id"]) & (mart["cutoff_date"] == control["cutoff_date"])]
    if not c["active"]:
        check(f"контроль {c['user_id']}: не активен на {control['cutoff_date']} — строки нет", row.empty)
        continue
    if not check(f"контроль {c['user_id']}: строка на {control['cutoff_date']} есть", len(row) == 1):
        continue
    row = row.iloc[0]
    diff = {}
    for k in FEATURES[2:]:
        want, have = c[k], row[k]
        same = pd.isna(have) if want is None else (not pd.isna(have) and (have == want if isinstance(want, str)
                                                                          else float(have) == float(want)))
        if not same:
            diff[k] = f"{have} вместо {want}"
    check(f"контроль {c['user_id']}: признаки и метка", not diff, "; ".join(f"{k}: {v}" for k, v in diff.items()))

# --- 2. Реестр и эксперимент ---
print("\nMLflow")
client = MlflowClient()
try:
    mv = client.get_model_version_by_alias(MODEL, ALIAS)
except Exception as e:
    check(f"в реестре есть {MODEL}@{ALIAS}", False, str(e).splitlines()[0])
    done()
check(f"в реестре есть {MODEL}@{ALIAS}", True)
print(f"     версия {mv.version}, run {mv.run_id}")
run = client.get_run(mv.run_id)
n_runs = len(client.search_runs([run.info.experiment_id], max_results=1000))
check("в эксперименте не меньше 3 запусков", n_runs >= 3, f"запусков {n_runs}")
logged_auc = run.data.metrics.get("test_roc_auc")
check("в run залогирована метрика test_roc_auc", logged_auc is not None)
check(f"в run залогирована метрика precision_at_{quality['call_budget']}",
      f"precision_at_{quality['call_budget']}" in run.data.metrics)

train_data = run.data.tags.get("train_data") or run.data.params.get("train_data")
if check("в run указан train_data — путь к обучающей выборке в S3", bool(train_data)):
    u = urlparse(train_data)
    try:
        boto3.client("s3").head_object(Bucket=u.netloc, Key=u.path.lstrip("/"))
        check(f"обучающая выборка {train_data} лежит в MinIO", True)
    except Exception as e:
        check(f"обучающая выборка {train_data} лежит в MinIO", False, str(e))

uri = f"models:/{MODEL}/{mv.version}"
signature = mlflow.models.get_model_info(uri).signature
if not check("модель залогирована с signature", signature is not None):
    done()
columns = signature.inputs.input_names()
check("признаки модели есть в витрине", set(columns) <= set(mart.columns),
      f"нет в витрине: {sorted(set(columns) - set(mart.columns))}")
check("модель не видит метку и ключи", not {"churned", "user_id", "cutoff_date"} & set(columns),
      f"во входе модели {sorted({'churned', 'user_id', 'cutoff_date'} & set(columns))}")
if failures:
    done()

# --- 3. Качество на отложенном срезе, пересчитанное независимо ---
model = mlflow.sklearn.load_model(uri)
test = both[both["cutoff_date"] == TEST]
proba = model.predict_proba(test[columns])[:, 1]
auc = roc_auc_score(test["churned_expected"].astype(bool), proba)
print(f"     ROC-AUC на срезе {TEST}: {auc:.4f} (в run: {logged_auc})")
check(f"ROC-AUC на {TEST} не ниже {quality['threshold']}", auc >= quality["threshold"], f"{auc:.4f}")
check("ROC-AUC не подозрительно высокий (≤ 0.95, иначе ищите утечку)", auc <= 0.95, f"{auc:.4f}")
check("test_roc_auc в run совпадает с пересчётом (±0.005)",
      logged_auc is not None and abs(logged_auc - auc) <= 0.005, f"в run {logged_auc}, пересчёт {auc:.4f}")

# --- 4. Список на обзвон ---
print("\nСписок на обзвон")
k = quality["call_budget"]
if pd.read_sql("SELECT to_regclass('student.call_list') AS t", engine)["t"].isna().all():
    check("есть таблица student.call_list", False)
else:
    calls = pd.read_sql("SELECT user_id FROM student.call_list", engine)["user_id"]
    scoring = both[both["cutoff_date"] == SCORING]
    top = set(scoring["user_id"].to_numpy()[np.argsort(-model.predict_proba(scoring[columns])[:, 1])[:k]])
    check(f"в student.call_list ровно {k} разных пользователей", len(calls) == k and calls.is_unique,
          f"строк {len(calls)}, разных {calls.nunique()}")
    overlap = len(set(calls) & top) / k
    check(f"student.call_list — топ-{k} по {MODEL}@{ALIAS} на {SCORING} (совпадение ≥ 95%)", overlap >= 0.95,
          f"совпадение {overlap:.0%}")

# --- 5. model-api отвечает той же моделью и теми же числами ---
print("\nmodel-api")
api = os.environ.get("MODEL_API_URL", "http://model-api:8000")
try:
    health = requests.get(f"{api}/health", timeout=10).json()
except requests.RequestException as e:
    check("model-api отвечает", False, str(e))
    done()
check(f"model-api держит версию {mv.version}", str(health.get("model_version")) == str(mv.version),
      f"в сервисе {health.get('model_version')}: выполните POST /reload или docker compose restart model-api")
ids = [c["user_id"] for c in control["users"] if c["active"]] + test["user_id"].head(20).tolist()
r = requests.post(f"{api}/predict", json={"user_ids": ids, "cutoff_date": TEST}, timeout=30)
if check("POST /predict отвечает 200", r.status_code == 200, f"{r.status_code}: {r.text[:300]}"):
    online = pd.DataFrame(r.json()["predictions"]).set_index("user_id")["churn_probability"]
    rows = both[both["cutoff_date"] == TEST].set_index("user_id").loc[ids]
    offline = pd.Series(model.predict_proba(rows[columns])[:, 1], index=ids)
    gap = (online.loc[ids] - offline).abs().max()
    check(f"/predict = предсказание модели в pandas ({len(ids)} пользователей)", gap < 1e-9,
          f"максимальное расхождение {gap:.2e}")

done()
