"""Pantallas del módulo Puestos: lista, detalle (imprimible), alta/edición/borrado, importación de planillas y diccionario.

Permisos:
  * Ver (lista, detalle, diccionario): cualquier usuario con sesión (`login_required`), igual que los legajos.
  * Alta / edición / borrado / importación: permisos estándar `puestos.add_puesto`, `change_puesto`, `delete_puesto` y, para el
    diccionario, `puestos.change_competencia`. Sin sesión va al ingreso; con sesión pero sin permiso, 403.
  * Puntos, ponderaciones, grado y rango salarial: SOLO con `compensaciones.ver_compensaciones` (`puede_ver_compensaciones`).
    Sin ese permiso las plantillas no reciben ni un número de esos (la vista ni siquiera los calcula).
"""
import os
import re
import time
import uuid
from functools import wraps
from io import BytesIO
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render

from compensaciones.calculos import formato_pesos
from compensaciones.models import GradoSalarial, ParametrosCompensacion
from compensaciones.permisos import puede_ver_compensaciones

from .asignacion import borrar_puesto
from .forms import CompetenciaForm, PuestoForm
from .importacion import Contexto, Informe, guardar_puesto
from .importar_excel import ImportacionError, leer_descripcion, normalizar, puesto_a_dict, puesto_desde_dict
from .models import Competencia, Factor, Puesto
from .valuacion import CODIGO_BLANDAS, prefetch_valuacion, puntos_y_grado

POR_PAGINA = 50
MAX_BYTES = 5 * 1024 * 1024         # tamaño máximo de cada planilla subida
MAX_ARCHIVOS = 40                   # y cantidad máxima por subida


def con_permiso(*permisos):
    """Decorador: sin sesión va al ingreso; con sesión pero sin alguno de los permisos, 403 (mismo patrón que compensaciones)."""
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not request.user.has_perms(permisos):
                raise PermissionDenied('No tenés permiso para esta acción.')
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


# ---------------------------------------------------------------------------------------------------------------------------
# Lista
# ---------------------------------------------------------------------------------------------------------------------------
def _estado_visible(puesto, n_factores):
    """'pendiente', 'incompleta' (descripto pero con algún factor sin nivel marcado) o 'vigente'. No usa puntos."""
    if puesto.estado == Puesto.Estado.PENDIENTE:
        return 'pendiente'
    return 'incompleta' if puesto.n_marcados < n_factores else 'vigente'


@login_required
def lista(request):
    """Lista de puestos con buscador, filtros por área y estado y contadores. Con ver_compensaciones suma Puntos y Grado."""
    comp_ve = puede_ver_compensaciones(request.user)
    n_factores = Factor.objects.filter(es_competencias=False).count()
    base = Puesto.objects.annotate(
        n_asig=Count('asignaciones', distinct=True),
        n_marcados=Count('factores', filter=Q(factores__nivel__isnull=False), distinct=True)).order_by('area', 'departamento', 'nombre')
    contadores = {
        'vigentes': base.filter(estado=Puesto.Estado.VIGENTE).count(),
        'pendientes': base.filter(estado=Puesto.Estado.PENDIENTE).count(),
        'incompletas': base.filter(estado=Puesto.Estado.VIGENTE, n_marcados__lt=n_factores).count(),
    }
    q = request.GET.get('q', '').strip()
    area = request.GET.get('area', '').strip()
    estado = request.GET.get('estado', '').strip()
    qs = base
    if q:
        qs = qs.filter(Q(nombre__icontains=q) | Q(area__icontains=q) | Q(departamento__icontains=q) | Q(codigo__icontains=q))
    if area:
        qs = qs.filter(area=area)
    if estado == 'vigente':
        qs = qs.filter(estado=Puesto.Estado.VIGENTE)
    elif estado == 'pendiente':
        qs = qs.filter(estado=Puesto.Estado.PENDIENTE)
    elif estado == 'incompleta':
        qs = qs.filter(estado=Puesto.Estado.VIGENTE, n_marcados__lt=n_factores)
    page = Paginator(prefetch_valuacion(qs) if comp_ve else qs, POR_PAGINA).get_page(request.GET.get('p'))
    filas = list(page.object_list)
    if comp_ve:
        grados, parametros, factores = list(GradoSalarial.objects.all()), ParametrosCompensacion.actual(), list(Factor.objects.all())
    for p in filas:
        p.estado_visible = _estado_visible(p, n_factores)
        if comp_ve:
            info = puntos_y_grado(p, grados, parametros, factores)
            p.puntos, p.es_referencia, p.grado = info['puntos'], info['es_referencia'], info['grado']
    page.object_list = filas
    sin_p = urlencode([(k, v) for k, v in (('q', q), ('area', area), ('estado', estado)) if v])     # «&», «#» o «+» en la búsqueda
    return render(request, 'puestos/lista.html', {
        'page': page, 'q': q, 'area': area, 'estado': estado, 'contadores': contadores, 'comp_ve': comp_ve,
        'areas': Puesto.objects.exclude(area='').order_by('area').values_list('area', flat=True).distinct(),
        'filtrado': bool(q or area or estado), 'sin_p': sin_p,
        'puede_agregar': request.user.has_perm('puestos.add_puesto'),
    })


