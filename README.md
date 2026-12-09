# Recursos Humanos · módulo del Portal de Servicio

Legajos del personal con todo lo que cuelga de cada uno (familia, formación, documentos, recibos de sueldo, novedades de asistencia,
licencias, viáticos, casos, historial de puestos y de ingresos), **migración completa del RRHH anterior** (SQL Server Sql04) e
importación de datos desde CSV.
Es una aplicación Django aparte (con su propio inicio de sesión) que el Portal publica como
**http://portal.cronon.local/rrhh/** y enlaza desde la tarjeta «Recursos Humanos» de su inicio.

Parte del proyecto HRM_open que armó RRHH (licencia AGPL-3.0, ver `LICENSE`). Uso interno: no hay obligación de publicar el
código, pero si el sistema se ofreciera por red a personas ajenas a la empresa habría que darles acceso al código fuente.

## Qué se agregó y qué se corrigió respecto del original

**Nuevo (2026-11-12: migración del sistema anterior)**
- **Una persona = un legajo**: DNI, CUIL, correo y nº de legajo son únicos. Si alguien vuelve a la empresa se usa **Registrar reingreso**
  (ficha → Historial de ingresos; pide `change_employee`): el ingreso que terminó pasa a `EmploymentPeriod` con su nº de legajo, fechas,
  motivo y puesto, y el legajo se reactiva. Los nº de legajo viejos siguen encontrando a la persona (buscador, importación CSV).
- **Ficha por secciones**: Resumen, Familia, Formación, Documentación (por tipo), Recibos de sueldo (por año), Asistencia (novedades por
  año y tipo, con comprobantes), Licencias, Viáticos, Casos, Puestos, Historial de ingresos, Datos reservados y Sistema anterior
  (`legacy_data`: lo que traía el sistema viejo sin campo propio). Pantallas generales de **Novedades** (filtros y CSV) y **Viáticos**.
- **Permisos nuevos**: `employees.view_sensitive` («Puede ver sueldo, banco y salud») y `employees.view_payslips` («Puede ver recibos de
  sueldo»; también protege los archivos de `legajos/<nro>/recibos/` en `/media/`). Sin ellos esos datos ni llegan al navegador.
- **Archivos ordenados por legajo**: `media/legajos/<nro>/` con `foto`, `documentos/`, `recibos/<año>/`, `novedades/<año>/` y `licencias/`
  (también lo que se sube desde las pantallas).
- **Importar datos** (Legajos y Certificados de ausencia): subir CSV → asignar columnas → revisar (simulación) → importar → resultado.
- Diseño al estilo de cronon.com.ar (azul marino, Montserrat, menú flotante, botones en píldora), igual que el Portal. Sin dependencias
  externas: ya no se carga Bootstrap desde internet; fuentes, CSS y logo van incluidos.
- Buscador con filtro por estado y paginación; ficha del legajo con sus últimas ausencias.
- Imagen Docker lista para el servidor (gunicorn), pruebas automáticas (`python manage.py test employees`, 34 pruebas).

**Errores corregidos**
- La lista de legajos mostraba vacío el departamento y nunca el motivo de baja (usaba campos que ya no existen). Ahora muestra área, sector y motivo.
- `/media/` (fotos, documentos, certificados) era público sin iniciar sesión y dejaba de funcionar con DEBUG apagado. Ahora lo entrega una vista
  que exige sesión.
- Se podía subir cualquier archivo (por ejemplo `.html` con scripts) como documento. Ahora solo PDF, JPG y PNG, de hasta 10 MB y con contenido real.
- Al cargar un certificado, si fallaba un adjunto el certificado quedaba guardado igual (y se duplicaba al reintentar). Ahora se guarda todo o nada.
- Se aceptaban certificados con fecha de fin anterior al inicio y legajos con egreso anterior al ingreso.
- La columna «Legajo» de los certificados mostraba el número interno de la base en vez del legajo.
- DNI con y sin puntos (`30.111.222` / `30111222`) se trataban como personas distintas: ahora se guardan solo los números.
- Rutas duplicadas (`admin`, `login`) y aviso `urls.W005`; configuración con `DEBUG=True` y clave de ejemplo por defecto: ahora arranca en modo
  producción y se niega a iniciar sin `SECRET_KEY` propia.
