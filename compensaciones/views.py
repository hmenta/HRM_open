"""Pantallas de Compensaciones (CONFIDENCIAL): matriz salarial, factores y puntos, ranking de puestos y bitácora.

Permisos: ver cualquier pantalla = `compensaciones.ver_compensaciones` (403 si no; al ingreso si no hay sesión); editar =
`compensaciones.editar_compensaciones` (también para ver el formulario). Es el único módulo que muestra puntos, ponderaciones,
grados y valores salariales, así que NINGUNA vista se queda sin decorador.

Regla de las ediciones con recálculo (grado, parámetros, matriz de factores): el formulario tiene dos botones.
  * «Guardar sin recalcular»  -> guarda lo escrito tal cual y no toca nada más.
  * «Recalcular ...»          -> NO guarda: muestra la vista previa (viejo -> nuevo) y pide confirmar. El POST de confirmación
    reenvía lo escrito y las cuentas se HACEN DE NUEVO en el servidor (no se confía en lo que muestra la vista previa).
Nunca se recalcula ni se guarda con un GET.
"""
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render

from puestos.models import Factor, Puesto
from puestos.valuacion import prefetch_valuacion, puntos_y_grado

from .calculos import (CAMPOS_VALOR, ETIQUETAS_CAMPO, ValorFueraDeRango, aplicar_cambios_matriz, aplicar_cambios_niveles, formato_pesos,
                       guardar_grado, recalcular_desde_el_mas_alto, recalcular_matriz, recalcular_puntos_niveles, registrar_cambio,
                       solapamientos)
from .forms import FactoresForm, GradoForm, ParametrosForm, formato_ar
from .models import CambioCompensacion, GradoSalarial, ParametrosCompensacion
from .permisos import editar_compensaciones_required, ver_compensaciones_required

SECCIONES = (('matriz', 'Matriz salarial', 'compensaciones:inicio'), ('factores', 'Factores y puntos', 'compensaciones:factores'),
             ('ranking', 'Ranking de puestos', 'compensaciones:ranking'), ('bitacora', 'Bitácora', 'compensaciones:bitacora'))


def _pct(fraccion):
    """Fracción -> porcentaje para mostrar (0,30 -> 30)."""
    return None if fraccion is None else fraccion * 100


def _ctx(seccion, **extra):
    extra.update({'seccion': seccion, 'secciones': SECCIONES})
    return extra


# ---------------------------------------------------------------------------------------------------------------------------
# Las cuatro secciones de solo lectura
# ---------------------------------------------------------------------------------------------------------------------------
@ver_compensaciones_required
def inicio(request):
    """Matriz salarial: parámetros y tabla de grados con sus valores y el solapamiento con el grado siguiente."""
    parametros = ParametrosCompensacion.actual()
    grados = list(GradoSalarial.objects.all())
    solap = solapamientos(grados)
    for g in grados:
        g.solapamiento = _pct(solap.get(g.numero))
    return render(request, 'compensaciones/matriz.html', _ctx(
        'matriz', parametros=parametros, amplitud_pct=_pct(parametros.amplitud), progresion_pct=_pct(parametros.progresion), grados=grados))


@ver_compensaciones_required
def factores(request):
    """Matriz de factores: ponderación y puntos de cada nivel, con aviso si las ponderaciones no suman 100 %."""
    parametros = ParametrosCompensacion.actual()
    lista = list(Factor.objects.prefetch_related('niveles'))
    suma = sum((f.ponderacion for f in lista), Decimal('0'))
    maximo_niveles = max((f.cantidad_niveles for f in lista), default=0)
    for f in lista:
        f.pond_pct = _pct(f.ponderacion)
        f.puntos_niveles = {n.numero: n.puntos for n in f.niveles.all()}
        f.celdas = [f.puntos_niveles.get(i) for i in range(1, maximo_niveles + 1)]
    return render(request, 'compensaciones/factores.html', _ctx(
        'factores', parametros=parametros, factores=lista, suma_pct=_pct(suma), suma_ok=(suma == Decimal('1')),
        columnas=range(1, maximo_niveles + 1)))


@ver_compensaciones_required
def ranking(request):
    """Puestos ordenados por puntos (de mayor a menor), con grado y rango. Los que usan los puntos del ranking van marcados
    «referencia»; los que no tienen puntos van al final."""
    grados, parametros, lista_f = list(GradoSalarial.objects.all()), ParametrosCompensacion.actual(), list(Factor.objects.all())
    filas = []
    for p in prefetch_valuacion(Puesto.objects.all()):
        info = puntos_y_grado(p, grados, parametros, lista_f)
        filas.append({'puesto': p, 'puntos': info['puntos'], 'es_referencia': info['es_referencia'], 'incompleta': info['incompleta'],
                      'grado': info['grado']})
    filas.sort(key=lambda r: (r['puntos'] is None, -(r['puntos'] or Decimal('0')), r['puesto'].nombre))
    return render(request, 'compensaciones/ranking.html', _ctx('ranking', filas=filas))


