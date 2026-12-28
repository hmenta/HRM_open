# HRM Open – Instalación en Ubuntu/Linux y Docker

## 1. Introducción

HRM Open puede desplegarse en servidores Ubuntu/Linux utilizando Docker y Docker Compose.

La distribución Linux utiliza una arquitectura basada en:

- **Django + Gunicorn:** aplicación web.
- **PostgreSQL 16:** base de datos.
- **Docker Compose:** administración de los servicios.
- **Caddy:** proxy inverso y administración de HTTPS.
- **Volúmenes Docker:** persistencia de datos y archivos.

La instalación permite dos modalidades:

1. **Red interna o corporativa:** acceso mediante DNS interno y certificados TLS.
2. **Servidor público o VPS:** acceso mediante dominio público y certificados HTTPS automáticos.

> **Estado del paquete:** preparado para revisión técnica. La instalación integral en Ubuntu Server todavía está pendiente de validación.

---

## 2. Requisitos del servidor

Como referencia inicial para una instalación pequeña:

| Recurso | Requisito orientativo |
|---|---|
| Sistema operativo | Ubuntu Server LTS de 64 bits |
| CPU | 2 núcleos |
| Memoria RAM | 4 GB |
| Disco | Espacio suficiente para aplicación, base de datos, documentos y respaldos |
| Conectividad | Acceso a Internet o red corporativa |

Software requerido:

- Docker Engine.
- Docker Compose Plugin 2.24.0 o superior.
- OpenSSL.
- Git (si se descarga el proyecto desde GitHub).

### Instalación de Docker

Consultar la documentación oficial:

https://docs.docker.com/engine/install/ubuntu/

Verificar la instalación:

```bash
docker --version
docker compose version
docker info
```

El usuario que ejecute los comandos debe tener permisos para utilizar Docker.

---

## 3. Descargar HRM Open

Clonar la rama de distribución Linux:

```bash
git clone --branch feature/docker-postgresql --single-branch https://github.com/hmenta/HRM_open.git

cd HRM_open
```

Verificar que estén presentes los siguientes archivos:

```text
Dockerfile
docker-compose.yml
docker-compose.linux.yml
.env.example
installer/linux/
deploy/caddy/
docs/linux/
```

---

## 4. Configurar el servidor y el dominio

Antes de instalar, definir el nombre DNS que utilizarán los usuarios.

Ejemplos:

- Red interna: `hrm.empresa.local`
- Servidor público: `rrhh.empresa.com`

El nombre debe resolver hacia la dirección IP del servidor.

### Red interna

El administrador de red deberá configurar el registro DNS correspondiente y permitir que los equipos clientes resuelvan ese nombre.

Caddy utilizará una autoridad certificadora local. Los equipos clientes deberán confiar en el certificado raíz correspondiente.

### VPS o servidor público

El dominio deberá apuntar a la IP pública del servidor.

Se deben habilitar los puertos TCP 80 y 443 en el firewall y en el proveedor de infraestructura.

Caddy gestionará automáticamente la obtención y renovación de los certificados HTTPS públicos.

**Importante:** PostgreSQL y el puerto interno de Django no deben exponerse directamente a Internet.

---

## 5. Instalación automatizada en Ubuntu/Linux

Desde el directorio raíz del proyecto, ejecutar:

```bash
chmod +x installer/linux/*.sh
```

Luego iniciar el instalador:

```bash
./installer/linux/instalar.sh
```

El asistente realizará las siguientes tareas:

1. Verificar que el sistema operativo sea compatible.
2. Comprobar Docker, Docker Compose y OpenSSL.
3. Solicitar el nombre DNS del sistema.
4. Solicitar la modalidad de instalación.
5. Generar credenciales seguras para PostgreSQL.
6. Generar la clave secreta de Django.
7. Crear el archivo de configuración `.env`.
8. Validar la configuración de Docker Compose y Caddy.
9. Construir las imágenes y levantar los servicios.

El archivo `.env` contiene información sensible y no debe compartirse ni publicarse en GitHub.

Si ya existe un archivo `.env`, el instalador evita sobrescribirlo.

---

## 6. Instalación y administración mediante Docker Compose

La distribución también permite administrar los contenedores directamente.

Para realizar una instalación manual, primero se debe configurar el archivo `.env` tomando como referencia `.env.example`.

```bash
cp .env.example .env
chmod 600 .env
```

