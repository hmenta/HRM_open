import os
from pathlib import Path
import dj_database_url
from decouple import config

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY', default='django-insecure-key')
DEBUG = config('DEBUG', default=True, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='127.0.0.1,localhost').split(',')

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
    'recruitment.apps.RecruitmentConfig',
]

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
                'core.context_processors.company_settings',
                # ¡Esta línea para la configuración de Empresa!
                'employees.context_processors.company_context',
                # Context Processors para los niveles de usuario en el módulo de recruiting
                'recruitment.context_processors.recruitment_roles',
                # Context Processors para el portal externo de empleos.
                "core.context_processors.portal_settings", 
            ],
        },
    },
]

WSGI_APPLICATION = 'hrm_open.wsgi.application'

DATABASES = {
    'default': dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'es-AR'
TIME_ZONE = 'America/Argentina/Buenos_Aires'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = '/accounts/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/accounts/login/'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# ==========================================
# CONFIGURACIÓN DE SESIONES Y SEGURIDAD
# ==========================================

# 1. Cierra la sesión automáticamente cuando el usuario cierra el navegador o la pestaña
SESSION_EXPIRE_AT_BROWSER_CLOSE = True

# 2. Tiempo de vida de la sesión en segundos (ejemplo: 1800 segundos = 30 minutos de inactividad)
SESSION_COOKIE_AGE = 1800

# 3. Hace que el contador de inactividad (SESSION_COOKIE_AGE) se reinicie con cada clic/request del usuario
SESSION_SAVE_EVERY_REQUEST = True

# 4. Protección de la cookie de sesión
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SAMESITE = 'Lax'

# ==========================================
# 5. CONFIGURACIÓN AGENTE LOCAL DE IA (CV PARSER)
# ==========================================

# Endpoint HTTP local de Ollama (100% self-hosted, sin servicios externos)
OLLAMA_BASE_URL = config('OLLAMA_BASE_URL', default='http://localhost:11434/api/generate')

# Modelo local recomendado para extracción JSON en español/inglés (ej. qwen2.5:7b, llama3.1:8b, qwen2.5:3b)
OLLAMA_CV_MODEL = config('OLLAMA_CV_MODEL', default='qwen2.5:3b')

# Tiempo máximo de espera por inferencia en segundos (ajustable según CPU/GPU del equipo)
OLLAMA_TIMEOUT_SECONDS = config('OLLAMA_TIMEOUT_SECONDS', default=90, cast=int)

# ============================================
# 6. PORTAL EXTERNO DE EMPLEOS Y POSTULACIONES
# ============================================
PORTAL_ENABLED = True  # Ponelo en False cuando quieras ocultarlo.


# =======================================================
# 7. CONFIGURACIÓN DE RECUPERO DE CONTRASEÑA / EMAIL
# =======================================================
# En desarrollo local (imprime el mail y el enlace en la consola de Django):
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
DEFAULT_FROM_EMAIL = 'soporte@hrmopen.local'

# Tiempo de validez del enlace de recupero (ej: 1 hora = 3600 segundos)
PASSWORD_RESET_TIMEOUT = 3600

# --- Cuando quieras usar SMTP real (ejemplo Gmail / servidor corporativo): ---
# EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
# EMAIL_HOST = 'smtp.gmail.com'
# EMAIL_PORT = 587
# EMAIL_USE_TLS = True
# EMAIL_HOST_USER = 'tu_correo@dominio.com'
# EMAIL_HOST_PASSWORD = 'tu_app_password_o_clave'
# DEFAULT_FROM_EMAIL = EMAIL_HOST_USER