# ---------------------------------------------------------------------------------------------------------------------------
# Detalle
# ---------------------------------------------------------------------------------------------------------------------------
@login_required
def detalle(request, pk):
    """Descripción completa del puesto. Imprimible. Los puntos, el grado y el rango salarial salen solo con ver_compensaciones."""
    puesto = get_object_or_404(Puesto, pk=pk)
    comp_ve = puede_ver_compensaciones(request.user)
    info = puntos_y_grado(puesto) if comp_ve else None
    por_factor = info['valuacion'].por_factor if info else {}
    marcas = {pf.factor_id: pf for pf in puesto.factores.select_related('nivel')}
    factores = []
    for f in Factor.objects.filter(es_competencias=False):
        pf = marcas.get(f.id)
        fila = {'factor': f, 'nivel': pf.nivel if pf else None, 'especificacion': pf.especificacion if pf else ''}
        if comp_ve:
            fila['puntos'] = por_factor.get(f.codigo)
        factores.append(fila)
    competencias = list(puesto.competencias.select_related('competencia').order_by('orden', 'id'))
    blandas = [pc for pc in competencias if pc.competencia.grupo != Competencia.Grupo.CALIDAD]
    calidad = [pc for pc in competencias if pc.competencia.grupo == Competencia.Grupo.CALIDAD]
    contexto = {
        'puesto': puesto, 'funciones': puesto.funciones.all(), 'factores': factores, 'blandas': blandas, 'calidad': calidad,
        'colaboradores': puesto.asignaciones.select_related('employee'), 'comp_ve': comp_ve,
        'incompleta': any(f['nivel'] is None for f in factores),
        'rangos': range(1, 6),
        'puede_editar': request.user.has_perm('puestos.change_puesto'),
        'puede_borrar': request.user.has_perm('puestos.delete_puesto'),
    }
    if comp_ve:
        grado = info['grado']
        contexto.update({
            'puntos': info['puntos'], 'es_referencia': info['es_referencia'], 'grado': grado,
            'puntos_blandas': por_factor.get(CODIGO_BLANDAS),
            'rango': {'minimo': formato_pesos(grado.minimo), 'p50': formato_pesos(grado.p50), 'maximo': formato_pesos(grado.maximo)} if grado else None,
        })
    return render(request, 'puestos/detalle.html', contexto)


# ---------------------------------------------------------------------------------------------------------------------------
# Alta, edición y borrado
# ---------------------------------------------------------------------------------------------------------------------------
def _pagina_formulario(request, form, titulo, puesto=None):
    return render(request, 'puestos/form.html', {'form': form, 'titulo': titulo, 'puesto': puesto})


@con_permiso('puestos.add_puesto')
def nuevo(request):
    """Alta de un puesto."""
    form = PuestoForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        puesto = form.save()
        messages.success(request, f'Se creó el puesto «{puesto.nombre}».')
        return redirect('puestos:detalle', pk=puesto.pk)
    return _pagina_formulario(request, form, 'Nuevo puesto')


@con_permiso('puestos.change_puesto')
def editar(request, pk):
    """Edición de un puesto: datos, funciones, nivel de cada factor y competencias."""
    puesto = get_object_or_404(Puesto, pk=pk)
    form = PuestoForm(request.POST or None, instance=puesto)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'Se guardó el puesto «{puesto.nombre}».')
        return redirect('puestos:detalle', pk=puesto.pk)
    return _pagina_formulario(request, form, f'Editar puesto', puesto)


