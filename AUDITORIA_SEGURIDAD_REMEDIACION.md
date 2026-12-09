# Auditoría de seguridad — Fallos a reparar

**Proyecto:** HRM Open (Django)  
**Alcance:** código base completo  
**Fecha auditoría:** 8 de diciembre de 2026  
**Remediación:** 9 de diciembre de 2026  
**Última actualización del documento:** 9 de diciembre de 2026  
**Estado general:** **Completada** (Critical / High / Medium / Low del inventario)

Inventario de vulnerabilidades, remediación aplicada y referencias a archivos.

---

## Resumen ejecutivo

| Severidad | Cantidad | Estado |
|-----------|----------|--------|
| Critical | 4 | Resuelto |
| High | 6 | Resuelto |
| Medium | 9 | Resuelto |
| Low | 4 | Resuelto |
| **Total** | **23** | **Resuelto** |

### Mejoras opcionales (fuera del inventario cerrado)

| Tema | Estado | Nota |
|------|--------|------|
| Captcha en portal de empleo | Pendiente opcional | Ya hay rate limit por IP/email |
| Magic bytes en todos los uploads | Parcial | Implementado en CV; resto: extensión + tamaño |
| Secret store externo (Vault/SM) para SMTP | Pendiente opcional | Hoy: Fernet con clave derivada de `SECRET_KEY` |

---

## Historial de remediación

| Fecha | Ola | Ítems |
|-------|-----|-------|
| 9/12/2026 | Ola 1 | C1, C2, C3, C4 |
| 9/12/2026 | Ola 2 | H1, H2, H4, H5, H6 (+ H3 parcial: no re-render) |
| 9/12/2026 | Ola 3 | M1–M9, L1, L2, L6, L7 |
| 9/12/2026 | Cierre | H3 completo (cifrado Fernet SMTP en reposo) |

---

## Critical

### C1 — DEBUG activo por defecto
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py` |
| **Riesgo** | Expone stack traces, rutas internas y datos sensibles. |
| **Implementación** | `DEBUG = config('DEBUG', default=False)`. Desarrollo local: `.env` con `DEBUG=True`. |
| **Estado** | Resuelto |

### C2 — SECRET_KEY con valor por defecto inseguro
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py` |
| **Riesgo** | Arranque con clave conocida si falta `.env`. |
| **Implementación** | `SECRET_KEY = config('SECRET_KEY')` sin default. Validación: ≥ 50 caracteres y sin prefijo `django-insecure-`. Instrucciones en `.env.example`. |
| **Estado** | Resuelto |

### C3 — Archivos MEDIA públicos sin autenticación
| | |
|---|---|
| **Ubicación** | `hrm_open/urls.py`, templates |
| **Riesgo** | CVs, certificados y docs de legajo por URL sin login. |
| **Implementación** | Se eliminó `static(MEDIA_URL)`. Entrega vía `core/media_views.py` y rutas: `/files/logo/` (público), `/files/employees/<id>/photo/`, `/files/documents/<id>/`, `/files/absences/documents/<id>/` con ACL. Templates apuntan a esas URLs. `/media/` responde 404. |
| **Estado** | Resuelto |

### C4 — Docker inseguro
| | |
|---|---|
| **Ubicación** | `dockerfile`, `docker-compose.yml`, `requirements.txt` |
| **Riesgo** | `runserver`, root, bind mount de código, sin secrets. |
| **Implementación** | Imagen con `USER appuser`, `gunicorn`, `env_file: .env`, volúmenes solo `media`/`staticfiles`, comando con `migrate` + `collectstatic` + Gunicorn. Dependencia `gunicorn==23.0.0`. |
| **Estado** | Resuelto |

---

## High

### H1 — Colaborador ve/edita todos los certificados
| | |
|---|---|
| **Ubicación** | `employees/views.py`, `employees/forms.py` |
| **Riesgo** | IDOR lógico sobre datos de salud. |
| **Implementación** | Helpers `_absence_queryset_for` / `_can_access_absence` / `_is_hr_staff`. Colaborador: solo su legajo vinculado. Form: empleado oculto/forzado para no-HR. |
| **Estado** | Resuelto |

