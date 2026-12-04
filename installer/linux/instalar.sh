#!/usr/bin/env bash
set -Eeuo pipefail

# HRM Open - Instalador Linux
# Ubuntu Server + Docker Compose + PostgreSQL + Caddy

PROJECT_NAME="hrm_open"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

cd "$PROJECT_DIR"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()    { echo -e "${GREEN}[OK]${NC} $*"; }
warning() { echo -e "${YELLOW}[AVISO]${NC} $*"; }
error()   { echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }

echo
echo "=========================================="
echo "          HRM OPEN - INSTALADOR"
echo "=========================================="
echo

# 1. Sistema operativo
if [[ ! -f /etc/os-release ]]; then
    error "No se pudo identificar el sistema operativo."
fi

source /etc/os-release

if [[ "${ID:-}" != "ubuntu" ]]; then
    error "Este instalador está preparado para Ubuntu. Sistema detectado: ${PRETTY_NAME:-desconocido}"
fi

info "Sistema detectado: ${PRETTY_NAME}"

# 2. Requisitos
command -v docker >/dev/null 2>&1 || error "Docker Engine no está instalado."
docker info >/dev/null 2>&1 || error "Docker no está activo o el usuario no tiene permisos para utilizarlo."

command -v openssl >/dev/null 2>&1 || error "Falta OpenSSL. Instalalo con: sudo apt install openssl"
command -v getent >/dev/null 2>&1 || error "No se encuentra el comando getent."

command -v sort >/dev/null 2>&1 || error "No se encuentra el comando sort."

COMPOSE_VERSION="$(docker compose version --short 2>/dev/null || true)"
if [[ -z "$COMPOSE_VERSION" ]]; then
    COMPOSE_VERSION="$(docker compose version 2>/dev/null | awk '{print $NF}' | sed 's/^v//')"
fi
COMPOSE_VERSION="${COMPOSE_VERSION#v}"

if [[ -z "$COMPOSE_VERSION" ]] ||
   ! printf '%s\n%s\n' "2.24.0" "$COMPOSE_VERSION" | sort -V -C; then
    error "Se requiere Docker Compose 2.24.0 o superior. Detectado: ${COMPOSE_VERSION:-no disponible}"
fi

info "Docker Engine y Docker Compose ${COMPOSE_VERSION} disponibles."

# 3. Archivos del proyecto
[[ -f docker-compose.yml ]] || error "No se encuentra docker-compose.yml."
[[ -f docker-compose.linux.yml ]] || error "No se encuentra docker-compose.linux.yml."
[[ -f .env.example ]] || error "No se encuentra .env.example."
[[ -f Dockerfile ]] || error "No se encuentra Dockerfile."

[[ -f deploy/caddy/Caddyfile.internal ]] || error "No se encuentra Caddyfile.internal."
[[ -f deploy/caddy/Caddyfile.vps ]] || error "No se encuentra Caddyfile.vps."

# 4. No sobrescribir configuración existente
if [[ -e .env ]]; then
    error "Ya existe .env. No se modificó ningún archivo. Revisá la configuración existente antes de continuar."
fi

# 5. Dominio o nombre DNS
echo
echo "Ingresá el nombre DNS con el que se accederá a HRM Open."
echo "Ejemplo: hrm.empresa.local o rrhh.empresa.com"
echo

read -rp "Nombre DNS: " HRM_DOMAIN
HRM_DOMAIN="${HRM_DOMAIN,,}"

if [[ ! "$HRM_DOMAIN" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] ||
   [[ "$HRM_DOMAIN" == *".."* ]] ||
   [[ "$HRM_DOMAIN" == *"." ]]; then
    error "El nombre DNS ingresado no tiene un formato válido."
fi

# 6. Modalidad de instalación
echo
echo "Seleccioná la modalidad de acceso:"
echo
echo "1) Red interna / corporativa"
echo "   Caddy genera certificados con su CA interna."
echo "   Los equipos clientes deberán confiar en esa CA."
echo
echo "2) VPS / Internet"
echo "   Caddy obtiene automáticamente un certificado público."
echo "   El dominio debe resolver públicamente hacia este servidor."
echo

read -rp "Opción [1/2]: " MODE

case "$MODE" in
    1)
        CADDYFILE="Caddyfile.internal"
        ;;
    2)
        CADDYFILE="Caddyfile.vps"
        ;;
    *)
        error "Opción inválida."
        ;;
