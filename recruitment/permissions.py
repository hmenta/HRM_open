"""Roles de Reclutamiento, derivados de los permisos de Django (se asignan desde /rrhh/admin/).

- Administrador: superusuario. Todo.
- Reclutador: tiene el permiso «Can add candidato/postulante» (recruitment.add_candidate). Crea búsquedas,
  carga postulantes y mueve las etapas.
- Consulta: tiene «Can view postulante» (recruitment.view_candidate). Solo lectura.
- Cualquier otro usuario del sistema de RRHH NO ve nada de Reclutamiento (son datos personales de postulantes).

Borrar postulantes y borrar búsquedas son permisos aparte (recruitment.delete_candidate y recruitment.delete_position),
que tampoco incluye el rol Reclutador. Las vistas usan los decoradores `role_required`, `borrar_required` y
`borrar_busqueda_required`; los nombres de rol no son grupos de Django:
se calculan al vuelo desde los permisos (los grupos de core/perfiles.py son solo paquetes de permisos).
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

ADMIN = "RRHH Administrador"
RECRUITER = "Reclutador"
VIEWER = "Consulta"

ALL_ROLES = (ADMIN, RECRUITER, VIEWER)
EDIT_ROLES = (ADMIN, RECRUITER)

PERM_VER = "recruitment.view_candidate"
PERM_EDITAR = "recruitment.add_candidate"
PERM_BORRAR = "recruitment.delete_candidate"      # eliminar postulantes (permiso aparte del de reclutador)
PERM_BORRAR_BUSQUEDA = "recruitment.delete_position"   # eliminar búsquedas (ídem)


def get_user_role(user):
    """Rol del usuario en Reclutamiento, o None si no tiene acceso."""
    # Se evalúa de mayor a menor: superusuario, quien puede cargar y, por último, quien solo puede ver.
    if not user.is_authenticated:
        return None
    if user.is_superuser:
        return ADMIN
    if user.has_perm(PERM_EDITAR):
        return RECRUITER
    if user.has_perm(PERM_VER):
        return VIEWER
    return None


def puede_borrar(user):
    """Eliminar postulantes exige el permiso delete_candidate (el superusuario siempre lo tiene)."""
    return user.is_authenticated and user.has_perm(PERM_BORRAR)


def puede_borrar_busqueda(user):
    """Eliminar búsquedas exige el permiso delete_position (el superusuario siempre lo tiene)."""
    return user.is_authenticated and user.has_perm(PERM_BORRAR_BUSQUEDA)


def _exige(puede, mensaje):
    """Arma un decorador que exige sesión (si no, al ingreso) y que `puede(user)` sea verdadero (si no, 403)."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not puede(request.user):
                raise PermissionDenied(mensaje)
            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


# Exige sesión y el permiso recruitment.delete_candidate (si no, 403).
borrar_required = _exige(puede_borrar, "No tenés permiso para eliminar postulantes.")
# Exige sesión y el permiso recruitment.delete_position (si no, 403).
borrar_busqueda_required = _exige(puede_borrar_busqueda, "No tenés permiso para eliminar búsquedas.")


def role_required(*allowed_roles):
    """Exige sesión iniciada y que el rol esté entre los permitidos (si no, 403).

    Uso: `@role_required(*EDIT_ROLES)`. Sin sesión redirige al ingreso; con sesión pero sin rol responde 403.
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if get_user_role(request.user) in allowed_roles:
                return view_func(request, *args, **kwargs)
            raise PermissionDenied("No tenés permisos para realizar esta acción.")
        return _wrapped_view
    return decorator
