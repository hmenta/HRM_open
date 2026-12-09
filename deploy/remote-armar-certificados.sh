#!/bin/bash
# Arma, dentro del contenedor portal-rrhh, los certificados de ausencia del historial a partir de las novedades del sistema
# anterior que tenían comprobante (README: «Certificados y novedades»). Se corre UNA vez después de actualizar el módulo.
# Uso:  bash remote-armar-certificados.sh              -> solo simulación (no guarda nada)
#       bash remote-armar-certificados.sh --de-verdad  -> simulación, copia de la base y el armado
# No toca nginx, el portal ni los demás contenedores. Se puede repetir sin duplicar (solo toma novedades sin certificado).
set -euo pipefail
DATA=/opt/crononia/rrhh/data
BACKUPS=/opt/crononia/rrhh-backups

echo "=== simulación ==="
docker exec portal-rrhh python manage.py armar_certificados

if [ "${1:-}" = "--de-verdad" ]; then
  echo "=== copia de la base antes de armar ==="
  docker exec portal-rrhh python -c "import sqlite3; s=sqlite3.connect('/data/db.sqlite3'); d=sqlite3.connect('/data/antes-de-certificados.sqlite3'); s.backup(d); d.close(); s.close()"
  DEST="$BACKUPS/db.sqlite3.$(date +%Y%m%d-%H%M%S)-antes-de-certificados"
  sudo mv "$DATA/antes-de-certificados.sqlite3" "$DEST" && sudo chmod 600 "$DEST" && echo "backup: $DEST"
  echo "=== armado ==="
  docker exec portal-rrhh python manage.py armar_certificados --de-verdad
fi
