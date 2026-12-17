FROM quay.io/jupyter/scipy-notebook:2026-12-06
# pandas, scikit-learn, SQLAlchemy и matplotlib уже в образе.
# Добавляем клиент MLflow, S3 (boto3) и драйвер PostgreSQL. На этом же образе работает model-api:
# версии scikit-learn и numpy при обучении и в сервисе совпадают.
RUN pip install --no-cache-dir "mlflow==3.18.0" "boto3==1.44.19" "psycopg[binary]==3.3.9"