@ver_compensaciones_required
def bitacora(request):
    """Bitácora de cambios (quién, cuándo y qué valores cambiaron)."""
    page = Paginator(CambioCompensacion.objects.select_related('usuario'), 30).get_page(request.GET.get('p'))
    return render(request, 'compensaciones/bitacora.html', _ctx('bitacora', page=page))


# ---------------------------------------------------------------------------------------------------------------------------
# Ayudas para las pantallas de confirmación
# ---------------------------------------------------------------------------------------------------------------------------
def _ocultos(request):
    """Los campos del formulario como inputs ocultos, para reenviarlos en la confirmación (sin token ni botón)."""
    return [(k, v) for k in request.POST for v in request.POST.getlist(k) if k not in ('csrfmiddlewaretoken', 'accion')]


def _tabla_celdas(cambios):
    """CambioCelda -> filas por grado con una celda por campo (mínimo, P25, P50, P75, máximo): el cambio o None."""
    por_grado = {}
    for c in cambios:
        por_grado.setdefault(c.grado, {})[c.campo] = c
    return [{'grado': n, 'celdas': [{'campo': ETIQUETAS_CAMPO[c], 'cambio': por_grado[n].get(c)} for c in CAMPOS_VALOR]}
            for n in sorted(por_grado)]


def _pantalla_confirmacion(request, *, titulo, volver, resumen, cambios_celdas=(), cambios_niveles=(), nombres_factores=None, avisos=()):
    """Vista previa de un recálculo: todavía no se guardó nada. `resumen`: [(etiqueta, viejo, nuevo)] de lo que se escribió."""
    niveles = [{'factor': (nombres_factores or {}).get(c.factor, c.factor), 'nivel': c.nivel, 'viejo': c.viejo, 'nuevo': c.nuevo}
               for c in cambios_niveles]
    return render(request, 'compensaciones/confirmar_recalculo.html', {
        'titulo': titulo, 'volver': volver, 'resumen': resumen, 'filas_celdas': _tabla_celdas(cambios_celdas), 'niveles': niveles,
        'hay_cambios': bool(cambios_celdas or cambios_niveles), 'ocultos': _ocultos(request), 'avisos': list(avisos),
        'columnas': [ETIQUETAS_CAMPO[c] for c in CAMPOS_VALOR]})


def _resumen_campo(etiqueta, viejo, nuevo, dinero=False):
    f = formato_pesos if dinero else (lambda v: '' if v is None else str(v))
    return (etiqueta, f(viejo), f(nuevo)) if viejo != nuevo else None


# ---------------------------------------------------------------------------------------------------------------------------
# Editar un grado
# ---------------------------------------------------------------------------------------------------------------------------
@editar_compensaciones_required
def grado_editar(request, numero):
    """Edita un grado. «Guardar sin recalcular» guarda solo lo escrito; «Recalcular desde este máximo» muestra la vista previa."""
    grado = get_object_or_404(GradoSalarial, numero=numero)
    form = GradoForm(request.POST or None, grado=grado)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        accion = request.POST.get('accion')
        if accion == 'guardar':
            cambiados = guardar_grado(grado, d, request.user)
            messages.success(request, f'Se guardó el grado {grado.numero} sin recalcular el resto.' if cambiados else 'No hubo cambios.')
            return redirect('compensaciones:inicio')
        if accion in ('recalcular', 'confirmar'):
            parametros = ParametrosCompensacion.actual()
            try:
                cambios = recalcular_matriz(list(GradoSalarial.objects.all()), grado.numero, d['maximo'], parametros.amplitud,
                                            parametros.progresion)
            except ValorFueraDeRango as exc:          # no entraría en la base: se avisa en el formulario en vez de dar un 500
                form.add_error('maximo', str(exc))
                return render(request, 'compensaciones/grado_form.html', {'form': form, 'grado': grado, 'seccion': 'matriz', 'secciones': SECCIONES})
            if accion == 'recalcular':
                resumen = [r for r in (
                    _resumen_campo(f'Máximo del grado {grado.numero}', grado.maximo, d['maximo'], dinero=True),
                    _resumen_campo('Puntos desde', grado.puntos_min, d['puntos_min']),
                    _resumen_campo('Puntos hasta', grado.puntos_max, d['puntos_max'])) if r]
                return _pantalla_confirmacion(
                    request, titulo=f'Recalcular la matriz desde el máximo del grado {grado.numero}', volver=request.path, resumen=resumen,
                    cambios_celdas=cambios,
                    avisos=['El mínimo y los percentiles que hayas escrito en este grado se reemplazan por los calculados.',
                            f'Los demás grados se ajustan con la progresión ({formato_ar(_pct(parametros.progresion))} %) y la amplitud '
                            f'({formato_ar(_pct(parametros.amplitud))} %) vigentes.'])
            with transaction.atomic():
                guardar_grado(grado, {c: d[c] for c in ('puntos_min', 'puntos_max', 'categorias', 'flujo_carrera')}, request.user)
                aplicar_cambios_matriz(cambios, request.user, motivo=f'Recalculo de la matriz desde el máximo del grado {grado.numero}')
            messages.success(request, f'Se recalculó la matriz desde el grado {grado.numero}: {len(cambios)} valor{"es" if len(cambios) != 1 else ""} cambiaron.')
            return redirect('compensaciones:inicio')
    return render(request, 'compensaciones/grado_form.html', {'form': form, 'grado': grado, 'seccion': 'matriz', 'secciones': SECCIONES})


