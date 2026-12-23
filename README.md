# Chronon RH · Recursos Humanos

Sistema web de Recursos Humanos hecho con Django. Basado en el proyecto HRM_open (licencia AGPL-3.0, ver `LICENSE`).

Reúne en un solo lugar el legajo de cada persona y todo lo que depende de él:

- **Legajos**: datos personales y laborales, familia, formación, idiomas, documentación, puesto (elegido del módulo Puestos, con su fecha y registro de cambios), historial de ingresos
  (reingresos), datos reservados (sueldo, banco, salud) y lo que traía el sistema anterior sin campo propio.
- **Asistencia**: novedades diarias (tipo, motivo, comentario, marcas de entrada y salida, comprobantes), certificados de ausencia
  que generan una novedad por día hábil, feriados y una carga rápida tipo planilla. Todo se ve en un solo listado, «Novedades y certificados».
- **Recibos de sueldo**: carga masiva de los PDF del estudio contable (o un ZIP) con asignación automática por legajo.
- **Reclutamiento**: búsquedas, postulantes, tablero por etapas y un portal público de postulación.
- **Reportes**: dotación, ingresos y egresos, rotación, ausentismo, llegadas tarde y embudo de selección.
- **Importar y exportar**: legajos, ausencias y novedades desde CSV o Excel (con revisión antes de guardar) y exportación a Excel.

## Cómo está organizado el código

| Carpeta | Qué hay |
|---|---|
| `hrm_open/` | Configuración de Django (`settings.py`), direcciones principales y arranque WSGI. |
| `employees/` | Legajos, asistencia, certificados, recibos, importación (`importer.py`, `import_views.py`), exportación y búsqueda. |
| `employees/legado/` | Migración del sistema de RRHH anterior (comando `importar_sistema_anterior`). |
| `recruitment/` | Reclutamiento: búsquedas, postulantes, tablero y portal público. |
| `cv_agent/` | Lector de CV con IA (Ollama local). Apagado por defecto. |
| `core/` | Reportes y perfiles de permisos. |
| `accounts/` | Inicio de sesión, freno de intentos fallidos y administración de usuarios. |
| `templates/`, `static/rrhh/` | Pantallas, estilos, tipografías y scripts (sin dependencias externas por internet). |
| `deploy/` | Herramientas para exportar el sistema anterior (`exportar_legado.py`, `preparar_legado.py`). |
| `ejemplos/` | Archivos CSV de ejemplo para probar la importación (datos inventados). |

## Probarlo en una PC

```
python -m venv venv
venv\Scripts\activate                 (en Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env                (descomentar la parte «En una PC de desarrollo»)
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

Abrir http://127.0.0.1:8000. Sin más configuración la base es SQLite (`db.sqlite3`) y los archivos subidos van a `media/`,
dentro de `DATA_DIR`.

**Pruebas:** `python manage.py test` (más de 600 pruebas; pasan igual con SQLite y con PostgreSQL:
`DATABASE_URL=postgres://... python manage.py test`, con un usuario que pueda crear bases). `employees/tests_js/carga_pegar.js` prueba el pegado desde Excel de la
carga rápida con Node, si está instalado.

## Instalación con Docker

`Dockerfile` arma una imagen con gunicorn que corre sin permisos de administrador. Al arrancar aplica las migraciones
(`entrypoint.sh`). `docker-compose.yml` la levanta con un volumen `./data` para la base y los archivos.

1. Copiar `.env.example` a `.env` y completarlo: como mínimo `SECRET_KEY` (larga y única) y `ALLOWED_HOSTS`.
2. `docker compose up -d --build`
3. Crear el primer administrador: `docker exec -it portal-rrhh python manage.py createsuperuser`.

El sistema se niega a arrancar con `DEBUG` apagado si falta la clave secreta, si es la del ejemplo o si `ALLOWED_HOSTS` es `*`.
Para publicarlo debajo de una ruta (por ejemplo `/rrhh/`) se usa `URL_PREFIX`. Todas las variables están explicadas en `.env.example`.

**Respaldo:** la base (`data/db.sqlite3`, por ejemplo con la API de copia de SQLite) y la carpeta `data/media/`.

## Base de datos: SQLite o PostgreSQL

Por defecto usa **SQLite**. Para usar **PostgreSQL** (13 o más, base UTF8) alcanza con definir `DATABASE_URL`, por ejemplo
`DATABASE_URL=postgres://rrhh:CLAVE@servidor:5432/rrhh`. El sistema se comporta igual con las dos:

- La búsqueda que ignora tildes y mayúsculas usa la función `sin_tildes()`, que en PostgreSQL crea la migración `employees.0025`
  (el usuario de la base necesita poder crear funciones en el esquema `public`; el dueño de la base puede).
- Fechas vacías al final y lista de legajos (apellido, legajo) comparada byte a byte, en las dos bases (migración `employees.0026`).
  El resto de los listados (catálogos, desplegables, exportaciones) ordena **idéntico a SQLite solo si la base PostgreSQL se crea con la
  configuración regional `C.UTF-8` del proveedor builtin** (PostgreSQL 17: `initdb --encoding=UTF8 --locale-provider=builtin
  --builtin-locale=C.UTF-8`), que es lo recomendado. Con otra configuración regional esos listados ordenan alfabéticamente según el idioma.
- Al arrancar, `entrypoint.sh` espera a que PostgreSQL responda antes de migrar (`DB_ESPERA_INTENTOS`, `DB_ESPERA_PAUSA`).
- Se usa un solo proceso de gunicorn: el freno de intentos de clave vive en la memoria del proceso.

