#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_NAME="hrm_open"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

cd "$PROJECT_DIR"

info() { echo "[OK] $*"; }
error() { echo "[ERROR] $*" >&2; exit 1; }

echo
echo "=========================================="
echo "       HRM OPEN - ACTUALIZADOR"
echo "=========================================="
echo

[[ -f .env ]] || error "No existe .env. Ejecutá primero instalar.sh."
[[ -f docker-compose.yml ]] || error "No se encuentra docker-compose.yml."
[[ -f docker-compose.linux.yml ]] || error "No se encuentra docker-compose.linux.yml."

command -v docker >/dev/null 2>&1 || error "Docker no está instalado."
docker info >/dev/null 2>&1 || error "Docker no está disponible."

COMPOSE=(
    docker compose
    --env-file .env
    -p "$PROJECT_NAME"
    -f docker-compose.yml
    -f docker-compose.linux.yml
)

echo "Se actualizará HRM Open."
echo "La configuración .env y los volúmenes se conservarán."
echo

read -rp "¿Continuar? [s/N]: " CONFIRM
[[ "$CONFIRM" =~ ^[sS]$ ]] || {
    echo "Actualización cancelada."
    exit 0
}

info "Validando configuración..."
"${COMPOSE[@]}" config --quiet

info "Construyendo y actualizando servicios..."
"${COMPOSE[@]}" up -d --build

echo
info "Actualización finalizada."
echo
echo "Estado de los servicios:"
"${COMPOSE[@]}" ps

echo
echo "Para consultar los registros:"
echo "docker compose --env-file .env -p $PROJECT_NAME -f docker-compose.yml -f docker-compose.linux.yml logs -f"
echo
echo "IMPORTANTE: no se eliminaron ni modificaron los volúmenes de datos."
