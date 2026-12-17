#!/bin/sh
# Сервис db-init: сверяет CSV с контрольными суммами и запускает init.sql.
set -eu

# depends_on не действует при docker compose restart — ждём сервер сами.
for i in $(seq 60); do
    pg_isready -q -h postgres -U "$POSTGRES_USER" && break
    sleep 1
done

cd /data/v1
if ! sha256sum -c SHA256SUMS; then
    echo "CSV в data/v1 повреждены или изменены (на Windows — проверьте, что git не заменил переводы строк, см. README)." >&2
    exit 1
fi

psql -h postgres -U "$POSTGRES_USER" -d postgres \
    -v student_password="$STUDENT_PASSWORD" \
    -v mlflow_db_password="$MLFLOW_DB_PASSWORD" \
    -v model_api_password="$MODEL_API_DB_PASSWORD" \
    -f /bootstrap/init.sql
