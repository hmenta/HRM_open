"""Configuración del módulo de Recursos Humanos (HRM) del Portal de Servicio de Cronon.

Todo lo que cambia entre la PC de desarrollo y el servidor se toma del archivo .env o de
variables de entorno (ver .env.example). Se lee con python-decouple: primero la variable de
entorno, después el .env y, si no está en ninguno, el valor por defecto que figura acá.

Los valores por defecto están pensados para ser seguros (producción: DEBUG apagado, cookies
con nombre propio, bloqueo de intentos de clave). Los bloques siguen este orden: entorno y
hosts, dirección dentro del portal, aplicaciones y middleware, base de datos, archivos
estáticos y subidos, sesión y cookies, cabeceras de seguridad, enlaces con el portal y agente
de IA para CV.
"""
from pathlib import Path

import dj_database_url
from decouple import Csv, config
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# --- Entorno ---------------------------------------------------------------------------
# Por seguridad el valor por defecto es producción (DEBUG apagado). En la PC de desarrollo: DEBUG=True.
DEBUG = config('DEBUG', default=False, cast=bool)

_CLAVE_INSEGURA = 'django-insecure-cambiar-esta-clave-en-produccion'
SECRET_KEY = config('SECRET_KEY', default=_CLAVE_INSEGURA)
# Con DEBUG apagado se rechaza la clave de ejemplo de acá y también el texto de ejemplo de .env.example
# (por si alguien copia el archivo sin cambiarlo): firmar sesiones con una clave pública sería inseguro.
if not DEBUG and SECRET_KEY in (_CLAVE_INSEGURA, 'django-insecure-key', 'generar-una-clave-larga-y-secreta', ''):
    raise ImproperlyConfigured('Falta SECRET_KEY en el archivo .env (con DEBUG apagado no se puede usar la clave de ejemplo).')

# Nombres de servidor con los que se puede entrar (lista separada por comas). Defiende contra cabeceras Host falsas.
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='127.0.0.1,localhost', cast=Csv())
if not DEBUG and '*' in ALLOWED_HOSTS:
    raise ImproperlyConfigured('ALLOWED_HOSTS no puede ser «*» con DEBUG apagado: poné los nombres reales (por ejemplo portal.cronon.local).')
# Orígenes confiables para los formularios (CSRF) cuando se entra por un nombre: http://portal.empresa.local
# (con el esquema, http:// o https://; lista separada por comas).
CSRF_TRUSTED_ORIGINS = config('CSRF_TRUSTED_ORIGINS', default='', cast=Csv())

# Carpeta donde viven la base de datos y los archivos subidos (en Docker: un volumen).
DATA_DIR = Path(config('DATA_DIR', default=str(BASE_DIR)))

# --- Dirección dentro del portal --------------------------------------------------------
# El módulo se publica como http://portal.empresa.local/rrhh/ (URL_PREFIX=rrhh). Vacío = en la raíz.
# PREFIJO ('/rrhh' o '') se reutiliza más abajo para los archivos estáticos, /media/ y las cookies;
# FORCE_SCRIPT_NAME hace que Django genere todas las URL con ese prefijo.
_prefijo = config('URL_PREFIX', default='').strip().strip('/')
PREFIJO = f'/{_prefijo}' if _prefijo else ''
FORCE_SCRIPT_NAME = PREFIJO or None

# --- Aplicaciones -----------------------------------------------------------------------
# core = reportes y perfiles de permisos; accounts = ingreso y admin de usuarios; employees = legajos y
# demás pantallas de RRHH; recruitment = selección de personal y portal público de postulación.
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
    'accounts',
    'employees',
    'recruitment',
    'puestos',
    'compensaciones',
]