esac

# 7. Verificación DNS informativa
echo
if getent hosts "$HRM_DOMAIN" >/dev/null 2>&1; then
    info "El nombre DNS resuelve desde este servidor."
else
    if [[ "$CADDYFILE" == "Caddyfile.vps" ]]; then
        error "El dominio no resuelve desde este servidor. Configurá el DNS público antes de instalar."
    else
        warning "El nombre DNS todavía no resuelve desde este servidor."
        warning "Verificá que los equipos de la red interna puedan resolverlo."
    fi
fi

# 8. Confirmación
echo
echo "------------------------------------------"
echo "RESUMEN DE INSTALACIÓN"
echo "------------------------------------------"
echo "Proyecto:       $PROJECT_NAME"
echo "Directorio:     $PROJECT_DIR"
echo "Nombre DNS:     $HRM_DOMAIN"
echo "Modalidad:      $MODE"
echo "Caddyfile:      $CADDYFILE"
echo "Base de datos:  PostgreSQL 16"
echo "Acceso web:     HTTPS"
echo "------------------------------------------"
echo

read -rp "¿Continuar con la instalación? [s/N]: " CONFIRM
[[ "$CONFIRM" =~ ^[sS]$ ]] || {
    echo "Instalación cancelada. No se realizaron cambios."
    exit 0
}

# 9. Generación de credenciales
POSTGRES_PASSWORD="$(openssl rand -hex 32)"
SECRET_KEY="$(openssl rand -hex 48)"

# 10. Creación protegida del .env
umask 077

cat > .env <<ENV
# HRM Open - Configuración de producción Linux

POSTGRES_DB=hrm_open
POSTGRES_USER=hrm_user
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}

SECRET_KEY=${SECRET_KEY}

ALLOWED_HOSTS=localhost,127.0.0.1
CSRF_TRUSTED_ORIGINS=http://localhost:8000,http://127.0.0.1:8000

OLLAMA_BASE_URL=http://host.docker.internal:11434/api/generate
OLLAMA_CV_MODEL=qwen2.5:3b
OLLAMA_TIMEOUT_SECONDS=90

PORTAL_ENABLED=True

HRM_DOMAIN=${HRM_DOMAIN}
CADDYFILE=${CADDYFILE}
ENV

chmod 600 .env
info "Archivo .env generado con credenciales seguras y permisos 600."

# 11. Validación de Docker Compose
COMPOSE=(
    docker compose
    --env-file .env
    -p "$PROJECT_NAME"
    -f docker-compose.yml
    -f docker-compose.linux.yml
)

echo
info "Validando configuración Docker Compose..."
"${COMPOSE[@]}" config --quiet

# 12. Validación de Caddy
info "Validando configuración de Caddy..."
"${COMPOSE[@]}" run --rm --no-deps caddy \
    caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

# 13. Construcción y puesta en marcha
echo
info "Construyendo y levantando HRM Open..."
"${COMPOSE[@]}" up -d --build

# 14. Resultado
echo
echo "=========================================="
info "Instalación finalizada."
echo "=========================================="
echo
echo "Acceso: https://${HRM_DOMAIN}"
echo
echo "Para consultar los servicios:"
echo "  ${COMPOSE[*]} ps"
echo
echo "Para consultar los registros:"
echo "  ${COMPOSE[*]} logs -f"
echo
echo "IMPORTANTE:"
echo "- No elimines los volúmenes Docker."
echo "- Conservá el archivo .env en forma privada."
echo "- En red interna, configurá la confianza de la CA de Caddy en los clientes."
echo "- Ollama es opcional y no se instala automáticamente."
echo
