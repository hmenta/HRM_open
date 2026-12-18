"""Procesador de contexto de Compensaciones: expone en todas las plantillas si el usuario puede ver o editar (menú y botones)."""
from .permisos import puede_editar_compensaciones, puede_ver_compensaciones


def compensaciones_permisos(request):
    """Variables: comp_ve (puede ver compensaciones y, por lo tanto, puntos y grados) y comp_edita (puede editarlos).
    Es solo presentación: cada vista vuelve a controlar el permiso con los decoradores de compensaciones/permisos.py."""
    user = getattr(request, 'user', None)
    return {
        'comp_ve': puede_ver_compensaciones(user),
        'comp_edita': puede_editar_compensaciones(user),
    }
