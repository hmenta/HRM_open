FROM python:3.12-slim

WORKDIR /app

# Dependencias necesarias para PostgreSQL
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Dependencias Python
COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Código de la aplicación
COPY . .

# Directorios persistentes y estáticos
RUN mkdir -p /app/staticfiles /app/media

EXPOSE 8000

# Servidor de aplicaciones
CMD ["gunicorn", "hrm_open.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]

