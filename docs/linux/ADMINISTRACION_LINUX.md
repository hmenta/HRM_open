# HRM Open - Administración en Linux

## 1. Objetivo

Este documento está dirigido a la persona responsable de mantener una instalación de HRM Open en Ubuntu Server.

Incluye operaciones habituales, actualización, supervisión y desinstalación.

## 2. Ubicación del proyecto

Los comandos de este documento se ejecutan desde el directorio raíz de HRM Open, donde se encuentran:

- `.env`
- `docker-compose.yml`
- `docker-compose.linux.yml`

Por ejemplo:

```bash
cd /opt/HRM_open
```

La ruta puede ser diferente según la instalación.

No compartir el archivo `.env`: contiene credenciales y secretos.

## 3. Comandos habituales

### Ver el estado de los servicios

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml ps
```

### Consultar los registros

Todos los servicios:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml logs -f
```

Solo Django:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml logs -f web
```

Solo PostgreSQL:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml logs -f db
```

Solo Caddy:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml logs -f caddy
```

Para salir de la visualización de registros, presionar `Ctrl+C`. Esto no detiene los servicios.

### Reiniciar servicios

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml restart
```

Reiniciar solamente Django:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml restart web
```

## 4. Actualizar HRM Open

El procedimiento tiene dos partes: obtener el código nuevo y reconstruir los servicios.

### Paso 1. Respaldar

Antes de actualizar, ejecutar:

```bash
./installer/linux/respaldar.sh
```

Comprobar que el respaldo terminó correctamente y conservarlo.

### Paso 2. Obtener la versión nueva

Si el proyecto se administra mediante Git, ingresar al repositorio y actualizar la rama o versión autorizada por el responsable del proyecto.

Ejemplo:

```bash
git status
git branch --show-current
git pull --ff-only origin feature/docker-postgresql
```

Si se trabaja con ramas específicas, utilizar la rama definida para esa instalación. No cambiar de rama ni sobrescribir modificaciones locales sin revisarlas.

Si la actualización se distribuye como paquete, obtener y desplegar el paquete siguiendo el procedimiento aprobado.

### Paso 3. Ejecutar el actualizador

Desde la raíz del proyecto:

```bash
./installer/linux/actualizar.sh
```

El script valida la configuración y ejecuta la reconstrucción y puesta en marcha de los servicios.

Al iniciar Django, el comando de arranque del contenedor aplica las migraciones pendientes y recopila los archivos estáticos.

### Paso 4. Verificar

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml ps
```

Consultar los registros si algún servicio no se encuentra operativo.

Realizar una prueba de acceso web y de las funciones principales.

**No eliminar los volúmenes durante una actualización.**

## 5. Gestión de usuarios

Para crear un usuario administrador:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py createsuperuser
```

La administración cotidiana de usuarios debe realizarse desde las funciones habilitadas en HRM Open o desde el panel administrativo de Django, según los permisos asignados.

No compartir cuentas administrativas.

## 6. Ejecutar comandos Django

Para abrir una consola Django:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py shell
```

Para comprobar la configuración:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py check
```

Para comprobar la configuración de la base de datos:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py check --database default
```

## 7. Variables de configuración

Las variables de producción se encuentran en `.env`.

Entre las principales:

| Variable | Uso |
|---|---|
| `POSTGRES_DB` | Nombre de la base de datos |
| `POSTGRES_USER` | Usuario de PostgreSQL |
| `POSTGRES_PASSWORD` | Contraseña de PostgreSQL |
| `SECRET_KEY` | Clave secreta de Django |
| `HRM_DOMAIN` | Nombre DNS utilizado para acceder |
| `CADDYFILE` | Modalidad de configuración de Caddy |
| `OLLAMA_BASE_URL` | Dirección del servicio Ollama, si se utiliza |
| `OLLAMA_CV_MODEL` | Modelo utilizado para análisis de CV |
| `PORTAL_ENABLED` | Habilitación del portal externo |

No editar variables sin comprender su efecto.

Si se modifica `.env`, validar y recrear los servicios para que reciban la nueva configuración:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml config --quiet

docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml up -d
```

No cambiar las credenciales de PostgreSQL en `.env` sin un procedimiento específico de cambio de contraseña en la base de datos. Cambiar solamente la variable no modifica automáticamente las credenciales almacenadas en PostgreSQL.

## 8. Ollama

Ollama es opcional y no forma parte de la instalación básica.

Si se utiliza, verificar que el contenedor web pueda alcanzar la dirección definida en `OLLAMA_BASE_URL`.

Si Ollama no está disponible, el análisis inteligente de CV puede fallar, pero el procesamiento conserva el texto extraído para la búsqueda textual.

La disponibilidad de Ollama no debe considerarse un requisito para que funcionen los módulos generales de HRM Open.

## 9. Persistencia y volúmenes

Los datos se conservan en volúmenes Docker del proyecto:

- `hrm_open_postgres_data`
- `hrm_open_media_data`
- `hrm_open_static_data`
- `hrm_open_caddy_data`
- `hrm_open_caddy_config`

No ejecutar `docker compose down -v` ni eliminar manualmente estos volúmenes.

Para listar los volúmenes:

```bash
docker volume ls
```

Para inspeccionar uno:

```bash
docker volume inspect hrm_open_postgres_data
```

La ubicación física de los datos depende de la configuración de Docker.

## 10. Desinstalar conservando los datos

Ejecutar:

```bash
./installer/linux/desinstalar.sh
```

El script solicita confirmación y retira los contenedores y la red del proyecto.

Conserva:

- Base de datos.
- Archivos multimedia.
- Archivos estáticos persistidos.
- Datos de Caddy.
- Archivo `.env`.

No ejecutar comandos de eliminación de volúmenes como parte de una desinstalación normal.

Para volver a iniciar los servicios después de una desinstalación, ejecutar:

```bash
./installer/linux/actualizar.sh
```

## 11. Seguridad y mantenimiento

Se recomienda:

- Mantener Ubuntu y Docker actualizados.
- Limitar el acceso SSH y administrativo.
- Restringir los puertos publicados.
- No exponer PostgreSQL a redes no confiables.
- Mantener `.env` con permisos privados.
- Respaldar regularmente y conservar copias externas.
- Verificar periódicamente que los respaldos puedan restaurarse.
- Supervisar espacio libre en disco.
- Revisar los registros ante errores.
- Probar las actualizaciones antes de aplicarlas en producción.

## 12. Estado de validación

Los scripts de administración fueron sometidos a comprobaciones de sintaxis Bash en el entorno de desarrollo.

Esto no equivale a una validación integral en Ubuntu Server. Antes de utilizar esta documentación como procedimiento de producción deben probarse instalación, actualización, reinicio, persistencia y desinstalación en un entorno Ubuntu controlado.
