#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_NAME="hrm_open"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

cd "$PROJECT_DIR"

info() { echo "[OK] $*"; }
error() { echo "[ERROR] $*" >&2; exit 1; }

[[ -f .env ]] || error "No existe .env."
command -v docker >/dev/null 2>&1 || error "Docker no está instalado."
docker info >/dev/null 2>&1 || error "Docker no está disponible."
command -v tar >/dev/null 2>&1 || error "No se encuentra tar."
command -v gzip >/dev/null 2>&1 || error "No se encuentra gzip."

COMPOSE=(
    docker compose
    --env-file .env
    -p "$PROJECT_NAME"
    -f docker-compose.yml
    -f docker-compose.linux.yml
)

BACKUP_ROOT="${BACKUP_DIR:-$PROJECT_DIR/backups}"

mkdir -p "$BACKUP_ROOT"
BACKUP_ROOT="$(cd "$BACKUP_ROOT" && pwd)"

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR_CURRENT="$BACKUP_ROOT/$TIMESTAMP"

mkdir -p "$BACKUP_DIR_CURRENT"
chmod 700 "$BACKUP_ROOT" "$BACKUP_DIR_CURRENT"

cleanup() {
    if [[ -d "$BACKUP_DIR_CURRENT" ]]; then
        find "$BACKUP_DIR_CURRENT" -maxdepth 1 -type f -name '*.tmp' -delete
    fi
}
trap cleanup EXIT

echo
echo "=========================================="
echo "         HRM OPEN - RESPALDO"
echo "=========================================="
echo
echo "Destino: $BACKUP_DIR_CURRENT"
echo

"${COMPOSE[@]}" ps

echo
read -rp "¿Crear el respaldo? [s/N]: " CONFIRM
[[ "$CONFIRM" =~ ^[sS]$ ]] || {
    rmdir "$BACKUP_DIR_CURRENT" 2>/dev/null || true
    echo "Respaldo cancelado."
    exit 0
}

# 1. Respaldo de PostgreSQL
info "Respaldando PostgreSQL..."

"${COMPOSE[@]}" exec -T db sh -c \
    'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' \
    > "$BACKUP_DIR_CURRENT/postgresql.dump.tmp"

mv "$BACKUP_DIR_CURRENT/postgresql.dump.tmp" \
   "$BACKUP_DIR_CURRENT/postgresql.dump"

[[ -s "$BACKUP_DIR_CURRENT/postgresql.dump" ]] ||
    error "El respaldo de PostgreSQL está vacío."

# 2. Respaldo de archivos multimedia
info "Respaldando archivos multimedia..."

"${COMPOSE[@]}" exec -T web tar -czf - -C /app media \
    > "$BACKUP_DIR_CURRENT/media.tar.gz.tmp"

mv "$BACKUP_DIR_CURRENT/media.tar.gz.tmp" \
   "$BACKUP_DIR_CURRENT/media.tar.gz"

[[ -s "$BACKUP_DIR_CURRENT/media.tar.gz" ]] ||
    error "El respaldo de archivos multimedia está vacío."

# 3. Copia de configuración privada
info "Copiando configuración de entorno..."

install -m 600 .env "$BACKUP_DIR_CURRENT/.env"

# 4. Verificación de archivos
info "Verificando integridad de archivos..."

gzip -t "$BACKUP_DIR_CURRENT/media.tar.gz"

docker run --rm \
    -v "$BACKUP_DIR_CURRENT:/backup:ro" \
    postgres:16 \
    pg_restore --list /backup/postgresql.dump >/dev/null

# 5. Resumen
chmod 600 "$BACKUP_DIR_CURRENT"/*
chmod 600 "$BACKUP_DIR_CURRENT/.env"

echo
echo "=========================================="
info "Respaldo completado correctamente."
echo "=========================================="
echo
echo "Ubicación: $BACKUP_DIR_CURRENT"
echo
du -h "$BACKUP_DIR_CURRENT"/*
echo
echo "IMPORTANTE:"
echo "- Conservá los respaldos fuera del servidor."
echo "- El archivo .env contiene credenciales sensibles."
echo "- No subas la carpeta backups a GitHub."
echo
