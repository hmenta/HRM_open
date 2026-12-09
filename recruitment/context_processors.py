from django.conf import settings

from .permissions import EDIT_ROLES, get_user_role, puede_borrar


def recruitment_roles(request):
    """Rol del usuario en Reclutamiento, para mostrar u ocultar botones y el acceso del menú."""
    user = getattr(request, "user", None)
    role = get_user_role(user) if user is not None else None
    return {
        "user_role": role,
        "rec_acceso": role is not None,
        "rec_edita": role in EDIT_ROLES,
        "rec_borra": bool(user is not None and puede_borrar(user)),
        "portal_habilitado": getattr(settings, "PORTAL_ENABLED", True),
    }