# El orden importa: WhiteNoise va justo después de SecurityMiddleware para servir los estáticos sin pasar por
# el resto, y la sesión tiene que estar antes que la autenticación y los mensajes.
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# Mapa principal de URL (ver hrm_open/urls.py).
ROOT_URLCONF = 'hrm_open.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                # Datos de la empresa (nombre y logo) y enlaces del portal
                'employees.context_processors.company_context',
                # Rol del usuario en Reclutamiento (menú y botones)
                'recruitment.context_processors.recruitment_roles',
                # Permisos de Compensaciones (comp_ve / comp_edita): puntos, grados y valores salariales son confidenciales
                'compensaciones.context_processors.compensaciones_permisos',
            ],
        },
    },
]

# Punto de entrada para gunicorn (hrm_open/wsgi.py).
WSGI_APPLICATION = 'hrm_open.wsgi.application'

# Base de datos: SQLite por defecto (db.sqlite3 en DATA_DIR) o la que indique DATABASE_URL, por ejemplo
#   DATABASE_URL=postgres://usuario:clave@servidor:5432/rrhh
# Con PostgreSQL hace falta PostgreSQL 13 o más y una base UTF8 (la búsqueda sin tildes usa normalize()). Para pasar los
# datos de una base SQLite a PostgreSQL: python manage.py migrar_a_postgres <ruta del db.sqlite3>.
DATABASES = {
    'default': dj_database_url.config(
        default=f"sqlite:///{(DATA_DIR / 'db.sqlite3').as_posix()}",
        conn_max_age=config('DB_CONN_MAX_AGE', default=600, cast=int),
    )
}
if DATABASES['default']['ENGINE'] == 'django.db.backends.postgresql':
    # Las conexiones se reusan hasta CONN_MAX_AGE segundos; si el servidor las cortó (reinicio, red) se detecta al
    # empezar el pedido y se abre una nueva en vez de dar error. Si PostgreSQL no responde, no se queda esperando para siempre.
    DATABASES['default']['CONN_HEALTH_CHECKS'] = True
    DATABASES['default'].setdefault('OPTIONS', {}).setdefault('connect_timeout', 10)

# Reglas para las claves de usuario: largo mínimo de 10 y nada de claves comunes, numéricas o parecidas al usuario.
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 10}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Idioma y zona horaria de la empresa. Con USE_TZ las fechas se guardan en UTC y se muestran en esta zona.
LANGUAGE_CODE = 'es-AR'
TIME_ZONE = 'America/Argentina/Buenos_Aires'
USE_I18N = True
USE_TZ = True

# --- Archivos estáticos y subidos -------------------------------------------------------
STATIC_URL = f'{PREFIJO}/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']
# Los estáticos los sirve WhiteNoise (se juntan con collectstatic al construir la imagen); en desarrollo, con
# DEBUG, los busca directo en las carpetas de cada app.
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'},
}
WHITENOISE_USE_FINDERS = DEBUG

# Los archivos subidos (fotos, documentos, certificados) NO se publican directamente:
# los entrega la vista protegida de /media/, que exige haber iniciado sesión.
MEDIA_URL = f'{PREFIJO}/media/'
MEDIA_ROOT = DATA_DIR / 'media'
# Tope de tamaño de lo que se sube, en MB (validado en los formularios; nginx tiene su propio límite).
SUBIDA_MAX_MB = config('SUBIDA_MAX_MB', default=10, cast=int)          # documentos y fotos
# Por encima de FILE_UPLOAD_MAX_MEMORY_SIZE Django pasa el archivo a disco temporal en vez de tenerlo en memoria.
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 5000    # el formulario de columnas del importador tiene muchos campos
RECIBOS_MAX_MB = config('RECIBOS_MAX_MB', default=10, cast=int)          # cada PDF de recibos (~200 KB normalmente)
RECIBOS_ZIP_MAX_MB = config('RECIBOS_ZIP_MAX_MB', default=40, cast=int)  # el ZIP con todos los recibos (hoy ~19 MB); nginx admite 48 MB
DATA_UPLOAD_MAX_NUMBER_FILES = 1000     # carga de recibos: se pueden elegir cientos de PDF a la vez (por defecto Django admite 100)