### H2 — Portal sobrescribe CV por email
| | |
|---|---|
| **Ubicación** | `recruitment/services.py` → `save_portal_candidate` |
| **Riesgo** | Reemplazo de CV conociendo solo el email. |
| **Implementación** | Email existente: no se pisa CV ni nombre/apellido; solo teléfono vacío / consent / nueva postulación. Enrich IA solo en altas nuevas. |
| **Estado** | Resuelto |

### H3 — Password SMTP en texto plano
| | |
|---|---|
| **Ubicación** | `core/crypto.py`, `core/models.py`, `core/forms.py`, `core/views.py`, `core/notifications.py`, `core/admin.py` |
| **Riesgo** | Secreto legible en BD y reexpuesto en UI. |
| **Implementación** | Form sin `render_value`; vacío = conservar. Cifrado Fernet (`enc:…`) con clave derivada de `SECRET_KEY`. API: `set_smtp_password` / `get_smtp_password` / `ensure_password_encrypted` (migra legacy al cargar). Admin excluye el campo password. Migración `core.0004_emailsettings_encrypt_password_length` (campo a 512). |
| **Estado** | Resuelto |
| **Nota** | Si se rota `SECRET_KEY`, hay que reingresar la password SMTP. |

### H4 — Cookies y flags HTTP de seguridad
| | |
|---|---|
| **Ubicación** | `hrm_open/settings.py` |
| **Implementación** | `SESSION_COOKIE_HTTPONLY`, `CSRF_COOKIE_HTTPONLY`, `SAMESITE=Lax`, `SESSION/CSRF_COOKIE_SECURE`, `SECURE_SSL_REDIRECT`, `SECURE_CONTENT_TYPE_NOSNIFF`, `SECURE_REFERRER_POLICY`, HSTS configurable. En local (`.env`) Secure/SSL en `False`. |
| **Estado** | Resuelto |

### H5 — Uploads sin validación suficiente
| | |
|---|---|
| **Ubicación** | `core/validators.py`, `employees/forms.py` |
| **Implementación** | Extensión + tamaño máx. para documentos, imágenes, PDF y ZIP. CV con magic bytes (M4). |
| **Estado** | Resuelto |

### H6 — Credenciales demo en el repositorio
| | |
|---|---|
| **Ubicación** | `CAMBIOS_PROPUESTOS.md` |
| **Implementación** | Passwords eliminadas del markdown; se indica `changepassword` y uso solo local. |
| **Estado** | Resuelto |

---

## Medium

### M1 — XSS en reportes
| | |
|---|---|
| **Implementación** | Vista envía `chart_data` (objetos Python). Template: `{{ chart_data\|json_script:"chart-data" }}` + `JSON.parse` en JS. Sin `\|safe`. |
| **Estado** | Resuelto |

### M2 — Credenciales API en query string
| | |
|---|---|
| **Implementación** | `core/api_auth.py` solo headers `X-API-Key`, `X-API-Token` o `Authorization: Bearer`. `csrf_exempt` se mantiene para clientes M2M con token. |
| **Estado** | Resuelto |

### M3 — Path traversal en `upload_to`
| | |
|---|---|
| **Implementación** | `_safe_upload_to` (basename + UUID + extensión) en fotos, docs, recibos, logo, ausencias; `cv_upload_to` en recruitment. |
| **Estado** | Resuelto |

### M4 — CV solo por extensión
| | |
|---|---|
| **Implementación** | `validate_cv` exige cabecera `%PDF` o `PK` (DOCX) además de extensión y tamaño ≤ 5 MB. |
| **Estado** | Resuelto |

### M5 — Portal sin rate limit
| | |
|---|---|
| **Implementación** | `recruitment/rate_limit.py` + uso en `portal_apply`: 10 intentos/IP y 5/email por hora (cache Django). |
| **Estado** | Resuelto |

### M6 — Password débil al editar usuario
| | |
|---|---|
| **Implementación** | `ManagedUserUpdateForm` usa `django.contrib.auth.password_validation.validate_password`. |
| **Estado** | Resuelto |

### M7 — API Key visible en listados
| | |
|---|---|
| **Implementación** | `ApiCredential.api_key_masked`. Listado settings y admin enmascarados; valor completo solo al crear (flash de sesión). |
| **Estado** | Resuelto |

