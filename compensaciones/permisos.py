"""Permisos de Compensaciones (módulo CONFIDENCIAL).

Dos permisos propios (ver compensaciones/models.py): `ver_compensaciones` y `editar_compensaciones`. Hoy solo los superusuarios los
tienen; nadie más, ni siquiera el perfil «RRHH · Administración». Para dárselo a otra persona se la suma al perfil
«RRHH · Compensaciones» (core/perfiles.py).

Regla de oro: todo lo que muestre puntos, ponderaciones, grados o valores salariales (también dentro de Puestos y del legajo) se
muestra SOLO si `puede_ver_compensaciones(user)`: ni en el HTML, ni en atributos data-, ni en JSON, ni en exportaciones.
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

PERM_VER = 'compensaciones.ver_compensaciones'
PERM_EDITAR = 'compensaciones.editar_compensaciones'


def puede_ver_compensaciones(user):
    """True si el usuario tiene sesión y el permiso de ver compensaciones (el superusuario siempre lo tiene)."""
    return bool(user is not None and user.is_authenticated and user.has_perm(PERM_VER))


def puede_editar_compensaciones(user):
    """True si puede editar: exige el permiso de editar Y el de ver (quien edita tiene que poder ver lo que edita)."""
    return bool(user is not None and user.is_authenticated and user.has_perm(PERM_EDITAR) and user.has_perm(PERM_VER))


def _exige(puede, mensaje):
    """Arma un decorador que exige sesión (si no, al ingreso) y que `puede(user)` sea verdadero (si no, 403).
    Es el mismo patrón que recruitment/permissions.py."""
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


# Exige sesión y ver_compensaciones (si no, 403). Va en TODAS las vistas de /compensaciones/.
ver_compensaciones_required = _exige(puede_ver_compensaciones, 'No tenés permiso para ver compensaciones.')
# Exige sesión y editar_compensaciones (si no, 403). Va en toda vista que modifique algo (GET de formularios incluido).
editar_compensaciones_required = _exige(puede_editar_compensaciones, 'No tenés permiso para editar compensaciones.')