# Importación de datos desde CSV
IMPORT_MAX_MB = config('IMPORT_MAX_MB', default=8, cast=int)
IMPORT_MAX_FILAS = config('IMPORT_MAX_FILAS', default=20000, cast=int)

# Tipo de clave primaria por defecto de los modelos nuevos.
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# --- Inicio de sesión y cookies ---------------------------------------------------------
# Nombres de URL (ver hrm_open/urls.py): adónde se manda a quien no inició sesión y adónde va tras entrar o salir.
LOGIN_URL = 'login'
LOGIN_REDIRECT_URL = 'dashboard'
LOGOUT_REDIRECT_URL = 'login'

# Nombres y ruta propios para no pisarse con las cookies del portal (mismo nombre de servidor).
SESSION_COOKIE_NAME = 'rrhh_sessionid'
CSRF_COOKIE_NAME = 'rrhh_csrftoken'
SESSION_COOKIE_PATH = PREFIJO or '/'
CSRF_COOKIE_PATH = PREFIJO or '/'
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True          # ningún JS lee la cookie: el token va en el formulario
SESSION_COOKIE_SAMESITE = 'Lax'
# Poner COOKIES_SEGURAS=True cuando el portal se publique con HTTPS.
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = config('COOKIES_SEGURAS', default=False, cast=bool)

# La sesión se cierra al cerrar el navegador y por inactividad (en segundos). Como se guarda en cada pedido
# (SESSION_SAVE_EVERY_REQUEST), la edad de la cookie cuenta desde el último movimiento, no desde el ingreso.
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = config('SESION_INACTIVIDAD_SEG', default=600, cast=int)   # 10 minutos, como el original
SESSION_SAVE_EVERY_REQUEST = True

# Intentos de clave fallidos permitidos antes de bloquear un rato (ver accounts/views.py).
# LOGIN_BLOQUEO_SEG es cuánto dura el bloqueo (900 s = 15 minutos).
LOGIN_MAX_INTENTOS = config('LOGIN_MAX_INTENTOS', default=5, cast=int)
LOGIN_BLOQUEO_SEG = config('LOGIN_BLOQUEO_SEG', default=900, cast=int)

# --- Cabeceras de seguridad -------------------------------------------------------------
# El navegador no adivina el tipo de archivo, no manda el Referer a otros sitios y no deja incrustar las
# pantallas en un iframe ajeno (clickjacking).
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'

# --- Enlaces con el resto del portal ----------------------------------------------------
PORTAL_URL = config('PORTAL_URL', default='/')      # "← Portal de Servicio" en el encabezado
# Portal público de postulación de candidatos (recruitment). Con False responde 404.
PORTAL_ENABLED = config('PORTAL_ENABLED', default=True, cast=bool)

# --- Agente de IA que lee CV (cv_agent; LLM local con Ollama) ------------------------------
# Apagado por defecto: sin CV_AGENT_ENABLED=True no se llama al modelo. Ver cv_agent/parser.py.
CV_AGENT_ENABLED = config('CV_AGENT_ENABLED', default=False, cast=bool)
OLLAMA_BASE_URL = config('OLLAMA_BASE_URL', default='http://localhost:11434')   # solo la base, sin /api/chat
OLLAMA_CV_MODEL = config('OLLAMA_CV_MODEL', default='qwen2.5:7b')
OLLAMA_API_KEY = config('OLLAMA_API_KEY', default='')           # opcional: Bearer (Open WebUI)
OLLAMA_TIMEOUT_SECONDS = config('OLLAMA_TIMEOUT_SECONDS', default=60, cast=int)

# Los registros salen por consola (los recoge Docker/gunicorn). LOG_LEVEL sube o baja el detalle.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'root': {'handlers': ['console'], 'level': config('LOG_LEVEL', default='INFO')},
}