@con_permiso('puestos.delete_puesto')
def borrar(request, pk):
    """Confirmación de borrado: muestra cuántos legajos tienen el puesto y cuántas evaluaciones se pierden."""
    puesto = get_object_or_404(Puesto, pk=pk)
    asignados = puesto.asignaciones.count()
    evaluaciones = puesto.evaluaciones.count()
    if request.method == 'POST':
        nombre = puesto.nombre
        borrar_puesto(puesto, request.user)
        messages.success(request, f'Se borró el puesto «{nombre}».')
        return redirect('puestos:lista')
    return render(request, 'puestos/confirmar_borrado.html', {'puesto': puesto, 'asignados': asignados, 'evaluaciones': evaluaciones})


# ---------------------------------------------------------------------------------------------------------------------------
# Importar planillas .xlsx
# ---------------------------------------------------------------------------------------------------------------------------
# Lo leído de las planillas se guarda (ya interpretado como JSON, NUNCA el archivo) en la sesión de quien subió, bajo un código al
# azar: así confirmar no obliga a subir de nuevo y no quedan archivos temporales en el servidor. Se descarta al confirmar,
# al cancelar o a las 2 horas. (Antes se usaba un archivo pickle: se evita porque leer un pickle puede ejecutar código.)
VIDA_TEMPORAL = 2 * 3600
_RE_TOKEN = re.compile(r'^[0-9a-f]{32}$')
CLAVE_SESION = 'puestos_importacion'


def _guardar_lectura(request, leidos):
    """Guarda lo leído en la sesión y devuelve el código que viaja en el formulario de confirmación."""
    token = uuid.uuid4().hex
    request.session[CLAVE_SESION] = {
        'token': token, 'usuario': request.user.pk, 'creado': time.time(),
        'leidos': [[puesto_a_dict(puesto), list(adv)] for puesto, adv in leidos],
    }
    return token


def _cargar_lectura(request, token):
    """Lo leído para ese código, o None si no existe, venció o no es de esta sesión y de este usuario."""
    datos = request.session.get(CLAVE_SESION)
    if isinstance(datos, dict) and time.time() - datos.get('creado', 0) > VIDA_TEMPORAL:
        request.session.pop(CLAVE_SESION, None)          # vencida: no la arrastramos en la sesión
        return None
    if (not _RE_TOKEN.match(token or '') or not isinstance(datos, dict) or datos.get('token') != token
            or datos.get('usuario') != request.user.pk or time.time() - datos.get('creado', 0) > VIDA_TEMPORAL):
        return None
    try:
        return [(puesto_desde_dict(d), adv) for d, adv in datos['leidos']]
    except (KeyError, TypeError, ValueError):
        return None


def _descartar_lectura(request, token=None):
    request.session.pop(CLAVE_SESION, None)


def _leer_archivos(archivos):
    """Lee las planillas subidas. Devuelve (leidos, errores): cada leído es (PuestoLeido, advertencias); los errores son textos."""
    leidos, errores = [], []
    if len(archivos) > MAX_ARCHIVOS:
        return [], [f'Se pueden subir hasta {MAX_ARCHIVOS} planillas por vez.']
    for f in archivos:
        if not f.name.lower().endswith('.xlsx'):
            errores.append(f'«{f.name}»: tiene que ser un archivo .xlsx.')
            continue
        if f.size > MAX_BYTES:
            errores.append(f'«{f.name}»: pesa más de 5 MB.')
            continue
        try:
            puesto, adv = leer_descripcion(BytesIO(f.read()), nombre_archivo=os.path.basename(f.name))
        except ImportacionError as exc:
            errores.append(f'«{f.name}»: {exc}')
            continue
        except Exception:                                   # una planilla rara no debe tirar la pantalla
            errores.append(f'«{f.name}»: no se pudo interpretar como una descripción de puesto.')
            continue
        leidos.append((puesto, adv))
    return leidos, errores


