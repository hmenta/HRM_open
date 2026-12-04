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
echo "        HRM OPEN - DESINSTALADOR"
echo "=========================================="
echo

[[ -f .env ]] || error "No se encuentra .env. No se puede identificar la configuración de esta instalación."
command -v docker >/dev/null 2>&1 || error "Docker no está instalado."
docker info >/dev/null 2>&1 || error "Docker no está disponible."

COMPOSE=(
    docker compose
    --env-file .env
    -p "$PROJECT_NAME"
    -f docker-compose.yml
    -f docker-compose.linux.yml
)

echo "Esta operación eliminará:"
echo "- Los contenedores de HRM Open."
echo "- La red Docker del proyecto."

echo
echo "Se conservarán:"
echo "- La base de datos PostgreSQL y sus volúmenes."
echo "- Los archivos multimedia."
echo "- Los archivos estáticos persistidos."
echo "- Los datos de Caddy."
echo "- El archivo .env y las credenciales."

echo
echo "No se ejecutará docker compose down -v."
echo

read -rp "¿Confirmás la desinstalación? [s/N]: " CONFIRM
[[ "$CONFIRM" =~ ^[sS]$ ]] || {
    echo "Desinstalación cancelada."
    exit 0
}

info "Deteniendo y eliminando contenedores y red..."
"${COMPOSE[@]}" down

echo
info "Desinstalación finalizada."
echo
echo "Los volúmenes y .env permanecen conservados."
echo "Para volver a iniciar HRM Open:"
echo "  installer/linux/actualizar.sh"
echo
echo "Para eliminar datos definitivamente se requiere un procedimiento"
echo "separado, con respaldo previo y confirmación explícita."
echo
