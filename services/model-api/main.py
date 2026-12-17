"""model-api — сервис модели оттока.

При старте берёт из MLflow Model Registry версию, на которую указывает алиас
models:/churn@champion, и держит её в памяти. Признаки читает из витрины
student.churn_features (роль model_api, только чтение) — так онлайн-предсказание
считается по тем же признакам, что и при обучении.

Новая версия модели или перестановка алиаса подхватываются только при
перезагрузке модели: POST /reload или перезапуск сервиса (docker compose restart model-api).
"""

import os
import time
import urllib.request
from contextlib import asynccontextmanager
from datetime import date

import mlflow
import pandas as pd
from fastapi import FastAPI, HTTPException
from mlflow import MlflowClient
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text

MODEL_NAME = os.environ.get("MODEL_NAME", "churn")
MODEL_ALIAS = os.environ.get("MODEL_ALIAS", "champion")
FEATURES_TABLE = "student.churn_features"

engine = create_engine(os.environ["DATABASE_URL"])
state = {"model": None, "version": None, "run_id": None, "columns": None, "error": None}


def load_model():
    try:
        mv = MlflowClient().get_model_version_by_alias(MODEL_NAME, MODEL_ALIAS)
        uri = f"models:/{MODEL_NAME}/{mv.version}"
        signature = mlflow.models.get_model_info(uri).signature
        if signature is None:
            raise RuntimeError("модель залогирована без signature — передайте её в log_model (см. задание)")
        state.update(model=mlflow.sklearn.load_model(uri), version=mv.version, run_id=mv.run_id,
                     columns=signature.inputs.input_names(), error=None)
        print(f"Загружена модель {MODEL_NAME} v{mv.version} (@{MODEL_ALIAS}), признаки: {state['columns']}")
    except Exception as e:  # сервис поднимается и без модели: /health покажет причину
        state.update(model=None, version=None, run_id=None, columns=None, error=f"{type(e).__name__}: {e}")
        print(f"Модель {MODEL_NAME}@{MODEL_ALIAS} не загружена: {state['error']}")


def wait_for_mlflow():
    # depends_on не действует при docker compose restart — ждём MLflow сами
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{os.environ['MLFLOW_TRACKING_URI']}/health", timeout=2)
            return
        except OSError:
            time.sleep(1)


@asynccontextmanager
async def lifespan(app):
    wait_for_mlflow()
    load_model()
    yield


app = FastAPI(title="model-api: отток подписчиков", lifespan=lifespan)


class PredictRequest(BaseModel):
    user_ids: list[int] = Field(min_length=1, max_length=1000, examples=[[900001, 900004]])
    cutoff_date: date | None = Field(None, description="Дата среза; по умолчанию — последняя в витрине")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": f"{MODEL_NAME}@{MODEL_ALIAS}",
        "model_version": state["version"],
        "run_id": state["run_id"],
        "features": state["columns"],
        "error": state["error"],
    }


@app.post("/reload")
def reload():
    """Перечитать алиас в реестре и загрузить модель заново."""
    load_model()
    return health()


@app.post("/predict")
def predict(req: PredictRequest):
    if state["model"] is None:
        raise HTTPException(503, f"Модель {MODEL_NAME}@{MODEL_ALIAS} не загружена: {state['error']}. "
                                 "Зарегистрируйте модель, поставьте алиас и вызовите POST /reload.")
    with engine.connect() as conn:
        cutoff = req.cutoff_date or conn.execute(text(f"SELECT max(cutoff_date) FROM {FEATURES_TABLE}")).scalar()
        rows = pd.read_sql(
            text(f"SELECT * FROM {FEATURES_TABLE} WHERE cutoff_date = :c AND user_id = ANY(:ids)"),
            conn, params={"c": cutoff, "ids": req.user_ids},
        )
    if rows["user_id"].duplicated().any():
        raise HTTPException(409, f"В {FEATURES_TABLE} несколько строк на пользователя за {cutoff}")
    missing = sorted(set(req.user_ids) - set(rows["user_id"]))
    if missing:
        raise HTTPException(404, f"Нет признаков на {cutoff} для user_id: {missing[:20]}")
    rows = rows.set_index("user_id").loc[req.user_ids]
    proba = state["model"].predict_proba(rows[state["columns"]])[:, 1]
    return {
        "model": f"{MODEL_NAME}@{MODEL_ALIAS}",
        "model_version": state["version"],
        "cutoff_date": str(cutoff),
        "predictions": [{"user_id": int(u), "churn_probability": float(p)} for u, p in zip(req.user_ids, proba)],
    }