# ---------------------------------------------------------------------------------------------------------------------------
# Editar los parámetros (amplitud, progresión, vigencia)
# ---------------------------------------------------------------------------------------------------------------------------
@editar_compensaciones_required
def parametros_editar(request):
    """Edita amplitud, progresión y vigencia. Ofrece recalcular la matriz anclando el grado más alto."""
    parametros = ParametrosCompensacion.actual()
    form = ParametrosForm(request.POST or None, parametros=parametros)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        accion = request.POST.get('accion')
        nuevos = {'amplitud': d['amplitud'], 'progresion': d['progresion'], 'vigencia': d['vigencia']}
        if accion == 'guardar':
            if any(getattr(parametros, k) != v for k, v in nuevos.items()):
                aplicar_cambios_matriz([], request.user, motivo='Edición de los parámetros sin recalcular la matriz', parametros_nuevos=nuevos)
                messages.success(request, 'Se guardaron los parámetros sin recalcular la matriz.')
            else:
                messages.info(request, 'No hubo cambios.')
            return redirect('compensaciones:inicio')
        if accion in ('recalcular', 'confirmar'):
            try:
                cambios = recalcular_desde_el_mas_alto(GradoSalarial.objects.all(), d['amplitud'], d['progresion'])
            except ValorFueraDeRango as exc:
                form.add_error('progresion', str(exc))
                return render(request, 'compensaciones/parametros_form.html', {'form': form, 'seccion': 'matriz', 'secciones': SECCIONES})
            except ValueError:
                # El grado más alto no tiene máximo (0): no hay de dónde anclar el recálculo. Se avisa en vez de dar un 500.
                form.add_error('progresion', 'El grado más alto no tiene un máximo cargado: editá ese grado antes de recalcular la matriz.')
                return render(request, 'compensaciones/parametros_form.html', {'form': form, 'seccion': 'matriz', 'secciones': SECCIONES})
            if accion == 'recalcular':
                resumen = [r for r in (
                    ('Amplitud', f'{formato_ar(_pct(parametros.amplitud))} %', f'{formato_ar(_pct(d["amplitud"]))} %')
                    if parametros.amplitud != d['amplitud'] else None,
                    ('Progresión', f'{formato_ar(_pct(parametros.progresion))} %', f'{formato_ar(_pct(d["progresion"]))} %')
                    if parametros.progresion != d['progresion'] else None,
                    ('Vigencia', parametros.vigencia.strftime('%d/%m/%Y') if parametros.vigencia else '',
                     d['vigencia'].strftime('%d/%m/%Y') if d['vigencia'] else '') if parametros.vigencia != d['vigencia'] else None) if r]
                return _pantalla_confirmacion(
                    request, titulo='Recalcular la matriz con los nuevos parámetros', volver=request.path, resumen=resumen,
                    cambios_celdas=cambios,
                    avisos=['Se mantiene el máximo del grado más alto y de ahí hacia abajo se recalculan los demás con la progresión y la amplitud nuevas.'])
            aplicar_cambios_matriz(cambios, request.user, motivo='Recalculo de la matriz por cambio de parámetros', parametros_nuevos=nuevos)
            messages.success(request, f'Se guardaron los parámetros y se recalculó la matriz: {len(cambios)} valor{"es" if len(cambios) != 1 else ""} cambiaron.')
            return redirect('compensaciones:inicio')
    return render(request, 'compensaciones/parametros_form.html', {'form': form, 'seccion': 'matriz', 'secciones': SECCIONES})


