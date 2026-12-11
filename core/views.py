"""Vistas de reportes de RRHH: pantalla /reportes/ y descarga en Excel. Requieren el permiso `core.view_reports`."""
import logging
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import reportes
from .reportes_excel import armar_excel

log = logging.getLogger(__name__)
PERMISO_REPORTES = 'core.view_reports'


def _datos(request):
    """Chequea el permiso y calcula los reportes del período pedido. Devuelve (desde, hasta, avisos, datos).

    Sin el permiso se responde 403 (PermissionDenied). El período sale de ?desde= y ?hasta= (ver core.reportes.leer_periodo).
    """
    if not request.user.has_perm(PERMISO_REPORTES):        # el superusuario siempre lo tiene
        raise PermissionDenied
    desde, hasta, avisos = reportes.leer_periodo(request.GET, timezone.localdate())
    return desde, hasta, avisos, reportes.armar_reportes(desde, hasta)


@login_required
def reportes_view(request):
    """Pantalla de reportes. `consulta` es el período ya normalizado, para armar el enlace de descarga a Excel."""
    desde, hasta, avisos, datos = _datos(request)
    return render(request, 'reports/reportes.html', {
        'r': datos, 'avisos': avisos, 'desde': f'{desde:%Y-%m-%d}', 'hasta': f'{hasta:%Y-%m-%d}',
        'consulta': urlencode({'desde': f'{desde:%Y-%m-%d}', 'hasta': f'{hasta:%Y-%m-%d}'}),
    })


@login_required
def reportes_excel_view(request):
    """Descarga los mismos reportes como .xlsx y deja en el log quién lo pidió y para qué período."""
    desde, hasta, avisos, datos = _datos(request)
    contenido = armar_excel(datos, usuario=request.user.get_username())
    log.info('Reportes a Excel por %s (%s a %s)', request.user.get_username(), desde, hasta)
    respuesta = HttpResponse(contenido, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    respuesta['Content-Disposition'] = f'attachment; filename="reportes_rrhh_{desde:%Y%m%d}_{hasta:%Y%m%d}.xlsx"'
    return respuesta
