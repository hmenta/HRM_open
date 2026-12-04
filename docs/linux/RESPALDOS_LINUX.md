# HRM Open - Respaldos y recuperación en Linux

## 1. Objetivo

Este documento define el procedimiento para respaldar y recuperar la información de HRM Open.

Los respaldos contemplan:

- Base de datos PostgreSQL.
- Archivos multimedia de la aplicación.
- Archivo `.env`, que contiene las credenciales y la configuración de producción.

Los respaldos deben conservarse en un lugar seguro, preferentemente fuera del servidor.

## 2. Qué información se respalda

El script `respaldar.sh` genera una carpeta identificada con fecha y hora.

Ejemplo:

```text
backups/
└── 20261204_103000/
    ├── postgresql.dump
    ├── media.tar.gz
    └── .env
```

| Archivo | Contenido |
|---|---|
| `postgresql.dump` | Base de datos PostgreSQL en formato custom |
| `media.tar.gz` | Archivos multimedia de HRM Open |
| `.env` | Credenciales y configuración de producción |

El archivo `.env` contiene información sensible. Debe protegerse igual que una contraseña administrativa.

### Información que no incluye el respaldo

El script no incluye:

- Volumen de datos y certificados de Caddy.
- Volumen de configuración de Caddy.
- Archivos estáticos generados por `collectstatic`.
- Código fuente de HRM Open.
- Configuración del sistema operativo y Docker.

Los archivos estáticos pueden regenerarse al iniciar la aplicación. El código debe conservarse mediante el repositorio o el paquete de instalación.

Si se recupera una instalación interna en otro servidor, puede ser necesario volver a distribuir el certificado raíz de Caddy a los equipos clientes. La autoridad certificadora anterior no está incluida en este respaldo.

En un VPS, Caddy podrá solicitar nuevamente los certificados públicos cuando se cumplan las condiciones de DNS y conectividad.

## 3. Crear un respaldo

Desde el directorio raíz del proyecto:

```bash
./installer/linux/respaldar.sh
```

El script:

1. Verifica Docker y el archivo `.env`.
2. Solicita confirmación.
3. Genera un respaldo de PostgreSQL.
4. Comprime los archivos multimedia.
5. Copia `.env` con permisos privados.
6. Comprueba la integridad básica de los archivos generados.

La carpeta de respaldo se crea por defecto dentro de `backups/`.

También se puede indicar otro destino:

```bash
BACKUP_DIR=/ruta/segura/respaldos ./installer/linux/respaldar.sh
```

La ruta debe ser accesible para el usuario que ejecuta el script.

## 4. Protección y conservación

Se recomienda:

- Mantener una copia en otro servidor o dispositivo.
- Cifrar los respaldos cuando se almacenen fuera de un entorno controlado.
- Limitar el acceso a los archivos.
- Establecer una política de retención.
- Verificar periódicamente que las copias puedan restaurarse.
- Conservar más de una versión de respaldo.

No guardar respaldos en repositorios públicos ni incorporarlos a GitHub.

Agregar esta regla al `.gitignore` del proyecto:

```gitignore
/backups/
```

El archivo `.env` debe seguir excluido del control de versiones.

## 5. Restaurar una instalación existente

La restauración reemplaza los datos actuales por los contenidos del respaldo seleccionado.

**Antes de comenzar:**

- Identificar la copia correcta.
- Verificar que existan `postgresql.dump`, `media.tar.gz` y `.env`.
- Copiar el respaldo a un lugar seguro.
- Confirmar que se desea reemplazar la información actual.
- Verificar que el respaldo corresponde a la versión y estructura de HRM Open que se va a utilizar.

Los comandos siguientes deben ejecutarse desde la raíz del proyecto.

### Paso 1. Definir la carpeta del respaldo

Ejemplo:

```bash
BACKUP_DIR="$PWD/backups/20261204_103000"
```

Verificar los archivos:

```bash
ls -lah "$BACKUP_DIR"
```

