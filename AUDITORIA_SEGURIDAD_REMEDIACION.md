# Auditoría de seguridad — Fallos a reparar

**Proyecto:** HRM Open (Django)  
**Alcance:** código base completo  
**Fecha:** 8 de diciembre de 2026  
**Estado:** pendiente de remediación  

Este documento lista las vulnerabilidades detectadas y las acciones recomendadas para corregirlas. Está ordenado por severidad (crítica → baja).

---

## Cómo usar este documento

| Campo | Significado |
|-------|-------------|
| **Estado** | `Pendiente` / `En curso` / `Resuelto` |
| **Prioridad** | Orden sugerido de reparación dentro de la misma severidad |
| **Esfuerzo** | Estimación relativa (S / M / L) |

Marcá cada ítem como resuelto al cerrarlo y, si aplica, anotá PR/commit.

---

## Critical

### C1 — DEBUG activo por defecto
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py:9` |
| **Riesgo** | Expone stack traces, rutas internas y datos sensibles en errores. |
| **Reparar** | En producción forzar `DEBUG=False`. Cambiar el default a `False` y exigir el valor vía `.env`. Nunca desplegar con `DEBUG=True`. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 1 |

### C2 — SECRET_KEY con valor por defecto inseguro
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py:8` |
| **Riesgo** | Si falta `.env`, la app arranca con clave conocida (`django-insecure-key`). Facilita falsificación de sesiones/cookies. |
| **Reparar** | Eliminar el default inseguro. Fallar al arrancar si `SECRET_KEY` no está definida. Generar una clave fuerte por entorno y documentarla solo en `.env` (nunca en el repo). |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 2 |

### C3 — Archivos MEDIA públicos sin autenticación
| | |
|---|---|
| **Ubicación** | `hrm_open/urls.py:41-42` (+ plantillas que usan `.url` directo) |
| **Riesgo** | Con `DEBUG=True`, cualquiera con la URL puede descargar CVs, certificados médicos, fotos y documentos de legajo sin login. |
| **Reparar** | No servir `/media/` con `static()` en ningún entorno expuesto. Entregar archivos solo por vistas autenticadas (como ya se hace con recibos). Revisar enlaces en templates de ausencias, empleados y reclutamiento. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 3 |

### C4 — Docker de “producción” inseguro
| | |
|---|---|
| **Ubicación** | `dockerfile`, `docker-compose.yml` |
| **Riesgo** | Usa `runserver`, corre como root, monta el código fuente, expone el puerto sin secrets ni hardening. |
| **Reparar** | Usar Gunicorn (o similar), usuario no-root (`USER`), `env_file`/secrets, sin bind mount de código en prod, `DEBUG=False`, y reverse proxy con HTTPS. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 4 |

---

## High

### H1 — Colaborador ve/edita todos los certificados (datos de salud)
| | |
|---|---|
| **Ubicación** | `accounts/roles.py:72-73` + vistas de ausencias en `employees/views.py` |
| **Riesgo** | Privilegio excesivo / IDOR lógico: un colaborador accede a certificados médicos de otros empleados. |
| **Reparar** | Restringir listado/detalle/edición: colaborador solo sus propios registros; admin/operador mantienen visión completa. Filtrar siempre por `employee` vinculado al usuario. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 5 |

### H2 — Portal público puede sobrescribir CV por email
| | |
|---|---|
| **Ubicación** | `recruitment/services.py:42-54` (`save_portal_candidate`) |
| **Riesgo** | Un atacante que conoce (o adivina) un email existente reemplaza el CV del candidato. |
| **Reparar** | No sobrescribir CV automáticamente. Opciones: exigir token de verificación por email, crear nueva versión sin borrar, o rechazar si el email ya existe y pedir login/reintento controlado. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 6 |

### H3 — Password SMTP en texto plano
| | |
|---|---|
| **Ubicación** | `core/models.py` (campo password), `core/forms.py` (`render_value=True`) |
| **Riesgo** | Credencial de correo legible en BD y reexpuesta en el formulario de settings. |
| **Reparar** | Cifrar en reposo (o usar secret store), no re-renderizar el password, y permitir “dejar en blanco = no cambiar”. Limitar acceso al setting solo a admin. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 7 |

### H4 — Cookies y flags de seguridad HTTP ausentes
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py` (bloque de sesiones ~98-105) |
| **Riesgo** | Sesión/CSRF más expuestas a XSS, MITM y envío en HTTP. |
| **Reparar** | En producción activar: `SESSION_COOKIE_SECURE`, `SESSION_COOKIE_HTTPONLY`, `SESSION_COOKIE_SAMESITE`, `CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, `SECURE_HSTS_*`, `SECURE_CONTENT_TYPE_NOSNIFF`. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 8 |

### H5 — Uploads sin validación suficiente (recibos, docs, ausencias)
| | |
|---|---|
| **Ubicación** | Forms/API de empleados y ausencias (los CV del portal sí validan extensión/tamaño) |
| **Riesgo** | Subida de archivos peligrosos, polyglots o DoS por tamaño. |
| **Reparar** | Aplicar `FileExtensionValidator`, límite de tamaño (MB), y donde sea posible validación de content-type/magic bytes. Reutilizar el patrón del form de CV. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 9 |

### H6 — Credenciales demo documentadas en el repositorio
| | |
|---|---|
| **Ubicación** | `CAMBIOS_PROPUESTOS.md` (usuarios demo) |
| **Riesgo** | Si se reutilizan en un entorno real, acceso trivial. |
| **Reparar** | Eliminar passwords del markdown o marcar explícitamente como solo-local. Forzar cambio de claves en cualquier despliegue no-demo. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 10 |

---

## Medium

