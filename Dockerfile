# === SVINOTA Dockerfile ===
# Мультиплеерная карточная игра на Flask + Socket.IO + PostgreSQL

FROM python:3.11-slim AS base

# Системные зависимости для psycopg2
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libpq-dev \
        wait-for-it \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Установка Python-зависимостей (отдельный слой для кэширования)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Копирование исходного кода
COPY . .

# Делаем entrypoint исполняемым
RUN chmod +x entrypoint.sh

# Порт Flask/Gunicorn
EXPOSE 5000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5000/health')" || exit 1

# Стартовый скрипт: ожидание БД → миграции → запуск сервера
ENTRYPOINT ["./entrypoint.sh"]
