#!/bin/sh
# Arranque del contenedor: actualiza la base si hace falta y levanta el servidor.
set -e
python manage.py migrate --noinput
# Un solo proceso con varios hilos: la base es SQLite y el freno de intentos de clave vive en memoria.
exec gunicorn hrm_open.wsgi:application \
  --bind 0.0.0.0:8000 --workers 1 --threads 4 --timeout 90 \
  --access-logfile - --error-logfile -