### M1 — XSS potencial en reportes (`|safe` + JSON en JS)
| | |
|---|---|
| **Ubicación** | `templates/reports/reports.html` + datos armados en `employees/views.py` |
| **Riesgo** | Un label controlable (área/etapa) puede romper el JS e inyectar script. |
| **Reparar** | Usar `json_script` / serialización segura; no inyectar JSON con `|safe` dentro de `<script>`. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 11 |

### M2 — API: `csrf_exempt` + credenciales en query string
| | |
|---|---|
| **Ubicación** | `core/api_views.py`, `core/api_auth.py` |
| **Riesgo** | Tokens/API keys en URL quedan en logs, proxies e historial. |
| **Reparar** | Aceptar credenciales solo por header (`Authorization` / `X-Api-Key`). Evitar query string. Revisar si `csrf_exempt` sigue siendo necesario con auth por token. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 12 |

### M3 — `upload_to` sin sanitizar el nombre de archivo
| | |
|---|---|
| **Ubicación** | `employees/models.py` (paths de documentos/recibos) |
| **Riesgo** | Path traversal según el storage (`../` en el filename). |
| **Reparar** | Usar solo el basename y/o generar nombre UUID + extensión permitida. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 13 |

### M4 — CV validado solo por extensión
| | |
|---|---|
| **Ubicación** | `recruitment/forms.py` |
| **Riesgo** | Archivo malicioso renombrado a `.pdf`/`.docx`. |
| **Reparar** | Validar magic bytes / content-type real además de la extensión. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 14 |

### M5 — Portal sin rate limit / captcha
| | |
|---|---|
| **Ubicación** | `recruitment/views.py` (`portal_apply`) / rutas `/empleo/` |
| **Riesgo** | Spam de postulaciones y abuso de almacenamiento. |
| **Reparar** | Rate limiting por IP/email, captcha o verificación por correo antes de guardar el CV. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 15 |

### M6 — Cambio de password con validación débil
| | |
|---|---|
| **Ubicación** | `accounts/forms.py` |
| **Riesgo** | Passwords cortas/comunes aceptadas pese a los validators globales. |
| **Reparar** | Reutilizar `AUTH_PASSWORD_VALIDATORS` de Django al setear/cambiar contraseña. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 16 |

### M7 — API Key visible en listados UI/admin
| | |
|---|---|
| **Ubicación** | `core/admin.py`, `templates/settings/api.html` |
| **Riesgo** | Robo de clave si hay sesión admin comprometida o XSS. |
| **Reparar** | Mostrar solo al crear (una vez). En listados: enmascarar (`****abcd`). Rotación y revocación claras. |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 17 |

### M8 — `.env.example` sugiere DEBUG=True y secret débil
| | |
|---|---|
| **Ubicación** | `.env.example` |
| **Riesgo** | Copia-pega insegura hacia entornos reales. |
| **Reparar** | Documentar valores de ejemplo seguros (`DEBUG=False`, `SECRET_KEY=` vacío con instrucción de generar). |
| **Esfuerzo** | S |
| **Estado** | Pendiente |
| **Prioridad** | 18 |

### M9 — Settings duplicados / divergentes
| | |
|---|---|
| **Ubicación** | `settings.py` (raíz) vs `hrm_open/settings.py` (módulo activo) |
| **Riesgo** | Se cree que hay hardening activo cuando el archivo cargado no lo tiene. |
| **Reparar** | Unificar en un solo settings (o `settings/base.py` + `local.py`/`prod.py`). Eliminar o marcar el archivo raíz como obsoleto. |
| **Esfuerzo** | M |
| **Estado** | Pendiente |
| **Prioridad** | 19 |

---

## Low / mejoras

| ID | Ubicación | Fallo | Reparar | Estado |
|----|-----------|-------|---------|--------|
| L1 | `hrm_open/settings.py` | `ALLOWED_HOSTS` | En prod definir hosts explícitos; nunca `*` | Pendiente |
| L2 | `employees/urls.py` | Rutas `admin`/login duplicadas | Limpiar includes redundantes | Pendiente |
| L6 | `dockerfile` | Sin `USER` no-root | Crear usuario de app y usarlo | Pendiente |
| L7 | Compose vs requirements | Gunicorn instalado pero Compose usa `runserver` | Alinear comando de arranque | Pendiente |

---

## Controles que ya están bien (no requieren fix)

- CSRF middleware activo y formularios con token.
- Control de ownership en recibos de sueldo.
- Reclutamiento interno protegido por roles.
- Tokens de API hasheados en BD.
- Sin `mark_safe` / `eval` / `pickle` / raw SQL peligrosos en apps.
- `.env` y `media/` presentes en `.gitignore`.

---

## Plan de remediación sugerido (olas)

### Ola 1 — Bloqueo inmediato (Critical)
1. C1 + C2 (DEBUG / SECRET_KEY)  
2. C3 (MEDIA autenticado)  
3. C4 (Docker mínimo seguro)

### Ola 2 — Datos personales y salud (High)
4. H1 (ausencias / ownership)  
5. H2 (portal CV)  
6. H3 (SMTP password)  
7. H4 + H5 + H6

### Ola 3 — Hardening (Medium/Low)
8. M1–M9 y pendientes Low  

---

## Checklist de cierre por ítem

- [ ] Cambio implementado  
- [ ] Probado en local  
- [ ] Probado con rol Admin / Operador / Colaborador (si aplica)  
- [ ] Documentación / `.env.example` actualizados  
- [ ] Estado del ítem → `Resuelto`  

---

## Notas

- Este inventario proviene de la auditoría de seguridad del 8/12/2026.
- No incluye remediación automática: cada ítem debe implementarse y verificarse.
- Ante un despliegue público, **no publicar** hasta cerrar al menos la Ola 1 y H1/H2.
