#!/bin/bash
# Instala o actualiza el módulo de Recursos Humanos como contenedor propio (portal-rrhh) en /opt/crononia/rrhh.
# NO toca el portal (portal-reportes), ni nginx, ni el compose de los demás servicios del servidor.
# Uso (desde la PC):  scp rrhh-deploy.tgz gpt@10.9.1.124:/tmp/  y luego  ssh gpt@10.9.1.124 'bash -s' < remote-install-rrhh.sh
set -euo pipefail
DIR=/opt/crononia/rrhh
BACKUPS=/opt/crononia/rrhh-backups
[ -f /tmp/rrhh-deploy.tgz ] || { echo "Falta /tmp/rrhh-deploy.tgz"; exit 1; }

sudo mkdir -p "$DIR" "$BACKUPS"
sudo chown "$(id -un):$(id -gn)" "$DIR"
cd "$DIR"
mkdir -p data

# Si ya había una versión andando: copia consistente de la base antes de actualizar
if docker ps --format '{{.Names}}' | grep -qx portal-rrhh && [ -f data/db.sqlite3 ]; then
  docker exec portal-rrhh python -c "import sqlite3; s=sqlite3.connect('/data/db.sqlite3'); d=sqlite3.connect('/data/backup-tmp.sqlite3'); s.backup(d); d.close(); s.close(); print('copia de la base generada')"
  DEST="$BACKUPS/db.sqlite3.$(date +%Y%m%d-%H%M%S)"
  sudo mv data/backup-tmp.sqlite3 "$DEST" && sudo chmod 600 "$DEST" && echo "backup: $DEST"
fi

tar -xzf /tmp/rrhh-deploy.tgz -C "$DIR" && rm -f /tmp/rrhh-deploy.tgz

# Configuración: solo se crea la primera vez (la clave secreta se genera acá y no se muestra)
if [ ! -f .env ]; then
  CLAVE=$(openssl rand -base64 60 | tr -d '\n=+/' | cut -c1-64)
  umask 077
  cat > .env <<EOF
DEBUG=False
SECRET_KEY=${CLAVE}
ALLOWED_HOSTS=portal.cronon.local,portal,localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://portal.cronon.local,http://portal
URL_PREFIX=rrhh
PORTAL_URL=/
COOKIES_SEGURAS=False
EOF
  echo ".env creado (chmod 600)"
fi
chmod 600 .env

# El contenedor corre con el usuario 10001: tiene que poder escribir en data/
sudo chown -R 10001:10001 data

echo "--- construcción y arranque ---"
docker compose up -d --build 2>&1 | tail -5

echo "--- esperando que responda ---"
for i in $(seq 1 30); do
  estado=$(docker inspect -f '{{.State.Health.Status}}' portal-rrhh 2>/dev/null || echo "sin-dato")
  [ "$estado" = "healthy" ] && break
  sleep 2
done
docker ps --filter name=portal-rrhh --format '{{.Names}}  {{.Status}}  {{.Ports}}'
docker logs portal-rrhh 2>&1 | tail -6
echo -n "respuesta local del módulo -> "
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: portal.cronon.local' http://127.0.0.1:8001/accounts/login/
echo
echo "Falta crear el primer usuario administrador (lo hace una persona, con su propia contraseña):"
echo "  docker exec -it portal-rrhh python manage.py createsuperuser"