- Sin límite de intentos de clave: ahora se bloquea un rato (5 intentos fallidos por usuario e IP). También rige para `/admin/`.
- El servidor era el de desarrollo (`runserver`): ahora corre con gunicorn y como usuario sin privilegios.

## Probarlo en la PC
```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env        (descomentar la parte «En una PC de desarrollo»: DEBUG=True, URL_PREFIX vacío)
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```
Abrir http://127.0.0.1:8000. Pruebas: `python manage.py test employees`.
En `ejemplos/` hay dos CSV de prueba (`legajos_ejemplo.csv`, `ausencias_ejemplo.csv`): traen a propósito algunas filas con errores para ver cómo
se marcan en la revisión.

## Importar datos (migrar el sistema anterior)
Entrar a **Importar datos** (solo con permiso para dar de alta legajos; el superusuario siempre lo tiene).

1. **Subir.** Elegir el tipo (legajos o certificados) y el CSV. Se detecta solo el separador (`;`, `,`, tabulación) y la codificación
   (UTF-8 o Windows-1252, la que usa Excel). Un `.xlsx` se rechaza con la indicación de cómo guardarlo como CSV. Hasta 8 MB y 20 000 filas.
2. **Asignar columnas.** Se relacionan solas por el nombre (`Mail`, `Cargo`, `Fecha Ingreso`, `Apellido y Nombre`, `Nº Legajo`...); se corrige a mano
   lo que no se reconozca. Opciones: actualizar los legajos que ya existen, crear áreas/sectores/obras sociales/convenios/motivos que falten,
   crear un correo provisorio si falta (`sin-correo-1025@cronon.invalid`) y no importar nada si hay errores.
3. **Revisar.** Simulación completa: cuántas filas se crean, se actualizan (con el antes y el después), se saltean o tienen errores, y qué
   catálogos se crearían. **No se guarda nada** hasta apretar «Importar». Las filas con error se descargan en un CSV con el motivo para corregirlas.
4. **Resultado.** Resumen y registro (quién, cuándo, qué archivo). El contenido del CSV se borra de la base; solo se conservan las filas con error.

Reglas: la persona se reconoce por **legajo (también uno de un ingreso anterior), DNI, CUIL o correo** (por eso se puede volver a subir el
mismo archivo sin duplicar). Un legajo nuevo con el DNI de alguien que ya está se rechaza: el reingreso se registra desde la ficha.
El correo y el puesto son opcionales. Un dato vacío en el CSV
nunca borra un dato cargado. Las fechas se leen día/mes/año. El DNI se guarda solo con números. Las ausencias se vinculan al legajo/DNI/correo y los
motivos se reconocen (enfermedad, familiar, estudio, mudanza; el resto queda como «Otro motivo» con el texto original en observaciones).
**Importar primero los legajos y después las ausencias.** Los archivos adjuntos (fotos, certificados escaneados) no se migran por CSV.

**Novedades de asistencia (marcas):** tercer tipo de importación, con el formato `Empleado / Persona; Legajo; Fecha; Novedad a Informar (Marcas); Tiempo (hh:mm)` (plantilla y `ejemplos/novedades_ejemplo.csv`). La persona se reconoce por legajo/DNI/correo y, si faltan, por nombre único. La novedad se busca por nombre o código en los tipos de novedad (opción de crear los que falten); «Entrada»/«Salida» solo cargan la hora de la marca y se juntan en el mismo día; el tiempo es hora de entrada (llegada tarde), de salida (retiro antes de hora) o horas (hh:mm) en el resto. Una por persona y día: si el día ya tiene otro tipo, error salvo que se active «Reemplazar». Es idempotente. Código: `planear_novedades` en `employees/importer.py`; pruebas en `tests_novedades_import.py`.

## Migración del RRHH anterior (SQL Server `Sql04.cronon.local`: `bd_RRHH`, `bd_SyeGral`, `ar_acceso`)
Tres pasos en la PC y uno en el servidor. Ninguno modifica el sistema viejo (el usuario `ReadRRHH` es de SQL Server y solo lee).
1. **Exportar** (PC, ~30 min, 14 GB): `python deploy\exportar_legado.py <carpeta>\legado --credenciales <archivo.ini fuera del proyecto>`.
   Deja `legado.sqlite3` (todas las tablas), los archivos que estaban guardados en la base, un CSV por tabla y `manifiesto.json`
   (cantidades verificadas contra el origen). No exporta las claves del programa viejo. Necesita `pyodbc`.
