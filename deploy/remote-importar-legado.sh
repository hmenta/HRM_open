#!/bin/bash
# Importa la exportación del RRHH anterior dentro del contenedor portal-rrhh (README: «Migración del RRHH anterior»).
# Antes: copiar legado/ y convertidos/ (salida de exportar_legado.py y preparar_legado.py) a /opt/crononia/rrhh/data/.
# Uso:  bash remote-importar-legado.sh              -> solo simulación (no guarda nada)
#       bash remote-importar-legado.sh --de-verdad  -> simulación, copia de la base y la importación
# No toca nginx, el portal ni los demás contenedores.
set -euo pipefail
DATA=/opt/crononia/rrhh/data
BACKUPS=/opt/crononia/rrhh-backups
[ -f "$DATA/legado/legado.sqlite3" ] || { echo "Falta $DATA/legado/legado.sqlite3"; exit 1; }
ARGS=(/data/legado)
[ -f "$DATA/convertidos/conversiones.json" ] && ARGS+=(--convertidos /data/convertidos)

# Los archivos tienen que ser del usuario del contenedor (10001) para que el importador use hard-links en vez de copiar.
sudo chown -R 10001:10001 "$DATA/legado"
[ -d "$DATA/convertidos" ] && sudo chown -R 10001:10001 "$DATA/convertidos"

echo "=== simulación ==="
docker exec portal-rrhh python manage.py importar_sistema_anterior "${ARGS[@]}" --simular | tail -n 45

if [ "${1:-}" = "--de-verdad" ]; then
  echo "=== copia de la base antes de importar ==="
  docker exec portal-rrhh python -c "import sqlite3; s=sqlite3.connect('/data/db.sqlite3'); d=sqlite3.connect('/data/antes-de-importar.sqlite3'); s.backup(d); d.close(); s.close()"
  DEST="$BACKUPS/db.sqlite3.$(date +%Y%m%d-%H%M%S)-antes-de-importar"
  sudo mv "$DATA/antes-de-importar.sqlite3" "$DEST" && sudo chmod 600 "$DEST" && echo "backup: $DEST"
  echo "=== importación ==="
  docker exec portal-rrhh python manage.py importar_sistema_anterior "${ARGS[@]}" | tail -n 45
fi
