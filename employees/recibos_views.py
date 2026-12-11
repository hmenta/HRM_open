"""Pantallas de «Cargar recibos»: subir PDF o ZIP -> revisar a quién va cada uno -> confirmar -> resultado.

Mismo estilo que el importador de CSV (import_views.py). Hace falta el permiso para agregar recibos
(`employees.add_payslip`) y además el de verlos (`employees.view_payslips`), porque la pantalla muestra recibos.

Todo gira en torno a una «tanda» (`PayslipBatch`): lo que se subió de una vez, con el período y la etiqueta del recibo
(«Sueldo», «Aguinaldo 1er semestre 2026»...). Estados de la tanda: `uploaded` (en revisión), `applied` y `cancelled`.
Los PDF quedan en una carpeta temporal hasta que se confirma; la lógica (lectura, emparejamiento con cada legajo, guardado)
está en `recibos_carga.py` y acá solo se arman las pantallas:
  1. `carga_inicio` / `carga_subir`  elegir período y archivos, y crear la tanda.
  2. `carga_revisar`                 ver a quién se asigna cada archivo y corregir a mano (nada se guarda todavía).
  3. `carga_confirmar` / `carga_aplicar`  pantalla de confirmación y carga real.
  4. `carga_resultado`               resumen. `carga_cancelar` descarta una tanda en revisión.
"""
import logging
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import recibos_carga
from .forms import CargaRecibosForm
from .models import PayslipBatch

log = logging.getLogger(__name__)

PERMISOS = ('employees.add_payslip', 'employees.view_payslips')


def puede_cargar_recibos(usuario):
    """True si el usuario tiene los dos permisos de `PERMISOS` (agregar y ver recibos)."""
    return all(usuario.has_perm(p) for p in PERMISOS)


def _requiere_permiso(vista):
    """Decorador de todas las vistas: exige sesión iniciada y `puede_cargar_recibos` (si no, 403)."""
    @wraps(vista)
    @login_required
    def envuelta(request, *args, **kwargs):
        if not puede_cargar_recibos(request.user):
            raise PermissionDenied
        return vista(request, *args, **kwargs)
    return envuelta


def _tanda(request, pk):
    """La tanda, solo para quien la subió (o un superusuario): tiene recibos de otras personas.
    Para cualquier otro usuario responde 404 (no revela que existe)."""
    tanda = get_object_or_404(PayslipBatch, pk=pk)
    if tanda.created_by_id != request.user.pk and not request.user.is_superuser:
        raise Http404
    return tanda


def _en_revision(request, tanda):
    """Devuelve una redirección si la tanda ya no está en revisión (aplicada: al resultado; cancelada: al inicio); si no, None."""
    if tanda.status == 'applied':
        return redirect('payslip_load_result', pk=tanda.pk)
    if tanda.status == 'cancelled':
        messages.info(request, 'Esa carga se canceló.')
        return redirect('payslip_load_home')
    return None


# ------------------------------------------------------------------ 1. subir
@_requiere_permiso
def carga_inicio(request):
    """Pantalla de inicio: formulario de subida y las últimas tandas (todas para un superusuario; si no, solo las propias).
    De paso cancela las tandas que quedaron en revisión hace más de un día y borra sus archivos temporales."""
    recibos_carga.limpiar_vencidas()
    hoy = timezone.localdate()
    tandas = PayslipBatch.objects.select_related('created_by')
    if not request.user.is_superuser:
        tandas = tandas.filter(created_by=request.user)
    return render(request, 'payslips/carga_inicio.html', {
        'form': CargaRecibosForm(initial={'year': hoy.year, 'month': hoy.month}),
        'tandas': tandas[:12], 'max_mb': recibos_carga.max_mb_por_archivo(), 'max_archivos': recibos_carga.max_archivos(),
        'max_zip_mb': recibos_carga.max_zip_bytes() // 1048576,
    })


@_requiere_permiso
@require_POST
def carga_subir(request):
    """Recibe los archivos (POST), crea la tanda y sigue a la revisión. Si el formulario es inválido vuelve a mostrarlo
    (400); si `crear_tanda` falla (límites, ZIP dañado...) vuelve al inicio con el motivo."""
    form = CargaRecibosForm(request.POST, request.FILES)
    if not form.is_valid():
        return render(request, 'payslips/carga_inicio.html', {
            'form': form, 'tandas': [], 'max_mb': recibos_carga.max_mb_por_archivo(), 'max_archivos': recibos_carga.max_archivos(),
            'max_zip_mb': recibos_carga.max_zip_bytes() // 1048576,
        }, status=400)
    try:
        tanda = recibos_carga.crear_tanda(request.user, form.periodo(), form.etiqueta(), form.cleaned_data['replace'],
                                          form.cleaned_data['archivos'], etiqueta_auto=not form.cleaned_data['label'])
    except recibos_carga.ErrorCarga as e:
        messages.error(request, str(e))
        return redirect('payslip_load_home')
    ign = tanda.summary.get('ignorados') or {}
    if ign:
        messages.warning(request, 'Se ignoraron archivos ' + '; '.join(f'{n} {k}' for k, n in ign.items()) + '.')
    return redirect('payslip_load_review', pk=tanda.pk)