### Paso 2. Detener Django

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml stop web
```

Esto evita que la aplicación modifique información durante la recuperación.

### Paso 3. Restaurar PostgreSQL

El siguiente comando reemplaza los objetos existentes de la base de datos con los del respaldo:

```bash
cat "$BACKUP_DIR/postgresql.dump" | \
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec -T db sh -c \
  'pg_restore --clean --if-exists --no-owner --no-acl --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Si el comando informa errores, detener el procedimiento y revisar los registros. No continuar suponiendo que la restauración fue exitosa.

### Paso 4. Restaurar archivos multimedia

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  run --rm --no-deps --entrypoint sh web \
  -c 'tar -xzf - -C /app' < "$BACKUP_DIR/media.tar.gz"
```

Este comando extrae el contenido del respaldo en el volumen multimedia de la aplicación.

### Paso 5. Iniciar Django

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  up -d web
```

El arranque ejecuta las migraciones pendientes y recopila los archivos estáticos.

### Paso 6. Verificar

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml ps
```

Revisar los registros:

```bash
docker compose --env-file .env -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml logs --tail=100 web db
```

Finalmente, acceder a HRM Open y comprobar:

- Inicio de sesión.
- Consulta de registros.
- Visualización de documentos y fotografías.
- Funciones principales de los módulos.
- Acceso HTTPS.

## 6. Recuperar en un servidor nuevo

Para recuperar HRM Open en otro servidor:

1. Instalar Ubuntu y Docker siguiendo el manual de instalación.
2. Obtener la misma versión del código que corresponde al respaldo.
3. Copiar la carpeta del respaldo al nuevo servidor.
4. Detener los servicios si están activos.
5. Conservar una copia de cualquier `.env` existente.
6. Recuperar el `.env` del respaldo.
7. Restringir sus permisos.
8. Crear los contenedores y volúmenes necesarios.
9. Restaurar PostgreSQL y los archivos multimedia.
10. Configurar DNS, HTTPS y los certificados correspondientes.
11. Verificar el funcionamiento de la aplicación.

Para recuperar el archivo de entorno:

```bash
cp "$BACKUP_DIR/.env" .env
chmod 600 .env
```

El `.env` restaurado debe corresponder al respaldo de la base de datos. No cambiar las credenciales de PostgreSQL sin un procedimiento de migración específico.

Antes de iniciar una instalación nueva, verificar que los nombres de proyecto y volúmenes sean los esperados. La instalación utiliza el nombre de proyecto Docker `hrm_open` para conservar los nombres de volúmenes definidos.

La recuperación de una autoridad certificadora interna no está incluida. Si se reconstruye Caddy desde cero, obtener y distribuir el nuevo certificado raíz a los equipos clientes.

## 7. Recuperación ante fallas

Si una restauración falla:

- No borrar los volúmenes.
- No ejecutar `docker compose down -v`.
- Conservar los archivos originales del respaldo.
- Revisar los registros de PostgreSQL y Django.
- Verificar que el archivo `.env` corresponda a la base de datos.
- Consultar el espacio libre del servidor.
- No repetir una restauración destructiva sin identificar la causa.

Si se necesita volver al estado anterior, utilizar un respaldo previo de la instalación actual.

## 8. Frecuencia recomendada

La frecuencia depende del uso y de la importancia de los datos.

Como criterio inicial:

- Respaldo diario de PostgreSQL y multimedia.
- Copia externa periódica.
- Retención de varias versiones.
- Respaldo adicional antes de cada actualización.
- Prueba de restauración periódica en un entorno separado.

El responsable del sistema debe definir los horarios, la retención y los medios de almacenamiento.

## 9. Limitaciones y validación pendiente

Los procedimientos documentados deben probarse en Ubuntu Server antes de considerarse operativos para producción.

La validación debe incluir:

- Generación de respaldo con datos reales de prueba.
- Verificación del archivo PostgreSQL.
- Verificación del archivo multimedia.
- Restauración en una instalación separada.
- Comprobación de usuarios, registros y documentos.
- Recuperación en un servidor nuevo.
- Verificación de HTTPS después de la recuperación.

La existencia de archivos de respaldo no garantiza por sí sola que la recuperación sea exitosa. La prueba de restauración es indispensable.
