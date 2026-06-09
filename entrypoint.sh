#!/bin/bash
set -e

echo "========================================="
echo "  SVINOTA — Запуск приложения"
echo "========================================="

# Ждем, пока PostgreSQL будет готов принять соединения
# Мы используем переменные PGHOST и PGPORT, которые предоставляет Railway
if [ -n "$PGHOST" ] && [ -n "$PGPORT" ]; then
  echo "[1/3] Ожидание подключения к PostgreSQL ($PGHOST:$PGPORT)..."
  wait-for-it "$PGHOST:$PGPORT" -t 60 -- echo "✅ PostgreSQL готова!"
else
  echo "⚠️ Переменные PGHOST или PGPORT не заданы. Пропускаем ожидание БД."
fi

echo "[2/3] Применение миграций..."
flask db upgrade

echo "[3/3] Запуск Gunicorn..."
exec gunicorn --worker-class eventlet -w 1 --bind 0.0.0.0:${PORT:-5000} run:app