# ------------------------------------------------------------------ 2. revisar (simulación)
@_requiere_permiso
def carga_revisar(request, pk):
    """Paso de revisión. Con GET muestra cada archivo con su estado (`recibos_carga.evaluar`), filtrable por estado.
    Con POST guarda las correcciones hechas a mano (excluir un archivo o cambiar la persona) y la opción de reemplazar
    existentes; sigue sin cargar ningún recibo. El POST bloquea la fila de la tanda (`select_for_update`) y exige que
    siga en revisión: si otra pestaña ya la aplicó, redirige al resultado."""
    tanda = _tanda(request, pk)
    if (r := _en_revision(request, tanda)):
        return r
    padron = recibos_carga.Padron()
    if request.method == 'POST':
        try:
            # Cada archivo viene con su número `n`; solo se toman los que son dígitos (el resto es basura del POST).
            cambios = {}
            for n in request.POST.getlist('n'):
                if n.isdigit():
                    cambios[int(n)] = {'excluir': request.POST.get(f'excluir_{n}') == '1',
                                       'persona': request.POST.get(f'persona_{n}')}
            with transaction.atomic():
                tanda = PayslipBatch.objects.select_for_update().get(pk=pk, status='uploaded')
                for aviso in recibos_carga.corregir(tanda, padron, cambios):
                    messages.warning(request, aviso)
                if request.POST.get('con_opciones') == '1':
                    tanda.replace = request.POST.get('replace') == '1'
                tanda.save(update_fields=['items', 'replace'])
        except PayslipBatch.DoesNotExist:
            return redirect('payslip_load_result', pk=pk)
        messages.success(request, 'Cambios guardados. Los recibos todavía no se cargaron.')
        # Se conserva el filtro y la página, pero solo si son valores simples (para no armar una URL con datos ajenos).
        q = {k: request.POST.get(k, '') for k in ('estado', 'p')}
        q = {k: v for k, v in q.items() if v and v.replace('_', '').isalnum()}
        return redirect(reverse('payslip_load_review', args=[pk]) + ('?' + urlencode(q) if q else ''))

    filas, conteo = recibos_carga.evaluar(tanda, padron)
    estado = request.GET.get('estado', '')
    if estado not in {c for c, _t, _k in recibos_carga.ESTADOS}:
        estado = ''
    visibles = [f for f in filas if not estado or f['estado'] == estado]
    return render(request, 'payslips/carga_revisar.html', {
        'tanda': tanda, 'conteo': conteo, 'estado': estado, 'sin_p': f'estado={estado}' if estado else '',
        'page': Paginator(visibles, 50).get_page(request.GET.get('p')),
        'estados': [(c, t, k, conteo[c]) for c, t, k in recibos_carga.ESTADOS],
        'personas': sorted(padron.por_etiqueta), 'ignorados': tanda.summary.get('ignorados') or {},
    })


# ------------------------------------------------------------------ 3. confirmar y aplicar
@_requiere_permiso
def carga_confirmar(request, pk):
    """Pantalla de confirmación antes de cargar: cuántos recibos se cargan, cuáles reemplazan uno existente y cuántos
    quedan sin cargar. Si no hay ninguno listo, vuelve a la revisión."""
    tanda = _tanda(request, pk)
    if (r := _en_revision(request, tanda)):
        return r
    filas, conteo = recibos_carga.evaluar(tanda)
    if not conteo['a_guardar']:
        messages.error(request, 'No hay ningún recibo listo para cargar: asigná las personas o excluí los archivos con problemas.')
        return redirect('payslip_load_review', pk=pk)
    return render(request, 'payslips/carga_confirmar.html', {
        'tanda': tanda, 'conteo': conteo, 'reemplazos': [f for f in filas if f['estado'] == 'reemplaza'][:50],
        'pendientes': conteo['sin_asignar'] + conteo['duplicado'] + conteo['error'],
    })


@_requiere_permiso
@require_POST
def carga_aplicar(request, pk):
    """Carga los recibos de verdad (solo POST). Es todo o nada: si falla algo no queda nada cargado y se vuelve a la revisión."""
    tanda = _tanda(request, pk)
    if (r := _en_revision(request, tanda)):
        return r
    try:
        resumen = recibos_carga.aplicar(tanda, request.user)
    except (recibos_carga.ErrorCarga, DatabaseError, OSError) as e:
        log.exception('Carga de recibos %s: falló al aplicar', tanda.pk)
        messages.error(request, ('No se cargó nada: ' + str(e)) if isinstance(e, recibos_carga.ErrorCarga)
                       else 'No se cargó nada: hubo un error al guardar. Probá de nuevo; si sigue, avisá a sistemas.')
        return redirect('payslip_load_review', pk=pk)
    return redirect('payslip_load_result', pk=pk)


@_requiere_permiso
def carga_resultado(request, pk):
    """Resumen de una tanda ya aplicada (conteos y detalle de los primeros 200 archivos)."""
    tanda = _tanda(request, pk)
    if tanda.status == 'uploaded':
        return redirect('payslip_load_review', pk=pk)
    if tanda.status != 'applied':
        return redirect('payslip_load_home')
    resumen = tanda.summary
    return render(request, 'payslips/carga_resultado.html', {
        'tanda': tanda, 'resumen': resumen, 'conteo': resumen.get('conteo', {}),
        'detalle': (resumen.get('detalle') or [])[:200],
    })


@_requiere_permiso
@require_POST
def carga_cancelar(request, pk):
    """Descarta una tanda en revisión (solo POST) y borra sus archivos temporales."""
    tanda = _tanda(request, pk)
    if recibos_carga.cancelar(tanda):
        messages.success(request, 'Carga cancelada. Los archivos subidos se descartaron.')
    return redirect('payslip_load_home')