2. **Pasar los TIFF a PDF** (PC, ~3 min): `python deploy\preparar_legado.py <carpeta>\legado --salida <carpeta>\convertidos`
   (img2pdf, sin pérdida; 4 754 TIFF escaneados → PDF que se ven en el navegador). Necesita `img2pdf`; no hace falta en el contenedor.
3. **Ensayo local**: `DATA_DIR` a una carpeta vacía, `manage.py migrate` y
   `manage.py importar_sistema_anterior <legado> --convertidos <convertidos> [--simular] [--sin-archivos]`. Muestra por tabla de origen
   cuántas filas se crearon, actualizaron, volcaron o saltearon (con el motivo) y guarda el informe en `DATA_DIR/informes/`.
4. **Servidor**: copiar `legado/` y `convertidos/` a `/opt/crononia/rrhh/data/` (mismo disco que `media/`, así el importador usa
   hard-links y no duplica 12 GB), `chown -R 10001:10001` (el usuario del contenedor), y
   `docker exec portal-rrhh python manage.py importar_sistema_anterior /data/legado --convertidos /data/convertidos` (primero con `--simular`).
   Después se pueden borrar `data/legado` y `data/convertidos`.

Qué hace el importador (`employees/legado/`): un legajo por persona (los 3 reingresos del sistema viejo —legajos 112/297, 315/370,
318/320— quedan en el legajo más reciente con el anterior en el historial de ingresos); datos de `bd_SyeGral` (nombre, documento, domicilio,
correo, teléfonos, foto) y de `bd_RRHH` (laborales, reservados, familia, idiomas, títulos, certificaciones, puestos, casos, documentos,
recibos con el período deducido del nombre, 59 tipos de novedad, 22 848 novedades, comprobantes, licencias, viáticos). Lo que no tiene campo
propio queda en `legacy_data`. Es idempotente (una segunda corrida no crea ni cambia nada) pero **pisa** lo que se haya editado a mano en
los campos importados: se corre una vez, al pasar al sistema nuevo. Ensayo del 2026-11-12: 314 personas (95 activas), 5 373 documentos,
5 707 recibos, 22 848 novedades, 3 387 comprobantes, 14 763 archivos (12 GB) en 20 s; todas las tablas cuadran con el origen.

**Hecho en el servidor el 2026-11-12** (exportación de las 15:42): copia de la base antes de actualizar
(`rrhh-backups/db.sqlite3.20261112-170950`) y antes de importar (`…-172713-antes-de-importar`); importación en 8 s con 14 763 hard-links;
mismas cifras que el ensayo, verificadas en el servidor. La exportación cruda sin archivos (`legado.sqlite3`, CSV, manifiesto, mapa de
conversiones; 12 MB, solo root) quedó en `/opt/crononia/rrhh-backups/legado-20261112/`; `data/legado` y `data/convertidos` se borraron.
El script del paso 4 es `deploy/remote-importar-legado.sh` (sin argumentos simula; `--de-verdad` hace copia de la base e importa).

## Certificados y novedades (2026-11-13)
Un **certificado de ausencia** (persona + tipo de licencia + período + archivos) genera una novedad por cada **día hábil** (lunes a viernes) en el
legajo y la mantiene al día: al editar el período o el tipo las novedades se corrigen, al borrarlo se van las que generó (las del sistema anterior
quedan, sin certificado). La pestaña **Asistencia** del legajo muestra los certificados y los días de ausencia seguidos agrupados por período
(«Agrupada» / «Día por día»), con los archivos del certificado.
- **Tipos de novedad** (`LeaveType`): `certificate_reason` marca las licencias con certificado; `marks_absence/late/early` qué marca cada tipo
  (se completaron según el uso en el sistema anterior, migración 0019; se editan desde el administrador). Cita Médica, Trámites y Llegada
  Tarde **no** son licencias: se cargan como novedades sueltas.
- **Choques**: si un día del período ya tiene otra novedad u otro certificado, no se pisa salvo que se tilde «Reemplazar». Una novedad vieja del
  mismo tipo se toma (se enlaza, conserva sus marcas). La persona de un certificado cargado no se cambia (borrar y cargar de nuevo).
