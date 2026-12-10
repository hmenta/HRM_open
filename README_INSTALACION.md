# HRM Open – Guía de instalación 

# a. en Sistemas Windows

## 1. Introducción

Esta guía explica cómo instalar y ejecutar HRM Open en una computadora con Windows.

Está destinada a usuarios que no necesariamente tienen conocimientos de programación.

La instalación utiliza un instalador automático que prepara el entorno de ejecución, instala las dependencias y configura la base de datos.

**No es necesario instalar Django ni configurar manualmente una base de datos.**

## 2. Requisitos previos

Antes de comenzar, verificar que la computadora cumpla con los siguientes requisitos:

- Windows 10 o Windows 11 de 64 bits.
- Conexión a Internet durante la instalación.
- Al menos 2 GB de espacio libre.
- Python 3.12 de 64 bits.
- Permisos para instalar programas y ejecutar archivos `.bat`.

### 2.1. Instalar Python

Python es el lenguaje utilizado para desarrollar HRM Open. Es necesario instalarlo antes de ejecutar el instalador.

1. Ingresar al sitio oficial:

   https://www.python.org/downloads/

2. Descargar Python 3.12.x para Windows de 64 bits.

3. Ejecutar el instalador.

4. En la primera pantalla, marcar la opción:

   **Add python.exe to PATH**

5. Continuar con la instalación mediante **Install Now**.

6. Esperar hasta que finalice.

7. Cerrar el instalador.

No es necesario instalar Django, pip ni otras bibliotecas manualmente. El instalador de HRM Open se encarga de preparar esos componentes.

## 3. Obtener HRM Open

Existen dos alternativas para descargar el proyecto.

### Alternativa A: Descargar desde GitHub (sin instalar Git)

1. Ingresar al repositorio:

   https://github.com/hmenta/HRM_open

2. Seleccionar la rama que corresponda a la versión que se desea instalar.

3. Presionar el botón verde **Code**.

4. Seleccionar **Download ZIP**.

5. Descargar el archivo comprimido.

6. Extraer su contenido en una carpeta local.

Por ejemplo:

`C:\HRM_Open`

Importante: los archivos del proyecto deben quedar directamente dentro de esa carpeta. El archivo `manage.py` y el archivo `instalar.bat` deben encontrarse en el nivel principal.

### Alternativa B: Clonar el repositorio utilizando Git

Esta alternativa requiere instalar Git para Windows.

1. Descargar Git desde:

   https://git-scm.com/downloads

2. Instalarlo utilizando las opciones predeterminadas.

3. Abrir Git Bash.

4. Ejecutar:

   `git clone https://github.com/hmenta/HRM_open.git`

5. Ingresar a la carpeta creada:

   `cd HRM_open`

Esta alternativa permite obtener actualizaciones futuras mediante Git.

## 4. Instalar HRM Open

Una vez descargado y extraído el proyecto:

1. Abrir la carpeta donde se encuentra HRM Open.

2. Localizar el archivo:

   `instalar.bat`

3. Hacer doble clic sobre el archivo.

4. Se abrirá una ventana de instalación automática.

El instalador realizará las siguientes tareas:

- Verificar la existencia de Python.
- Comprobar el entorno virtual de ejecución.
- Crear un entorno virtual cuando sea necesario.
- Instalar las dependencias del proyecto.
- Crear el archivo de configuración local `.env`, si todavía no existe.
- Preparar la base de datos.
- Ejecutar las migraciones necesarias.
- Verificar que Django no presente errores.

La instalación puede demorar varios minutos dependiendo de la conexión a Internet y de la computadora.

**Importante:** no cerrar la ventana mientras se ejecuta el proceso.

Si aparece un mensaje de error, conservar el texto de la ventana para poder identificar el problema.

## 5. Crear el usuario administrador

Al finalizar la instalación aparecerá la siguiente pregunta:

`Crear superusuario ahora? (S/N):`

Para crear el primer usuario administrador:

1. Escribir `S`.
2. Presionar Enter.
3. Ingresar el nombre de usuario.
4. Ingresar una dirección de correo electrónico, si se solicita.
5. Definir una contraseña.
6. Confirmar la contraseña.

El usuario administrador permitirá acceder a las funciones de administración del sistema.

Si se responde `N`, el usuario administrador podrá crearse posteriormente mediante el comando de Django correspondiente.

## 6. Iniciar HRM Open

Una vez completada la instalación:

1. Abrir la carpeta del proyecto.
2. Ejecutar mediante doble clic:

   `iniciar_localserver_hrm.bat`

3. Se abrirá una ventana que iniciará el servidor local.

4. Abrir el navegador de Internet.

5. Ingresar a la siguiente dirección:

   http://127.0.0.1:8000/

HRM Open estará disponible para su utilización.

**Importante:** mientras se utilice el sistema, la ventana del servidor debe permanecer abierta.

Para detener el servidor, regresar a esa ventana y presionar `CTRL + C`.

La instalación local permite acceder al sistema desde esa misma computadora. No habilita automáticamente el acceso desde otras computadoras de la red.

## 7. Configuración de inteligencia artificial (Ollama)

Algunas funcionalidades de HRM Open pueden utilizar inteligencia artificial mediante Ollama.

Esta funcionalidad requiere una instalación adicional y es independiente del funcionamiento general del sistema.

Para utilizarla:

1. Descargar Ollama desde:

   https://ollama.com/download

2. Instalarlo en Windows.

3. Iniciar Ollama.

4. Descargar el modelo de inteligencia artificial requerido por el proyecto.

La configuración inicial contempla el modelo `llama3`.

Las variables correspondientes se encuentran en el archivo `.env`:

- `OLLAMA_BASE_URL`
- `OLLAMA_CV_MODEL`
- `OLLAMA_TIMEOUT_SECONDS`

Si no se utilizan funcionalidades de inteligencia artificial, no es necesario instalar Ollama.

## 8. Actualizar HRM Open

Antes de actualizar el sistema, se recomienda realizar una copia de seguridad de la base de datos y de los archivos de usuarios.

Si se utiliza Git:

1. Detener el servidor local.
2. Abrir Git Bash dentro de la carpeta del proyecto.
3. Verificar que se está trabajando en la rama correspondiente.
4. Ejecutar:

   `git pull`

5. Ejecutar nuevamente:

   `instalar.bat`

6. Una vez finalizada la actualización, iniciar el sistema mediante:

   `iniciar_localserver_hrm.bat`

No ejecutar actualizaciones sin verificar previamente que no existan modificaciones locales pendientes.

No reemplazar ni eliminar manualmente los archivos `.env`, `db.sqlite3` o `media/` durante una actualización.

Si se utiliza la descarga ZIP, realizar previamente una copia de seguridad de los datos y seguir el procedimiento de actualización indicado por el administrador del proyecto.

## 9. Copias de seguridad

La información del sistema se almacena principalmente en:

- `db.sqlite3`: base de datos local.
- `media/`: documentos, fotografías y archivos cargados por los usuarios.
- `.env`: configuración particular de la instalación.

Se recomienda realizar copias periódicas de estos elementos.

Para una copia de seguridad básica:

1. Detener el servidor.
2. Copiar `db.sqlite3`.
3. Copiar la carpeta `media/`.
4. Guardar una copia del archivo `.env` en un lugar seguro.

No compartir públicamente el archivo `.env`, ya que puede contener claves y datos de conexión.

## 10. Solución de problemas frecuentes

### Python no encontrado

Verificar que Python 3.12 de 64 bits esté instalado correctamente.

Cerrar y volver a abrir la ventana de instalación después de instalar Python.

### Error durante la instalación de dependencias

Verificar la conexión a Internet y volver a ejecutar `instalar.bat`.

Si el error persiste, conservar el mensaje para identificar qué dependencia no pudo instalarse.

### El sistema no inicia

Verificar que la instalación haya finalizado correctamente y ejecutar nuevamente `iniciar_localserver_hrm.bat`.

### La dirección del navegador no responde

Comprobar que la ventana del servidor permanezca abierta y que no se haya producido ningún error.

### No se puede ingresar al sistema

Verificar que se haya creado un usuario administrador durante la instalación.

## 11. Consideraciones importantes

- HRM Open utiliza una base de datos SQLite por defecto en la instalación local.
- Cada instalación mantiene su propia base de datos y configuración.
- Los archivos `.env`, `db.sqlite3`, `media/` y `venv/` son locales y no deben compartirse mediante Git.
- La instalación local está pensada para ejecutar el sistema en la computadora donde fue instalado.
- Esta modalidad no configura automáticamente un servidor de producción ni permite el acceso remoto desde otras computadoras.

Para instalaciones empresariales, acceso multiusuario en red o despliegues en servidores, consultar la documentación específica de instalación y producción.

---

**HRM Open – Sistema modular de Gestión de Recursos Humanos.**