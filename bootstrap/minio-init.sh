#!/bin/sh
# Сервис minio-init: бакеты, политики и пользователи MinIO. Повторный запуск ничего не ломает
# и синхронизирует пароли с .env.
set -eu

for i in $(seq 60); do
    mc alias set lab http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1 && break
    sleep 1
done

mc mb --ignore-existing lab/mlflow lab/datasets
mc admin policy create lab mlflow-artifacts /bootstrap/minio/mlflow-artifacts.json
mc admin policy create lab student /bootstrap/minio/student.json
mc admin user add lab mlflow "$MLFLOW_S3_PASSWORD"
mc admin user add lab student "$STUDENT_S3_PASSWORD"
# attach падает, если политика уже прикреплена, — прикрепляем только недостающее (grep в образе нет)
attach() {
    case "$(mc admin user info lab "$2")" in
        *"PolicyName: $1"*) ;;
        *) mc admin policy attach lab "$1" --user "$2" ;;
    esac
}
attach mlflow-artifacts mlflow
attach student student
echo "MinIO готов: бакеты mlflow и datasets, пользователи mlflow и student."