# ---------------------------------------------------------------------------------------------------------------------------
# Editar la matriz de factores
# ---------------------------------------------------------------------------------------------------------------------------
def _guardar_factores_tal_cual(d, lista, parametros, usuario):
    """Guarda ponderaciones, puntos totales y puntos de nivel tal cual se escribieron (sin recalcular nada). Deja la bitácora."""
    from puestos.models import FactorNivel
    partes = []
    if parametros.puntos_totales != d['puntos_totales']:
        partes.append(f'Puntos totales: {parametros.puntos_totales} -> {d["puntos_totales"]}')
        parametros.puntos_totales = d['puntos_totales']
        parametros.save()
    for f in lista:
        pond = d[f'pond_{f.codigo}']
        if f.ponderacion != pond:
            partes.append(f'{f.nombre} ponderación: {f.ponderacion} -> {pond}')
            f.ponderacion = pond
            f.save(update_fields=['ponderacion'])
        for n in f.niveles.all():
            nuevo = d[f'pts_{f.codigo}_{n.numero}']
            if n.puntos != nuevo:
                partes.append(f'{f.nombre} nivel {n.numero}: {n.puntos} -> {nuevo}')
                FactorNivel.objects.filter(pk=n.pk).update(puntos=nuevo)
    if partes:
        registrar_cambio(usuario, 'Edición manual de la matriz de factores (sin recalcular). ' + '; '.join(partes))
    return len(partes)


@editar_compensaciones_required
def factores_editar(request):
    """Edita la matriz de factores: guardar tal cual, o recalcular los puntos de los niveles desde las ponderaciones (con vista previa)."""
    parametros = ParametrosCompensacion.actual()
    lista = list(Factor.objects.prefetch_related('niveles'))
    form = FactoresForm(request.POST or None, factores=lista, parametros=parametros)
    if request.method == 'POST' and form.is_valid():
        d = form.cleaned_data
        accion = request.POST.get('accion')
        if accion == 'guardar':
            with transaction.atomic():
                n = _guardar_factores_tal_cual(d, lista, parametros, request.user)
            messages.success(request, 'Se guardó la matriz de factores tal cual.' if n else 'No hubo cambios.')
            return redirect('compensaciones:factores')
        if accion in ('recalcular', 'confirmar'):
            viejas = {f.codigo: f.ponderacion for f in lista}
            for f in lista:                                                  # solo en memoria, para el cálculo
                f.ponderacion = d[f'pond_{f.codigo}']
            try:
                cambios = recalcular_puntos_niveles(lista, d['puntos_totales'])
            except ValorFueraDeRango as exc:
                for f in lista:                                              # se descarta lo hecho en memoria
                    f.ponderacion = viejas[f.codigo]
                form.add_error(None, str(exc))
                return render(request, 'compensaciones/factores_form.html', {'form': form, 'seccion': 'factores', 'secciones': SECCIONES})
            suma = sum((f.ponderacion for f in lista), Decimal('0'))
            if accion == 'recalcular':
                resumen = [r for r in (
                    _resumen_campo('Puntos totales', parametros.puntos_totales, d['puntos_totales']),
                    *[(f'Ponderación de {f.nombre}', f'{formato_ar(_pct(viejas[f.codigo]))} %', f'{formato_ar(_pct(f.ponderacion))} %')
                      for f in lista if viejas[f.codigo] != f.ponderacion]) if r]
                avisos = ['Los puntos de nivel que hayas escrito a mano se reemplazan por los calculados con la ponderación y los puntos totales.']
                if suma != Decimal('1'):
                    avisos.append(f'Las ponderaciones suman {formato_ar(_pct(suma))} % y no 100 %.')
                return _pantalla_confirmacion(
                    request, titulo='Recalcular los puntos de los niveles', volver=request.path, resumen=resumen, cambios_niveles=cambios,
                    nombres_factores={f.codigo: f.nombre for f in lista}, avisos=avisos)
            with transaction.atomic():
                for f in lista:
                    if viejas[f.codigo] != f.ponderacion:
                        f.save(update_fields=['ponderacion'])
                if parametros.puntos_totales != d['puntos_totales']:
                    registrar_cambio(request.user, f'Puntos totales de la matriz: {parametros.puntos_totales} -> {d["puntos_totales"]}')
                    parametros.puntos_totales = d['puntos_totales']
                    parametros.save()
                for f in lista:
                    if viejas[f.codigo] != f.ponderacion:
                        registrar_cambio(request.user, f'Ponderación de {f.nombre}: {viejas[f.codigo]} -> {f.ponderacion}')
                aplicar_cambios_niveles(cambios, request.user)
            messages.success(request, f'Se recalcularon los puntos de los niveles: {len(cambios)} cambiaron.')
            return redirect('compensaciones:factores')
    return render(request, 'compensaciones/factores_form.html', {'form': form, 'seccion': 'factores', 'secciones': SECCIONES})