- **Carga rápida** (`/novedades/cargar/`): planilla de filas (persona por legajo/nombre/DNI, tipo, desde, hasta, comentario, comprobantes; arrastrar
  el escaneo; «Pegar desde Excel»; Enter pasa a la fila de abajo con el mismo tipo y fecha; Ctrl+Enter guarda). Cada fila se envía sola
  (`/novedades/cargar/fila/`): las correctas quedan guardadas, las demás muestran el motivo y, si es un choque, «Reemplazar». Repetir una fila no duplica.
  Un número suelto en «Persona» solo vale si es exacto (49 no cae en el legajo 1049).
- **Historial**: `python manage.py armar_certificados [--de-verdad]` (script `deploy/remote-armar-certificados.sh`) agrupa las novedades de licencia
  del sistema anterior que tenían comprobante y arma el certificado con **los mismos archivos** (no se duplican en disco). Se puede repetir.
  **Hecho en el servidor el 2026-11-13**: 1 484 certificados con 2 197 archivos y 2 286 novedades enlazadas; los 1 032 períodos sin comprobante y
  los 3 certificados de `LegLicencias` quedaron como estaban; las 22 848 novedades y 3 387 comprobantes no cambiaron (misma huella antes y después).
  Copias de la base: `rrhh-backups/db.sqlite3.20261113-121456` (antes de actualizar) y `…-121537-antes-de-certificados`.
- Revisión independiente (subagente Opus) antes de desplegar: corrigió persona cambiada al editar, legajos mal tipeados, «reemplazar» que borraba
  historial, ediciones que pisaban marcas viejas, tipos sin configurar y errores por cargas simultáneas.
Pruebas nuevas: `employees/tests_certificados.py` (61).

## Buscador de legajos y exportación a Excel (2026-11-13)
- **Búsqueda que ignora tildes y mayúsculas** (`employees/busqueda.py`): «martin» encuentra a Martín, Martin y MARTIN; «munoz» a Muñoz; «Pérez, Ana»
  se entiende (las comas no molestan). SQLite solo ignora mayúsculas ASCII, así que se registra una función `SIN_TILDES` en cada conexión y la
  transformación `__sin_tildes` de Django (`first_name__sin_tildes__contains=...`); el texto buscado pasa por la misma función. Vale para todos los
  buscadores que usan `_q_persona` (legajos, novedades, certificados, viáticos). Con otra base de datos (PostgreSQL) solo ignora mayúsculas.
  El **orden por apellido** también ignora tildes («Álvarez» ya no queda después de «Zárate»).
- **Filtrado en vivo**: la lista de legajos se actualiza mientras se escribe (250 ms de espera) y al cambiar Estado u Orden, sin recargar. La pantalla pide
  la misma dirección con `?parcial=1` y recibe solo la tabla (`templates/employees/_resultados.html`); la barra de direcciones se actualiza, y si algo falla
  (sesión vencida, red) hace la búsqueda de siempre. Sin JavaScript sigue andando el botón «Buscar». Código: `static/rrhh/js/pantallas.js` (`data-vivo`).
- **Exportar a Excel** (`employees/exportar.py`, botón en la lista, `/employees/exportar/`): un `.xlsx` con una hoja por tabla: Legajos (todos los
  campos), Historial de ingresos, Historial de puestos, Grupo familiar, Títulos, Certificaciones, Idiomas, Ausencias, Novedades, Casos, Anotaciones de
  casos, Viáticos, Documentos (índice con la ruta de cada archivo) y Recibos (índice), más una hoja «Exportación» con fecha, usuario, filtros y cantidades.
  Trae **lo que se está viendo** (misma búsqueda, estado y orden; sin filtros, todo). Las columnas «Nº de legajo», «DNI», «Fecha de ingreso»... usan los
  mismos títulos que el importador CSV, para poder volver a cargarlas. Las fechas salen como fechas de Excel y legajo/DNI/CUIL como texto. Los textos
  que empiezan con `=` no se vuelven fórmulas. **No incluye los archivos** (documentos, recibos, fotos, comprobantes): se respaldan copiando `data/media/`;
  y el respaldo completo de la base sigue siendo la copia de `db.sqlite3`.
