#!/bin/bash
# === SVINOTA Entrypoint ===
# 1. Ожидание доступности PostgreSQL
# 2. Запуск миграций БД (flask db upgrade)
# 3. Запуск Gunicorn с eventlet для WebSocket

set -e

echo "========================================="
echo "  SVINOTA — Запуск приложения"
echo "========================================="

# ─── Ожидание PostgreSQL ───
echo "[1/3] Ожидание подключения к PostgreSQL..."
MAX_RETRIES=30
RETRY_COUNT=0

while [ $RETRY_COUNT -lt $MAX_RETRIES ]; do
    if python -c "
import psycopg2
import os
conn = psycopg2.connect(os.environ['DATABASE_URL'])
conn.close()
" 2>/dev/null; then
        echo "  ✓ PostgreSQL доступна"
        break
    fi

    RETRY_COUNT=$((RETRY_COUNT + 1))
    echo "  ⏳ Попытка $RETRY_COUNT/$MAX_RETRIES — PostgreSQL ещё не готова..."
    sleep 2
done

if [ $RETRY_COUNT -eq $MAX_RETRIES ]; then
    echo "  ✗ Не удалось подключиться к PostgreSQL за $MAX_RETRIES попыток"
    exit 1
fi

# ─── Миграции БД ───
echo "[2/3] Запуск миграций базы данных..."
flask db upgrade
echo "  ✓ Миграции применены"

# ─── Запуск Gunicorn ───
echo "[3/3] Запуск Gunicorn (eventlet, 1 worker)..."
echo "  → http://0.0.0.0:5000"
echo "========================================="

exec gunicorn \
    --worker-class eventlet \
    --workers 1 \
    --bind 0.0.0.0:5000 \
    --timeout 120 \
    --graceful-timeout 30 \
    --access-logfile - \
    --error-logfile - \
    run:app