Editar las variables de configuración:

```bash
nano .env
```

Como mínimo, configurar:

- `POSTGRES_DB`: nombre de la base de datos.
- `POSTGRES_USER`: usuario de PostgreSQL.
- `POSTGRES_PASSWORD`: contraseña segura.
- `SECRET_KEY`: clave secreta de Django, de al menos 50 caracteres.
- `HRM_DOMAIN`: nombre DNS del sistema.
- `CADDYFILE`: modalidad de configuración de Caddy.

Para generar valores aleatorios seguros se puede utilizar OpenSSL:

```bash
openssl rand -hex 32
```

### Seleccionar la modalidad de Caddy

Para una red interna:

```env
CADDYFILE=Caddyfile.internal
```

Para un servidor público:

```env
CADDYFILE=Caddyfile.vps
```

Una vez configurado el archivo `.env`, levantar los servicios:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  up -d --build
```

Este procedimiento construye la aplicación y pone en funcionamiento los servicios definidos para el despliegue Linux.

---

## 7. Verificar el funcionamiento

Consultar el estado de los contenedores:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  ps
```

Consultar los registros:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  logs -f
```

Cuando los servicios estén operativos, acceder desde un navegador:

```text
https://NOMBRE_DNS_CONFIGURADO
```

### Crear el usuario administrador

Si se necesita crear un superusuario de Django:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py createsuperuser
```

Seguir las instrucciones de la consola para completar la creación de la cuenta.

---

## 8. Persistencia y respaldos

HRM Open utiliza volúmenes Docker para conservar:

- Base de datos PostgreSQL.
- Archivos multimedia.
- Archivos estáticos.
- Datos y certificados de Caddy.

Los datos persisten aunque los contenedores se detengan o se actualicen.

**No ejecutar:**

```bash
docker compose down -v
```

Este comando puede eliminar los volúmenes y provocar la pérdida de información.

Para realizar respaldos y tareas de mantenimiento, consultar:

- `docs/linux/ADMINISTRACION_LINUX.md`
- `docs/linux/RESPALDOS_LINUX.md`

---

## 9. Actualización del sistema

La distribución incluye un script para actualizar la instalación:

```bash
./installer/linux/actualizar.sh
```

Se recomienda realizar un respaldo antes de actualizar.

Consultar el manual de administración para conocer el procedimiento completo.

---

## 10. Inteligencia artificial (opcional)

HRM Open permite integrar Ollama para determinadas funciones de inteligencia artificial.

Ollama no es obligatorio para el funcionamiento general del sistema y debe instalarse y configurarse por separado.

Si el servicio no está disponible, la aplicación conserva las funciones básicas de extracción de texto de documentos, aunque no podrá completar el procesamiento inteligente de CV.

---

## 11. Seguridad y recomendaciones

Para mantener una instalación segura:

- Mantener Ubuntu y Docker actualizados.
- No compartir el archivo `.env`.
- Utilizar contraseñas seguras.
- Restringir el acceso administrativo al servidor.
- No exponer PostgreSQL directamente a Internet.
- No publicar claves privadas ni certificados.
- Realizar respaldos periódicos.
- Conservar copias de seguridad fuera del servidor.
- No eliminar los volúmenes Docker durante las actualizaciones.

---

## 12. Documentación complementaria

Para profundizar en los procedimientos de instalación y administración, consultar:

- `docs/linux/INSTALACION_LINUX.md`
- `docs/linux/ADMINISTRACION_LINUX.md`
- `docs/linux/RESPALDOS_LINUX.md`

## 13. Estado de validación

El paquete Linux se encuentra preparado para revisión técnica.

Antes de considerarlo apto para producción, deben completarse pruebas integrales en Ubuntu Server que incluyan:

- Instalación limpia.
- Acceso HTTPS desde equipos clientes.
- Configuración de certificados en red interna.
- Obtención y renovación de certificados en VPS.
- Creación y acceso de usuarios.
- Carga y descarga de documentos.
- Persistencia de datos después de reiniciar.
- Respaldo y restauración.
- Actualización y desinstalación.

Hasta completar esas pruebas, esta distribución debe considerarse una versión preparada para revisión técnica y no una instalación Linux certificada.

---

**HRM Open – Sistema modular de Gestión de Recursos Humanos**

Repositorio: https://github.com/hmenta/HRM_open