### M8 — `.env.example` inseguro
| | |
|---|---|
| **Implementación** | `DEBUG=False`, `SECRET_KEY=` vacío con comando de generación, flags Secure/HSTS documentados. |
| **Estado** | Resuelto |

### M9 — Settings duplicados
| | |
|---|---|
| **Implementación** | `settings.py` en la raíz es stub: lanza `ImproperlyConfigured` y obliga a `hrm_open.settings`. |
| **Estado** | Resuelto |

---

## Low

| ID | Ubicación | Implementación | Estado |
|----|-----------|----------------|--------|
| L1 | `hrm_open/settings.py` | Error si `ALLOWED_HOSTS` contiene `*` con `DEBUG=False` | Resuelto |
| L2 | `employees/urls.py` | Eliminadas rutas duplicadas de login/logout; auth solo en `hrm_open.urls` | Resuelto |
| L6 | `dockerfile` | Usuario `appuser` (uid 1000), proceso no-root | Resuelto |
| L7 | `docker-compose.yml` | Arranque con Gunicorn (no `runserver`) | Resuelto |

---

## Archivos clave de la remediación

| Área | Archivos |
|------|----------|
| Settings / env | `hrm_open/settings.py`, `.env.example`, `settings.py` (stub obsoleto) |
| MEDIA | `core/media_views.py`, `hrm_open/urls.py`, templates empleados/ausencias/portal/dashboard |
| Ausencias | `employees/views.py`, `employees/forms.py` |
| Portal / CV | `recruitment/services.py`, `recruitment/forms.py`, `recruitment/rate_limit.py`, `recruitment/views.py`, `recruitment/models.py` |
| SMTP cifrado | `core/crypto.py`, `core/models.py`, `core/forms.py`, `core/views.py`, `core/notifications.py`, `core/admin.py`, `core/migrations/0004_*.py` |
| API | `core/api_auth.py`, `core/admin.py`, `templates/settings/api.html` |
| Uploads | `core/validators.py`, `employees/models.py`, `employees/forms.py` |
| Docker | `dockerfile`, `docker-compose.yml`, `requirements.txt` |
| Reportes | `employees/views.py`, `templates/reports/reports.html` |
| Docs | `CAMBIOS_PROPUESTOS.md`, este archivo |

---

## Controles que ya estaban bien (pre-auditoría)

- CSRF middleware y forms con token.
- Ownership en recibos de sueldo.
- Reclutamiento interno con roles.
- Tokens de API hasheados en BD.
- Sin `mark_safe` / `eval` / `pickle` / raw SQL peligrosos en apps.
- `.env` y `media/` en `.gitignore`.

---

## Checklist de cierre

- [x] Cambios de código implementados  
- [x] Documento de auditoría actualizado con implementación  
- [x] `.env.example` alineado a buenas prácticas  
- [x] Estados del inventario → Resuelto  
- [ ] Prueba manual local (equipo)  
- [ ] Prueba por roles Admin / Operador / Colaborador  

### Pruebas manuales sugeridas

1. Login y navegación básica.  
2. `http://127.0.0.1:8000/media/...` → 404; archivos vía `/files/...` con sesión.  
3. Usuario colaborador: solo ve/edita sus certificados.  
4. Portal `/empleo/`: re-postular con email existente no cambia el CV.  
5. Configuraciones → Correo: password no se muestra; mail de prueba OK.  
6. Reportes: gráficos sin errores JS.  
7. API: solo headers (`X-API-Key` / `X-API-Token`).  
8. (Opcional) Docker build con Gunicorn y usuario no-root.

---

## Notas operativas

1. **Nunca** versionar el archivo `.env` (ya está en `.gitignore`).  
2. En producción: `DEBUG=False`, HTTPS, `ALLOWED_HOSTS` explícitos, cookies Secure activas.  
3. Rotar `SECRET_KEY` invalida el descifrado de passwords SMTP ya guardadas → reingresarlas.  
4. No reutilizar usuarios/claves de laboratorio en entornos reales.  
5. Este inventario corresponde a la auditoría del 8/12/2026; remediación cerrada el 9/12/2026.