- **Permiso nuevo** `employees.export_data` («Puede exportar datos a Excel», migración 0020): sin él no se ve el botón y la dirección da 403 (el superusuario
  siempre puede). Los datos reservados (sueldo, banco, salud, beneficiario, «a cargo en la prepaga») salen solo con `view_sensitive`, y la hoja Recibos solo
  con `view_payslips`. Cada exportación queda en el log del contenedor (`docker logs portal-rrhh`: usuario, cantidad y filtro).
- Mide: 320 legajos + 23 000 novedades → 6 s y 0,9 MB (límite del servidor: 90 s). Nueva dependencia: `openpyxl` (la imagen se reconstruye al actualizar).
Pruebas nuevas: `employees/tests_busqueda.py` (31).

## Reclutamiento (2026-11-17)

Módulo que programó el equipo de RRHH (app `recruitment` + `cv_agent`), integrado con el estilo Cronon. Pantallas en `/recruitment/`
(en el servidor: `/rrhh/recruitment/`): tablero de selección (arrastrar y soltar), búsquedas, postulantes con historial de etapas
y portal público de postulación (`/recruitment/portal/apply/`, sin login: el único acceso sin sesión de todo el sistema).
Lo que se cambió respecto de lo entregado: permisos por Django (ver abajo) en lugar de grupos con nombre; el tablero llamaba a una
URL que no existía y no respetaba el prefijo `/rrhh/`; los CV solo se entregan a quien tiene acceso (`media_view`); el CV se valida
por contenido y no solo por extensión; se quitó `views_alternativo.py` (código duplicado); plantillas con el `base.html` propio
(sin Bootstrap por CDN). El lector de CV por IA se programó el 2026-12-09 (ver abajo).

**Permisos** (se asignan en `/rrhh/admin/` a cada usuario): superusuario = administrador; «recruitment | postulante | Can add» = reclutador
(crea, carga y mueve); «Can view» = solo lectura. Sin ninguno, el usuario no ve Reclutamiento ni el menú. Eliminar postulantes pide además «recruitment | postulante | Can delete». Pruebas: `python manage.py test recruitment`.

## Mezcla con la rama main de HRM_open (2026-12-09)
El equipo de RRHH siguió desarrollando en https://github.com/hmenta/HRM_open (rama `main`). Su código **no se copió**: sus migraciones
chocan con las nuestras y tenía fallas graves. Entre ellas:
- `/media/` público;
- adjuntos sin validar;
- un admin que podía tomar la cuenta de un superusuario;
- clave SMTP guardada en la base;
- XSS en el portal;
- emparejador de recibos que asignaba a otra persona.

Se reimplementaron sus ideas sobre nuestra base, con agentes Sonnet, revisión propia y una auditoría final independiente (Fable). Esa
auditoría no encontró nada crítico; los hallazgos medios y bajos quedaron corregidos y con pruebas. Respaldo previo del código:
`Archivos Cronon/rrhh-web-respaldo-20261209-antes-de-mezclar.tgz`.

**Reclutamiento**
- Búsquedas con fecha de inicio y de cierre, y cantidad de vacantes. Avisa cuando se cubrió el cupo y cuando la búsqueda está vencida.
- El listado de búsquedas tiene buscador, filtro por estado, orden y páginas.
- Notas por etapa en cada postulación.
- Eliminar postulante, con el permiso `delete_candidate`. Reemplazar el CV desde la ficha.
- Portal público:
  - `PORTAL_ENABLED` lo apaga con 404;
  - muestra solo búsquedas abiertas y vigentes, sin el cliente;
  - tiene un campo trampa contra bots y `noindex`;
  - no llama a la IA.
- Migración `recruitment 0004`.

**Lector de CV por IA** (`cv_agent/parser.py`)
- Usa Ollama local por `/api/chat`, sin proxy y sin seguir redirecciones.
- Lee PDF (hasta 15 páginas) y DOCX, y rechaza los DOCX armados para expandirse sin fin.
- Trata el texto del CV como dato no confiable y valida la salida del modelo.
- Nunca informa un éxito falso.
- **Apagado** por defecto. Se configura con `CV_AGENT_ENABLED`, `OLLAMA_BASE_URL`, `OLLAMA_CV_MODEL`, `OLLAMA_API_KEY` (si va por
  Open WebUI) y `OLLAMA_TIMEOUT_SECONDS`.
