#!/bin/sh
# Arranque del contenedor: espera a la base si hace falta, la actualiza y levanta el servidor.
set -e

# Se usa sh (no bash) porque la imagen es slim. El script termina en `exec gunicorn`, así que gunicorn queda como
# proceso principal del contenedor y recibe las señales de docker stop.
# --- PostgreSQL: esperar a que la base acepte conexiones antes de migrar -----------------------------------
# (con docker compose el contenedor de la base puede estar arrancando todavía). Con SQLite no se hace nada.
# Se prueba con la misma configuración que usa la aplicación (DATABASE_URL, usuario, clave, SSL...).
# Variables opcionales: DB_ESPERA_INTENTOS (por defecto 30) y DB_ESPERA_PAUSA en segundos (por defecto 2).
case "${DATABASE_URL:-}" in
  postgres://*|postgresql://*)
    intentos="${DB_ESPERA_INTENTOS:-30}"
    pausa="${DB_ESPERA_PAUSA:-2}"
    # Mini programa de Python: arma Django con la configuración real y abre una conexión. Códigos de salida:
    # 0 = la base responde, 1 = todavía no (se reintenta), 2 = configuración inválida (no se reintenta).
    sondeo='
import os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "hrm_open.settings")
try:
    import django
    django.setup()
except Exception as e:
    print("la configuración no es válida: %s" % e)
    sys.exit(2)                      # error de configuración: no tiene sentido reintentar
from django.db import connection
try:
    connection.ensure_connection()
except Exception as e:
    detalle = str(e).strip().splitlines()
    print(detalle[-1].strip() if detalle else type(e).__name__)
    sys.exit(1)
'
    # Bucle de reintentos: en cada vuelta se prueba la conexión; salir con error recién al agotar los intentos.
    n=1
    echo "Esperando a PostgreSQL (hasta ${intentos} intentos, uno cada ${pausa} s)..."
    while true; do
      rc=0
      error="$(python -c "$sondeo" 2>&1)" || rc=$?
      if [ "$rc" -eq 0 ]; then
        echo "PostgreSQL acepta conexiones (intento ${n})."
        break
      fi
      if [ "$rc" -eq 2 ]; then
        echo "ERROR: ${error}" >&2
        exit 1
      fi
      if [ "$n" -ge "$intentos" ]; then
        echo "ERROR: PostgreSQL no respondió después de ${intentos} intentos. Último error: ${error}" >&2
        echo "Revisá DATABASE_URL y que el servidor de la base esté levantado y accesible desde este contenedor." >&2
        exit 1
      fi
      echo "  intento ${n}/${intentos}: la base todavía no responde (${error}); reintento en ${pausa} s..."
      n=$((n + 1))
      sleep "$pausa"
    done
    ;;
esac

# Aplica las migraciones pendientes (sin preguntar) antes de aceptar pedidos.
python manage.py migrate --noinput

# Un solo proceso (--workers 1) con varios hilos, con SQLite o con PostgreSQL: el freno de intentos de clave fallidos
# del inicio de sesión vive en la memoria del proceso (caché local), y con más de un proceso cada uno contaría por su
# lado y el bloqueo dejaría de ser confiable. Los hilos alcanzan para esta carga.
exec gunicorn hrm_open.wsgi:application \
  --bind 0.0.0.0:8000 --workers 1 --threads 4 --timeout 90 \
  --access-logfile - --error-logfile -
