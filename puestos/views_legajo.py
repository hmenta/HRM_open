"""Sección «Competencias» de la ficha del legajo: puesto asignado y evaluación de cada factor y competencia del puesto.

La lógica vive acá y no en employees/views.py, que solo la engancha (`_sec_competencias`, la entrada del menú y la ruta).

Permisos: como el resto del legajo, alcanza con tener sesión (Flor no tiene permisos y asigna puesto y evalúa). Puntos, ponderaciones
y grado NO se muestran salvo con `ver_compensaciones` (y entonces solo el grado del puesto). Todo lo que modifica es POST con CSRF.

Cambiar de puesto lleva dos pasos: 1) POST «asignar» con el puesto nuevo y la fecha, que vuelve a la ficha con un aviso para
confirmar; 2) POST «confirmar_cambio». El puesto es el mismo que se elige en «Editar legajo» (asignacion.py). Las evaluaciones del puesto anterior quedan guardadas (cada una guarda su puesto) pero no se muestran.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from compensaciones.permisos import puede_ver_compensaciones
from employees.models import Employee

from .asignacion import asignar, error_de_fecha, falta_la_fecha, puesto_asignado
from .forms_legajo import AsignarPuestoForm, leer_evaluaciones
from .importar_excel import normalizar
from .models import Competencia, EvaluacionCompetencia, Puesto
from .valuacion import puntos_y_grado

ESTADOS = EvaluacionCompetencia.Estado
# Un nivel 1 que dice esto significa que el puesto no necesita ese factor.
_NO_REQUIERE = ('no requiere', 'no corresponde')


def url_seccion(employee):
    return reverse('employee_section', args=[employee.pk, 'competencias'])


def tiene_descripcion(puesto):
    """Un puesto «pendiente» (solo existe en el ranking) o sin factores ni competencias no se puede evaluar todavía."""
    return puesto.estado == Puesto.Estado.VIGENTE and (puesto.factores.exists() or puesto.competencias.exists())


def cantidad_menu(employee):
    """Número del menú lateral: evaluaciones cargadas del puesto actual (0 si no tiene puesto). Es UNA sola consulta porque el menú
    se dibuja en todas las secciones de la ficha."""
    return (EvaluacionCompetencia.objects.filter(employee=employee, puesto__asignaciones__employee=employee)
            .exclude(estado='').count())


def _filas(employee, puesto):
    """Las filas a evaluar: un factor por cada PuestoFactor (menos «blandas», que se evalúa por competencia) y una por competencia.
    Cada fila trae su referencia (lo que pide el puesto) y la evaluación ya guardada, si hay."""
    evals = {}
    for e in EvaluacionCompetencia.objects.filter(employee=employee, puesto=puesto):
        evals[f'f{e.factor_id}' if e.factor_id else f'c{e.competencia_id}'] = e
    filas = []
    for pf in puesto.factores.select_related('factor', 'nivel').filter(factor__es_competencias=False).order_by('factor__orden'):
        clave = f'f{pf.factor_id}'
        nivel = pf.nivel
        no_aplica = bool(nivel and nivel.numero == 1 and normalizar(nivel.descripcion).startswith(_NO_REQUIERE))
        filas.append({'clave': clave, 'tipo': 'factor', 'nombre': pf.factor.nombre, 'grupo': pf.factor.grupo, 'nivel': nivel,
                      'especificacion': pf.especificacion, 'no_aplica': no_aplica, 'ev': evals.get(clave)})
    for pc in puesto.competencias.select_related('competencia').order_by('competencia__grupo', 'orden', 'id'):
        clave = f'c{pc.competencia_id}'
        c = pc.competencia
        es_calidad = c.grupo == c.Grupo.CALIDAD
        filas.append({'clave': clave, 'tipo': 'competencia', 'nombre': c.nombre, 'grupo': c.get_grupo_display(),
                      'es_calidad': es_calidad, 'nivel_requerido': pc.nivel_requerido,
                      'nivel_etiqueta': Competencia.NIVELES_CALIDAD.get(pc.nivel_requerido, '') if es_calidad else '',
                      'definicion': c.definicion, 'ev': evals.get(clave)})
    for f in filas:
        f['estado'] = f['ev'].estado if f['ev'] else ''
        f['observacion'] = f['ev'].observacion if f['ev'] else ''
    return filas


def _resumen(filas):
    cuenta = {e.value: 0 for e in ESTADOS}
    sin = 0
    for f in filas:
        if f['estado']:
            cuenta[f['estado']] += 1
        else:
            sin += 1
    return {'cumple': cuenta['cumple'], 'en_proceso': cuenta['en_proceso'], 'no_cumple': cuenta['no_cumple'],
            'no_requiere': cuenta['no_requiere'], 'sin_evaluar': sin, 'total': len(filas)}


def contexto(request, employee):
    """Contexto de la sección (lo usa `employees.views._sec_competencias`). No modifica nada."""
    asignado = puesto_asignado(employee)
    puesto = asignado.puesto if asignado else None
    ctx = {'asignado': asignado, 'puesto': puesto, 'estados': ESTADOS.choices, 'largo_obs': 200,
           'niveles_calidad': sorted(Competencia.NIVELES_CALIDAD.items())}
    # Puestos para el selector (sin puntos: solo nombre, área y si falta describirlos).
    ctx['puestos'] = list(Puesto.objects.order_by('nombre'))
    sugerido = None
    buscado = normalizar(employee.position)
    if buscado:
        sugerido = next((p for p in ctx['puestos'] if normalizar(p.nombre) == buscado), None)
    ctx['sugerido'] = sugerido if (puesto is None or sugerido != puesto) else None
    # Paso 2 del cambio de puesto: el aviso de confirmación (solo se muestra, no cambia nada).
    cambiar = request.GET.get('cambiar', '')
    ctx['cambiar_a'] = next((p for p in ctx['puestos'] if str(p.pk) == cambiar and p != puesto), None) if cambiar else None
    if ctx['cambiar_a']:
        try:
            ctx['cambiar_desde'] = parse_date(request.GET.get('desde', ''))
        except ValueError:
            ctx['cambiar_desde'] = None
        if ctx['cambiar_desde'] is None:
            ctx['cambiar_a'] = None
    ctx['evaluaciones_previas'] = (EvaluacionCompetencia.objects.filter(employee=employee).exclude(puesto=puesto)
                                   .exclude(estado='').count() if puesto else 0)
    ctx['evaluable'] = bool(puesto and tiene_descripcion(puesto))
    if ctx['evaluable']:
        filas = _filas(employee, puesto)
        ctx['filas'] = filas
        ctx['resumen'] = _resumen(filas)
    if puesto and puede_ver_compensaciones(request.user):
        # Confidencial: solo el grado del puesto, nunca los puntos.
        ctx['grado'] = puntos_y_grado(puesto)['grado']
    return ctx


@login_required
@require_POST
def guardar(request, pk):
    """Único POST de la sección. `accion`: «asignar» (asigna o pide confirmar el cambio), «confirmar_cambio» o «guardar» (evaluaciones)."""
    employee = get_object_or_404(Employee.objects.only('pk', 'first_name', 'last_name', 'hire_date', 'position'), pk=pk)
    accion = request.POST.get('accion', '')
    destino = url_seccion(employee)
    if accion in ('asignar', 'confirmar_cambio'):
        form = AsignarPuestoForm(request.POST)
        if not form.is_valid():
            messages.error(request, next(iter(form.errors.values()))[0])
            return redirect(destino)
        nuevo, desde = form.cleaned_data['puesto'], form.cleaned_data['desde']
        actual = puesto_asignado(employee)
        mismo = bool(actual and actual.puesto_id == nuevo.pk)
        error = error_de_fecha(desde, employee.hire_date)
        if mismo and desde in (None, actual.desde):
            messages.info(request, 'Ese ya es el puesto asignado.')
        elif falta_la_fecha(actual, nuevo, desde):
            messages.error(request, 'Indicá desde cuándo ocupa el puesto nuevo.')
        elif error:
            messages.error(request, f'Fecha desde la que ocupa el puesto: {error[0].lower()}{error[1:]}')
        elif actual and not mismo and accion == 'asignar':
            # Paso 1 del cambio: vuelve a la ficha pidiendo confirmación.
            return redirect(f'{destino}?cambiar={nuevo.pk}&desde={desde:%Y-%m-%d}')
        else:
            asignar(employee, nuevo, desde, request.user, 'Competencias')
            messages.success(request, f'Fecha actualizada: {nuevo.nombre}.' if mismo else f'Puesto asignado: {nuevo.nombre}.')
        return redirect(destino)
    if accion == 'guardar':
        actual = puesto_asignado(employee)
        if actual is None or str(actual.puesto_id) != request.POST.get('puesto', ''):
            messages.error(request, 'El puesto del legajo cambió mientras editabas. Revisá la pantalla y volvé a cargar.')
            return redirect(destino)
        filas = _filas(employee, actual.puesto)
        datos, errores = leer_evaluaciones(request.POST, {f['clave'] for f in filas})
        if errores:
            messages.error(request, errores[0])
            return redirect(destino)
        with transaction.atomic():
            for f in filas:
                estado, obs = datos[f['clave']]
                campo = {'factor_id' if f['tipo'] == 'factor' else 'competencia_id': int(f['clave'][1:])}
                if not estado and not obs:
                    EvaluacionCompetencia.objects.filter(employee=employee, puesto=actual.puesto, **campo).delete()
                    continue
                previo = f['ev']
                if previo and previo.estado == estado and previo.observacion == obs:
                    continue        # sin cambios: no se toca (conserva quién y cuándo)
                EvaluacionCompetencia.objects.update_or_create(
                    employee=employee, puesto=actual.puesto, **campo,
                    defaults={'estado': estado, 'observacion': obs, 'actualizado_por': request.user})
        messages.success(request, 'Evaluación guardada.')
        return redirect(destino)
    messages.error(request, 'No se reconoce la acción.')
    return redirect(destino)