- Antes de activarlo hay que confirmar desde el contenedor el acceso a crononia, el modelo, los tiempos de respuesta y si Ollama u
  Open WebUI guardan el historial. Después, probarlo con 10 a 20 CV reales.
- Botón «Leer CV con IA» en la ficha del postulante. Nuevas dependencias: `pypdf` y `python-docx`.

**Cargar recibos** (`/recibos/cargar/`, permisos `add_payslip` + `view_payslips`)
- Pasos: subir los PDF o un ZIP → revisar (no guarda nada) → confirmar → resultado.
- Formato del estudio contable: `Noviembre_2026_1_Legajo_23_Empleado-Empleador.PDF`. Se toma el **legajo**, incluidos los números
  de ingresos anteriores. El número de recibo y el año no cuentan.
- Si el mes y año del nombre no coinciden con los de la carga, ese archivo queda con error.
- Aguinaldo (`Diciembre_2025_Aguinaldo_1_Legajo_23_…`): con la etiqueta vacía se usa «Aguinaldo 2do semestre 2025», para que no
  choque con «Sueldo diciembre 2025». Un aguinaldo mezclado en una carga de sueldo (o al revés) queda con error.
- También reconoce DNI (7-8 dígitos) y CUIL (11 dígitos), siempre exactos. Sin coincidencia, o si coinciden varias personas, se
  asigna a mano; dos archivos de la misma persona quedan como duplicados.
- «Reemplazar» viene desmarcado y nunca pisa un recibo de la misma etiqueta de otro período.
- Todo o nada al aplicar. El archivo reemplazado se borra después de confirmar. Los temporales van a `DATA_DIR/subidas/recibos/`,
  fuera de `/media/`.
- Límites: `RECIBOS_MAX_MB` (10 por PDF) y `RECIBOS_ZIP_MAX_MB` (40). El ZIP real de un mes pesa unos 19 MB.
- **nginx**: `deploy/remote-nginx-rrhh-recibos.sh` abre 48 MB solo para `/rrhh/recibos/cargar/subir/`; el resto de `/rrhh/` sigue
  en 12 MB.
- Migración `employees 0022`.

**Feriados** (`Holiday`, migración `employees 0023`)
- Se cargan desde el admin o con `manage.py cargar_feriados <csv> [--simular]` (`fecha;nombre`). Ejemplo en
  `ejemplos/feriados_ejemplo.csv`: es solo de ejemplo, RRHH carga el calendario oficial.
- Un certificado nuevo o editado no genera novedad en un feriado activo.
- Cargar feriados **no cambia** los certificados ni las novedades que ya existen (hay pruebas de no regresión).
- Si todos los días de una novedad son feriados, se avisa y no se carga.

**Familiares** editables en el formulario del legajo, en la misma transacción que el legajo. «A cargo en la prepaga» solo se ve y
se guarda con `view_sensitive`.

**Perfiles de permisos** (grupos creados en `migrate` por `core/perfiles.py`; `manage.py asegurar_perfiles [--exacto]` los
re-sincroniza). No tocan a ningún usuario.
- «RRHH · Administración»: todo employees, recruitment y core.
- «RRHH · Operación»: legajos, novedades, certificados, viáticos, importar y reportes. Sin sueldos, recibos, exportar ni borrar.
- «RRHH · Reclutamiento»: ver, cargar y modificar en recruitment.
- «RRHH · Consulta»: solo `view_*`.

Por decisión de RRHH (2026-12-09), las pantallas de legajos, familiares y certificados siguen pidiendo solo iniciar sesión.
Los perfiles restringen recibos, datos reservados, exportación, reportes, importación, reclutamiento y el admin, pero no la edición de
legajos.

**Admin de usuarios endurecido** (`accounts/admin.py`). Quien no es superusuario:
- no ve ni toca a un superusuario, ni a quien tenga permisos que él no tiene (le cambiaría la clave y entraría con esa cuenta);
- no se asigna permisos ni grupos;
- da solo los permisos que tiene;
- no borra grupos con permisos ajenos.

Nadie puede desactivar ni borrar al último superusuario activo.

**Reportes** (`/reportes/`, permiso `core.view_reports`, migración `core 0002`)
- Dotación por área y sector, ingresos y egresos, y rotación (fórmula en pantalla).
- Ausentismo contra días hábiles menos feriados, y llegadas tarde.
- Embudo de selección y búsquedas abiertas.
- Gráficos sin JavaScript externo y descarga en Excel.