**Pasar los datos de SQLite a PostgreSQL**, con el sistema detenido:

1. Hacer una **copia** de `db.sqlite3` y migrarla con esta versión:
   `DATABASE_URL=sqlite:////ruta/copia.sqlite3 python manage.py migrate`.
2. Con `DATABASE_URL` apuntando a la base PostgreSQL nueva: `python manage.py migrate` y después
   `python manage.py migrar_a_postgres /ruta/copia.sqlite3`.

El comando revisa antes los datos (textos más largos que el máximo, caracteres nulos, fechas inválidas, referencias rotas,
repetidos) y no copia nada si encuentra un problema. Copia todo en una sola transacción conservando los identificadores, reinicia
las secuencias y compara fila por fila; si algo difiere, no guarda nada. Opciones: `--solo-revisar` (solo controla) y `--vaciar`
(si el destino ya tiene datos). No copia las sesiones (hay que volver a iniciar sesión) ni los archivos de `media/`, que se copian
aparte.

## Usuarios y permisos

Todo exige iniciar sesión, salvo el portal público de postulación. Las cuentas las crea un administrador desde `/admin/`.

- **Perfiles** (grupos que se crean solos al migrar; `manage.py asegurar_perfiles` los vuelve a sincronizar):
  - «RRHH · Administración»: todo.
  - «RRHH · Operación»: legajos, novedades, certificados, viáticos, importar y reportes; sin sueldos, recibos, exportar ni borrar.
  - «RRHH · Reclutamiento»: reclutamiento.
  - «RRHH · Consulta»: solo lectura.
- **Permisos especiales**: `employees.view_sensitive` (sueldo, banco y salud), `employees.view_payslips` (recibos de sueldo, también sus
  archivos) y `employees.export_data` (exportar a Excel). Sin ellos esos datos no llegan al navegador.
- Las pantallas de legajos, familiares y certificados piden solo iniciar sesión.
- El administrador de usuarios no deja que alguien sin superusuario tome una cuenta con más permisos que los suyos, ni desactivar al
  último superusuario.

## Importar datos

Pantalla **Importar datos** (permiso para dar de alta legajos). Tipos: legajos, certificados de ausencia y novedades de asistencia.

1. **Subir** un CSV (se detectan separador y codificación) o un Excel `.xlsx` (primera hoja visible).
2. **Asignar columnas**: se reconocen solas por el nombre; lo que falte se elige a mano.
3. **Revisar**: simulación completa, sin guardar nada. Muestra qué se crea, qué se actualiza (con el antes y el después) y qué tiene
   errores. Las filas con error se pueden descargar para corregirlas.
4. **Importar** y ver el resultado.

Reglas principales:
- La persona se reconoce por legajo (también uno de un ingreso anterior), DNI, CUIL o correo. Volver a subir el mismo archivo no
  duplica nada.
- Un dato vacío nunca borra uno cargado. Las fechas se leen día/mes/año.
- **Novedades**: columnas `Legajo; Tipo de novedad; Motivo; Desde; Hasta; Tiempo a justificar; Detalle del motivo; Comentario;
  Empleado / Persona`. Un período (Desde–Hasta) se abre en una novedad por día hábil, sin feriados. «Tiempo a justificar» se guarda
  como parte del comentario. Si el día ya tiene otra novedad hay error, salvo que se marque «Reemplazar».
- Desde Novedades se puede bajar la **plantilla Excel** (con listas desplegables de tipos y motivos) y **exportar a Excel** con
  exactamente las mismas columnas, para corregir y volver a importar.

## Migración del sistema de RRHH anterior

Para pasar los datos del sistema viejo (SQL Server), en tres pasos. Ninguno modifica el sistema viejo.

1. **Exportar** (en una PC con acceso al SQL Server): `python deploy/exportar_legado.py <carpeta>/legado --credenciales <archivo.ini>`.
   Deja una base `legado.sqlite3`, los archivos que estaban guardados en la base y un manifiesto con las cantidades verificadas.
2. **Convertir los TIFF escaneados a PDF**: `python deploy/preparar_legado.py <carpeta>/legado --salida <carpeta>/convertidos`.
3. **Importar**: `python manage.py importar_sistema_anterior <legado> --convertidos <convertidos>` (primero con `--simular`).
   Muestra por tabla de origen qué se creó, actualizó o salteó, y guarda el informe en `DATA_DIR/informes/`.

El importador arma un legajo por persona (los reingresos quedan en el historial de ingresos) y se corre una sola vez, al pasar al
sistema nuevo: si se repite pisa lo que se haya editado a mano en los campos importados.

## Lector de CV con IA

`cv_agent/` lee CV en PDF o DOCX con un modelo local de Ollama y completa la ficha del postulante. Está **apagado** por defecto
(`CV_AGENT_ENABLED`). Trata el texto del CV como dato no confiable y valida lo que devuelve el modelo.

## Seguridad

- Sesión de 10 minutos de inactividad, freno de intentos de clave fallidos, CSRF y cabeceras de seguridad.
- Los archivos subidos se validan por contenido (PDF, JPG, PNG) y se entregan solo a quien tiene permiso, sin caché en el navegador.
- El portal público de postulación tiene campo trampa contra bots y se puede apagar (`PORTAL_ENABLED`).
- Con HTTPS, poner `COOKIES_SEGURAS=True`.
