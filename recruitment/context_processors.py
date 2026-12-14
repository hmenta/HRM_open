"""Procesador de contexto de Reclutamiento: pone el rol del usuario en todas las plantillas (menú y botones)."""
from django.conf import settings

from .permissions import EDIT_ROLES, get_user_role, puede_borrar, puede_borrar_busqueda


def recruitment_roles(request):
    """Rol del usuario en Reclutamiento, para mostrar u ocultar botones y el acceso del menú.

    Variables: user_role (nombre del rol o None), rec_acceso (puede entrar a Reclutamiento), rec_edita (puede crear y mover),
    rec_borra (puede eliminar postulantes), rec_borra_busqueda (puede eliminar búsquedas) y portal_habilitado (PORTAL_ENABLED). Es solo presentación: cada vista vuelve a
    controlar el permiso (ver recruitment/permissions.py).
    """
    user = getattr(request, "user", None)
    role = get_user_role(user) if user is not None else None
    return {
        "user_role": role,
        "rec_acceso": role is not None,
        "rec_edita": role in EDIT_ROLES,
        "rec_borra": bool(user is not None and puede_borrar(user)),
        "rec_borra_busqueda": bool(user is not None and puede_borrar_busqueda(user)),
        "portal_habilitado": getattr(settings, "PORTAL_ENABLED", True),
    }