@con_permiso('puestos.add_puesto')
def importar(request):
    """Importar descripciones desde .xlsx en tres pasos: elegir archivos -> vista previa (qué se crea o actualiza, advertencias)
    -> confirmar. La vista previa no toca la base."""
    if not Factor.objects.exists():
        return render(request, 'puestos/importar.html', {'sin_modelo': True})
    accion = request.POST.get('accion') if request.method == 'POST' else ''
    if accion == 'confirmar':
        token = request.POST.get('token', '')
        leidos = _cargar_lectura(request, token)
        if leidos is None:
            messages.error(request, 'La vista previa venció. Subí las planillas de nuevo.')
            return redirect('puestos:importar')
        informe, ctx = Informe(), Contexto()
        # Importar con solo «agregar» no alcanza para pisar un puesto que ya existe: eso es modificarlo.
        if not request.user.has_perm('puestos.change_puesto') and any(normalizar(p.nombre) in ctx.puestos for p, _a in leidos):
            messages.error(request, 'Algunas planillas actualizan puestos que ya existen y no tenés permiso para modificar puestos.')
            return redirect('puestos:importar')
        with transaction.atomic():
            for puesto, _adv in leidos:
                guardar_puesto(puesto, informe, ctx)
        _descartar_lectura(request, token)
        creados, actualizados = informe.cuentas.get('puestos creados', 0), informe.cuentas.get('puestos actualizados', 0)
        messages.success(request, f'Importación lista: {creados} puesto{"s" if creados != 1 else ""} creado{"s" if creados != 1 else ""}, '
                                  f'{actualizados} actualizado{"s" if actualizados != 1 else ""}.')
        for texto in informe.advertencias[:10]:
            messages.warning(request, texto)
        return redirect('puestos:lista')
    if accion == 'cancelar':
        _descartar_lectura(request, request.POST.get('token', ''))
        return redirect('puestos:importar')
    if accion == 'previa':
        archivos = request.FILES.getlist('archivos')
        if not archivos:
            return render(request, 'puestos/importar.html', {'errores': ['Elegí al menos una planilla .xlsx.']})
        leidos, errores = _leer_archivos(archivos)
        if not leidos:
            return render(request, 'puestos/importar.html', {'errores': errores})
        ctx = Contexto()
        vistos, filas = set(), []
        n_factores = Factor.objects.filter(es_competencias=False).count()
        for puesto, adv in leidos:
            clave = normalizar(puesto.nombre)
            advertencias = list(adv)
            if clave in vistos:
                advertencias.append('Hay otra planilla del mismo puesto en esta subida: la última pisa a la anterior.')
            vistos.add(clave)
            existente = ctx.puestos.get(clave)
            marcados = sum(1 for fl in puesto.valuacion.factores if fl.codigo != CODIGO_BLANDAS and len(fl.marcas) == 1)
            filas.append({
                'puesto': puesto, 'existente': existente, 'advertencias': advertencias,
                'marcados': marcados, 'n_factores': n_factores,
                'asignados': existente.asignaciones.count() if existente else 0,
            })
        token = _guardar_lectura(request, [(p, a) for p, a in leidos])
        return render(request, 'puestos/importar_previa.html', {
            'filas': filas, 'errores': errores, 'token': token,
            'crean': sum(1 for f in filas if not f['existente']), 'actualizan': sum(1 for f in filas if f['existente'])})
    return render(request, 'puestos/importar.html', {'max_mb': MAX_BYTES // (1024 * 1024)})


# ---------------------------------------------------------------------------------------------------------------------------
# Diccionario de competencias
# ---------------------------------------------------------------------------------------------------------------------------
@login_required
def competencias(request):
    """Diccionario de competencias, por grupo, con sus definiciones y en cuántos puestos se piden."""
    grupos = []
    for valor, etiqueta in Competencia.Grupo.choices:
        items = Competencia.objects.filter(grupo=valor).annotate(n_puestos=Count('puestos', distinct=True)).order_by('orden', 'nombre')
        grupos.append({'clave': valor, 'etiqueta': etiqueta, 'items': items})
    return render(request, 'puestos/competencias.html', {
        'grupos': grupos, 'puede_editar': request.user.has_perm('puestos.change_competencia')})


@con_permiso('puestos.change_competencia')
def competencia_editar(request, pk):
    """Edición de una competencia del diccionario."""
    competencia = get_object_or_404(Competencia, pk=pk)
    form = CompetenciaForm(request.POST or None, instance=competencia)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'Se guardó la competencia «{competencia.nombre}».')
        return redirect('puestos:competencias')
    return render(request, 'puestos/competencia_form.html', {'form': form, 'competencia': competencia})