**Lo que se dejó afuera a propósito**
- La clave SMTP en la base: si llega el correo, va por variables `EMAIL_*`.
- Su API de recibos, sus roles por grupos con permisos cableados, el layout con CDN y la instalación portable de Windows.

**Pendiente**
- Correo (relay de Microsoft 365) y, con eso, recuperación de clave y avisos.
- «Mis recibos» para empleados.
- Un CV nuevo que llega por el portal con un email ya registrado hoy no se guarda (no se pisa el perfil existente).

## Instalación en el DL360 (Docker, en `/opt/crononia/rrhh`)
Es un contenedor aparte (`portal-rrhh`, puerto 8001 solo en 127.0.0.1) con su propio compose; no toca el portal, ni los servicios de la IA.
1. Desde la PC: empaquetar (sin `_local_demo`, `data`, `.env`, `staticfiles`, `venv`) y copiar a `/tmp/rrhh-deploy.tgz`.
2. `deploy/remote-install-rrhh.sh` en el servidor: copia de seguridad si ya había una versión, descomprime, crea `.env` la primera vez (con clave secreta
   generada), construye y arranca, y espera a que responda.
3. `deploy/remote-nginx-rrhh.sh`: agrega **un** bloque `location /rrhh/` al vhost del portal (copia previa, `nginx -t` y recarga graciosa; si la
   prueba falla, deja todo como estaba).
4. Crear el primer usuario administrador (lo hace una persona con su contraseña): `docker exec -it portal-rrhh python manage.py createsuperuser`.
   Después, desde `/rrhh/admin/`, crear los usuarios de RRHH y darles el permiso «Can add legajo» para que puedan importar.
5. Verificar `http://portal.cronon.local/rrhh/` y que `crononia.cronon.local` y el portal siguen respondiendo.

Datos: `/opt/crononia/rrhh/data/` (`db.sqlite3` y `media/`). Backup de la base: `docker exec portal-rrhh python -c "import sqlite3;
s=sqlite3.connect('/data/db.sqlite3');d=sqlite3.connect('/data/copia.sqlite3');s.backup(d)"` y copiar `data/media/` aparte. Logs: `docker logs portal-rrhh`.
Actualizar: repetir los pasos 1 y 2 (conserva `data/` y `.env`; las migraciones corren al arrancar).

Variables del `.env`: ver `.env.example`. El portal enlaza con `RRHH_URL` (por defecto `/rrhh/`).

## Seguridad: lo que hay y lo que falta
- Todo el contenido exige iniciar sesión; las cuentas las crea un administrador (no hay registro público). Quien tiene cuenta ve todos los legajos.
- Sesión de 10 minutos de inactividad, cookies propias (`rrhh_*`) acotadas a `/rrhh`, cabeceras `nosniff`/`X-Frame-Options`, CSRF activo, archivos subidos validados.
- **Falta HTTPS**: hoy el portal va por HTTP dentro de la red. Con datos personales conviene un certificado interno; al tenerlo, poner `COOKIES_SEGURAS=True`.
- El puerto 3000 del portal sigue abierto en la red; el de RRHH (8001) solo escucha en el propio servidor.

## Carpetas
`hrm_open/` configuración · `employees/` legajos, ausencias, `importer.py` (lectura, reglas y aplicación) e `import_views.py` (pantallas) ·
`employees/legado/` + `management/commands/importar_sistema_anterior.py` migración del sistema anterior ·
`accounts/` ingreso · `templates/` y `static/rrhh/` pantallas, CSS y logo · `deploy/` scripts del servidor y de la migración
(`exportar_legado.py`, `preparar_legado.py`) · `ejemplos/` CSV de prueba. Pruebas: `employees/tests.py`, `tests_pantallas.py`, `tests_legado.py`,
`tests_certificados.py`, `tests_busqueda.py`, `tests_recibos_carga.py`, `tests_feriados_familia.py`, más `recruitment/tests.py`,
`core/tests.py`, `accounts/tests.py` y `cv_agent/tests.py` (481 en total: `python manage.py test`). `core/` reportes y perfiles ·
`accounts/admin.py` admin de usuarios · `cv_agent/` lector de CV.
