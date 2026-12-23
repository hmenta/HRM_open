"""Vistas principales de Chronon RH (app `employees`).

Acá están casi todas las pantallas que usa el personal de RRHH:

* Panel principal (`dashboard_view`).
* Legajos: lista con buscador en vivo, exportación a Excel, alta, edición y reingreso.
* Ficha del legajo, dividida en secciones (resumen, familia, formación, documentos, recibos, asistencia, etc.).
  Cada sección tiene su función `_sec_*` y se registra en `_SECCION_VISTAS`; así cada pantalla carga solo lo que muestra.
* Certificados de ausencia (alta, edición, borrado) y las novedades de asistencia que generan.
* Novedades de asistencia de todo el personal (filtros, CSV/Excel) y la planilla de carga rápida.
* Viáticos (lotes de rendición).
* `media_view`: entrega los archivos subidos, con control de permisos.

Las vistas de importación están en `import_views.py` y las de recibos de sueldo en `recibos_views.py`.
Los permisos «sensibles» (datos reservados, recibos, exportar) se chequean con `has_perm` y, cuando falta el permiso,
los datos reservados ni siquiera se leen de la base (ver `_cargar_legajo`).
"""
import csv
import datetime
import json
import logging
import mimetypes
import os
import re
from itertools import groupby
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Count, Exists, F, Max, OuterRef, Prefetch, Q, Sum, Value
from django.db.models.functions import Length
from django.http import FileResponse, Http404, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils._os import safe_join
from django.utils.dateparse import parse_date

from puestos.asignacion import asignar, puesto_asignado
from recruitment.permissions import get_user_role

from . import certificados, exportar, novedades_excel
from .busqueda import Binario, SinTildesOrden, palabras_de_busqueda, sin_tildes
from .forms import (AbsenceCertificateForm, CAMPOS_SENSIBLES, EmployeeDocumentFormSet, EmployeeForm, PARENTESCOS, PERMISO_SENSIBLES,
                    RehireForm, familia_formset)
from .importer import parsear_fecha
from .models import (AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, CARPETA_RECIBOS,
                     Employee, EmployeeDocument, EmploymentPeriod, ExpenseBatch, ExpenseReport, FamilyMember, Holiday, LeaveType, NoveltyReason)

log = logging.getLogger(__name__)


def _es_id(texto):
    """Un id numérico razonable de un parámetro: solo dígitos ASCII y no más de 9 («²» o 30 dígitos no llegan a int())."""
    return bool(texto) and texto.isascii() and texto.isdigit() and len(texto) <= 9

POR_PAGINA = 25

PERMISO_RECIBOS = 'employees.view_payslips'
PERMISO_EXPORTAR = 'employees.export_data'
MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre',
         'noviembre', 'diciembre']


# ==========================================
# Ayudantes
# ==========================================
def _pagina(request, consulta, por_pagina=POR_PAGINA):
    """Página de resultados pedida en `?p=` (si viene mal o fuera de rango, Django devuelve una página válida)."""
    return Paginator(consulta, por_pagina).get_page(request.GET.get('p'))


def _sin_p(request):
    """Los parámetros de la búsqueda actual sin el número de página (para armar los enlaces de paginación)."""
    q = request.GET.copy()
    q.pop('p', None)
    q.pop('parcial', None)          # lo agrega el buscador en vivo para pedir solo los resultados
    return q.urlencode()


def _fecha(texto):
    """Fecha ISO (aaaa-mm-dd) de un filtro, o None si viene vacía o mal escrita."""
    try:
        return parse_date((texto or '').strip())
    except ValueError:
        return None


_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def _color(valor):
    """Color de un tipo de novedad listo para ponerlo en un estilo (solo #rrggbb; cualquier otra cosa se descarta)."""
    return valor if valor and _COLOR.match(valor) else ''


def _edad(desde, hasta):
    """Años cumplidos entre `desde` (nacimiento) y `hasta`, o None si falta una fecha o están al revés."""
    if not desde or not hasta or hasta < desde:
        return None
    return hasta.year - desde.year - ((hasta.month, hasta.day) < (desde.month, desde.day))


def _antiguedad(desde, hasta):
    """«3 años y 2 meses» entre dos fechas."""
    if not desde or not hasta or hasta < desde:
        return ''
    meses = (hasta.year - desde.year) * 12 + hasta.month - desde.month - (1 if hasta.day < desde.day else 0)
    anios, resto = divmod(max(meses, 0), 12)
    partes = []
    if anios:
        partes.append(f"{anios} año{'' if anios == 1 else 's'}")
    if resto:
        partes.append(f"{resto} mes{'' if resto == 1 else 'es'}")
    return ' y '.join(partes) or 'menos de un mes'


def _q_persona(texto, prefijo='', puesto=False):
    """Busca personas por nombre, apellido, número de legajo, DNI, CUIL (con o sin guiones) y, si se pide, puesto.
    Cada palabra escrita tiene que coincidir con algo (así «pérez ana» encuentra a Ana Pérez). No distingue mayúsculas
    ni tildes («martin» encuentra a «Martín»; ver busqueda.py) y las comas no molestan («Pérez, Ana»)."""
    q = Q()
    for palabra in palabras_de_busqueda(texto):
        digitos = re.sub(r'\D', '', palabra)
        c = (Q(**{f'{prefijo}first_name__sin_tildes__contains': palabra}) |
             Q(**{f'{prefijo}last_name__sin_tildes__contains': palabra}) |
             Q(**{f'{prefijo}employee_leg__icontains': palabra}))
        if puesto:
            c |= Q(**{f'{prefijo}position__sin_tildes__contains': palabra})
        if any(ch.isdigit() for ch in palabra):      # también por el número de legajo que la persona tuvo en un ingreso anterior
            c |= Q(**{f'{prefijo}pk__in': EmploymentPeriod.objects.filter(employee_leg__icontains=palabra).values('employee_id')})
        if len(digitos) >= 6:        # con menos números es más probable que busquen un legajo que un documento
            c |= (Q(**{f'{prefijo}dni__icontains': digitos}) | Q(**{f'{prefijo}cuil__icontains': digitos}) |
                  Q(**{f'{prefijo}cuil__icontains': palabra}))
            if len(digitos) == 11:
                c |= Q(**{f'{prefijo}cuil__icontains': f'{digitos[:2]}-{digitos[2:10]}-{digitos[10]}'})
        q &= c
    return q


class _Eco:
    """Falso archivo para `csv.writer`: `write` devuelve lo escrito en vez de guardarlo, así cada fila se puede
    emitir apenas se arma (receta de Django para CSV en streaming) y no hay que tener todo en memoria."""

    def write(self, valor):
        return valor


def _anti_formula(valor):
    """Un texto que empieza con = + - @ lo toma Excel como fórmula: se le antepone un apóstrofo."""
    valor = '' if valor is None else str(valor)
    return "'" + valor if valor[:1] in ('=', '+', '-', '@', '\t', '\r') else valor


def _csv_respuesta(nombre, encabezado, filas):
    """CSV para Excel en castellano (separador «;» y UTF-8 con BOM), que se va armando de a poco."""
    escritor = csv.writer(_Eco(), delimiter=';')

    def generar():
        # El primer carácter es un BOM: hace que Excel reconozca el UTF-8 (si no, rompe las tildes).
        yield '﻿'
        yield escritor.writerow(encabezado)
        for fila in filas:
            yield escritor.writerow(fila)

    respuesta = StreamingHttpResponse(generar(), content_type='text/csv; charset=utf-8')
    respuesta['Content-Disposition'] = f'attachment; filename="{nombre}"'
    respuesta['Cache-Control'] = 'private, no-store'
    return respuesta


def _si_no(valor):
    """True/False/None como «Sí»/«No»/vacío (para las columnas del CSV)."""
    return {True: 'Sí', False: 'No'}.get(valor, '')


_EXT_EN_PANTALLA = {'.pdf', '.jpg', '.jpeg', '.png', '.webp'}      # el navegador los abre; el resto se descarga


def _en_pantalla(nombre):
    """True si el archivo se puede mostrar en el navegador (PDF e imágenes) según su extensión."""
    return os.path.splitext(nombre or '')[1].lower() in _EXT_EN_PANTALLA


def _ext(nombre):
    """Extensión en mayúsculas y sin punto («PDF»), para mostrar de qué tipo es el archivo."""
    return os.path.splitext(nombre or '')[1].lstrip('.').upper()


# ==========================================
# 0. PANEL PRINCIPAL
# ==========================================
@login_required
def dashboard_view(request):
    """Panel principal: cifras de personal (activos, bajas, ingresos y egresos del año), resumen de novedades del mes
    por tipo, viáticos del año y cumpleaños del mes. Cualquier usuario con sesión lo ve."""
    hoy = timezone.localdate()
    ini_mes = hoy.replace(day=1)
    fin_mes = (ini_mes + datetime.timedelta(days=32)).replace(day=1)       # primer día del mes siguiente (límite exclusivo)
    ini_anio = datetime.date(hoy.year, 1, 1)
    personas = Employee.objects.aggregate(activos=Count('id', filter=Q(is_active=True)), total=Count('id'))
    novedades_mes = AttendanceRecord.objects.filter(date__gte=ini_mes, date__lt=fin_mes)
    resumen_mes = novedades_mes.aggregate(total=Count('id'), faltas=Count('id', filter=Q(absence=True)),
                                          tardes=Count('id', filter=Q(late_arrival=True)))
    por_tipo = list(novedades_mes.values('leave_type__name', 'leave_type__color').annotate(n=Count('id'))
                    .order_by('-n', 'leave_type__name')[:6])
    # El ancho de cada barra es relativo al tipo más frecuente (con un mínimo para que siempre se vea).
    maximo = por_tipo[0]['n'] if por_tipo else 1
    for fila in por_tipo:
        fila['nombre'] = fila['leave_type__name'] or 'Sin tipo'
        fila['color'] = _color(fila['leave_type__color'])
        fila['ancho'] = max(4, round(100 * fila['n'] / maximo))
    viaticos = ExpenseBatch.objects.filter(date__gte=ini_anio).aggregate(lotes=Count('id'), total=Sum('total'))
    cumples = list(Employee.objects.filter(is_active=True, birth_date__month=hoy.month)
                   .only('id', 'first_name', 'last_name', 'birth_date').order_by('birth_date__day', 'last_name')[:12])
    return render(request, 'dashboard.html', {
        'activos': personas['activos'], 'total': personas['total'], 'bajas': personas['total'] - personas['activos'],
        'ingresos_anio': Employee.objects.filter(hire_date__gte=ini_anio).count(),
        'egresos_anio': Employee.objects.filter(termination_date__gte=ini_anio).count(),
        'novedades_mes': resumen_mes['total'], 'faltas_mes': resumen_mes['faltas'], 'tardes_mes': resumen_mes['tardes'],
        'ultima_novedad': AttendanceRecord.objects.aggregate(m=Max('date'))['m'],
        'por_tipo': por_tipo, 'mes_nombre': MESES[hoy.month - 1], 'anio': hoy.year,
        'viaticos_lotes': viaticos['lotes'], 'viaticos_total': viaticos['total'],
        'cumples': cumples,
        'n_pendientes': AbsenceCertificate.objects.filter(_PENDIENTE).count(),
        'rango_mes': f'desde={ini_mes:%Y-%m-%d}&hasta={(fin_mes - datetime.timedelta(days=1)):%Y-%m-%d}',
    })


# ==========================================
# 1. LISTADO Y BUSCADOR DE LEGAJOS
# ==========================================
# Los apellidos se ordenan sin distinguir tildes ni mayúsculas (si no, «Álvarez» quedaría después de «Zárate»).
# Los vacíos se ubican igual en SQLite y en PostgreSQL (que por defecto los ordenan al revés): las fechas vacías van
# al final y el legajo vacío al principio. Los textos se comparan byte a byte, como hace SQLite.
_ORDENES = {
    'apellido': (SinTildesOrden('last_name'), SinTildesOrden('first_name')),
    'legajo': (Length('employee_leg').asc(nulls_first=True), Binario('employee_leg').asc(nulls_first=True)),
    'ingreso': (F('hire_date').desc(nulls_last=True), SinTildesOrden('last_name')),
    'egreso': (F('termination_date').desc(nulls_last=True), SinTildesOrden('last_name')),
}


def _legajos_filtrados(request, consulta):
    """Aplica a `consulta` (legajos) lo que se pidió en la lista: texto, estado y orden. Devuelve (consulta, texto, estado, orden).
    Lo usan la lista y la exportación a Excel, para que el Excel traiga lo mismo que se está viendo.
    Un orden o un estado desconocidos se ignoran (se usa el orden por apellido y no se filtra por estado)."""
    query = request.GET.get('q', '').replace('\x00', '').strip()      # PostgreSQL rechaza NUL
    estado = request.GET.get('estado', '')
    orden = request.GET.get('orden', '') if request.GET.get('orden', '') in _ORDENES else 'apellido'
    if query:
        consulta = consulta.filter(_q_persona(query, puesto=True))
    if estado == 'activos':
        consulta = consulta.filter(is_active=True)
    elif estado == 'bajas':
        consulta = consulta.filter(is_active=False)
    return consulta.order_by(*_ORDENES[orden], 'pk'), query, estado, orden


@login_required
def employee_list_view(request):
    """Lista de legajos con buscador (nombre, apellido, puesto, DNI, CUIL, legajo), filtro por estado y orden.
    El buscador filtra en vivo mientras se escribe: la pantalla pide la misma dirección con `parcial=1` y recibe solo la tabla."""
    empleados, query, estado, orden = _legajos_filtrados(
        request, Employee.objects.select_related('area_rel', 'sector_rel', 'termination_reason_rel')
        .defer(*CAMPOS_SENSIBLES, 'legacy_data'))
    page = _pagina(request, empleados)
    # Si se buscó por un número y coincide con el legajo que la persona tuvo en un ingreso anterior, se avisa en el resultado.
    numeros = [p for p in palabras_de_busqueda(query) if any(ch.isdigit() for ch in p)]
    anteriores = {}
    if numeros:
        coincide = Q()
        for palabra in numeros:
            coincide |= Q(employee_leg__icontains=palabra)
        for persona, legajo in (EmploymentPeriod.objects.filter(employee_id__in=[e.pk for e in page]).filter(coincide)
                                .exclude(employee_leg='').order_by(F('hire_date').desc(nulls_last=True))
                                .values_list('employee_id', 'employee_leg')):
            anteriores.setdefault(persona, []).append(legajo)
    for emp in page:
        emp.legajos_anteriores = anteriores.get(emp.pk, [])
    plantilla = 'employees/_resultados.html' if request.GET.get('parcial') else 'employees/employee_list.html'
    return render(request, plantilla, {
        'page': page, 'query': query, 'estado': estado, 'orden': orden, 'sin_p': _sin_p(request),
    })


@login_required
def employee_export_view(request):
    """Descarga en Excel los legajos que se están viendo (con la misma búsqueda, estado y orden; sin filtros: todos) junto con
    su historial de ingresos, familia, formación, ausencias, novedades y viáticos. Hace falta el permiso «Puede exportar datos»."""
    if not request.user.has_perm(PERMISO_EXPORTAR):
        raise PermissionDenied
    empleados, query, estado, orden = _legajos_filtrados(request, Employee.objects.all())
    filtros = ' · '.join(p for p in (f'búsqueda «{query}»' if query else '',
                                     {'activos': 'solo activos', 'bajas': 'solo bajas'}.get(estado, '')) if p)
    libro, cantidades = exportar.armar_libro(
        empleados, ve_reservados=request.user.has_perm(PERMISO_SENSIBLES), ve_recibos=request.user.has_perm(PERMISO_RECIBOS),
        usuario=request.user.get_username(), filtros=filtros or 'sin filtros (todos los legajos)',
        patron_reservado=_LEGACY_RESERVADO)
    log.info('Exportación a Excel por %s: %s legajos (%s)', request.user.get_username(), cantidades.get('Legajos', 0),
             filtros or 'sin filtros')
    return exportar.respuesta_excel(libro, f'legajos_{timezone.localdate():%Y-%m-%d}.xlsx')


# ==========================================
# 2. ALTA DE LEGAJO
# ==========================================
def _tipos_documento():
    """Tipos de documento ya usados en algún legajo (se sugieren al cargar uno nuevo)."""
    return list(EmployeeDocument.objects.exclude(doc_type='').order_by('doc_type').values_list('doc_type', flat=True).distinct())


def _parentescos():
    """Parentescos para sugerir en el grupo familiar: los de siempre más los que se escribieron a mano (hasta 40)."""
    usados = FamilyMember.objects.exclude(relationship='').values_list('relationship', flat=True).distinct()[:40]
    return PARENTESCOS + sorted(set(usados) - set(PARENTESCOS), key=str.lower)


def _contexto_formulario(form, formset, familia, accion, employee=None):
    """Contexto común del formulario de legajo (alta y edición). `accion` es el título: «Nuevo» o «Editar»."""
    return {'form': form, 'formset': formset, 'familia_formset': familia, 'action': accion, 'employee': employee,
            'tipos_documento': _tipos_documento(), 'parentescos': _parentescos()}


def _guardar_legajo(request, form, formset, familia):
    """Valida el legajo, sus documentos y su grupo familiar JUNTOS (se evalúan los tres para mostrar todos los errores) y guarda
    todo en una sola transacción. Devuelve True si se guardó; si algo está mal no se guarda nada."""
    # Se evalúan los tres antes de decidir (sin cortocircuito) para que la pantalla muestre todos los errores de una vez.
    validos = [form.is_valid(), formset.is_valid(), familia is None or familia.is_valid()]
    if not all(validos):
        return False
    with transaction.atomic():
        form.save()
        formset.save()
        if familia is not None:
            familia.save()
    return True


def _familia_enviada(request):
    """El grupo familiar solo se toca si el formulario lo trajo (trae sus datos de control). Un envío sin esa sección
    deja la familia como está en lugar de fallar."""
    return 'family-TOTAL_FORMS' in request.POST


@login_required
def employee_create_view(request):
    """Alta de un legajo junto con sus documentos adjuntos y su grupo familiar."""
    Familia = familia_formset(request.user.has_perm(PERMISO_SENSIBLES))
    if request.method == 'POST':
        form = EmployeeForm(request.POST, request.FILES, usuario=request.user)
        formset = EmployeeDocumentFormSet(request.POST, request.FILES, instance=form.instance)
        familia = Familia(request.POST, instance=form.instance)
        if _guardar_legajo(request, form, formset, familia if _familia_enviada(request) else None):
            messages.success(request, 'Legajo creado.')
            return redirect('employee_detail', pk=form.instance.pk)
    else:
        form = EmployeeForm(usuario=request.user)
        formset = EmployeeDocumentFormSet()
        familia = Familia()
    return render(request, 'employees/employee_form.html', _contexto_formulario(form, formset, familia, 'Nuevo'))


# ==========================================
# 3. EDICIÓN DE LEGAJO
# ==========================================
@login_required
def employee_update_view(request, pk):
    """Edición de un legajo, con sus documentos y su grupo familiar. Mismo esquema que el alta: valida todo junto y
    guarda en una transacción. Los campos reservados solo se ven y se editan con el permiso de datos sensibles."""
    employee = get_object_or_404(Employee, pk=pk)
    Familia = familia_formset(request.user.has_perm(PERMISO_SENSIBLES))
    if request.method == 'POST':
        form = EmployeeForm(request.POST, request.FILES, instance=employee, usuario=request.user)
        formset = EmployeeDocumentFormSet(request.POST, request.FILES, instance=employee)
        familia = Familia(request.POST, instance=employee)
        if _guardar_legajo(request, form, formset, familia if _familia_enviada(request) else None):
            aviso = 'Cambios guardados.'
            if form.cambio_puesto:
                aviso += ' El cambio de puesto quedó en el historial.'
            messages.success(request, aviso)
            return redirect('employee_detail', pk=employee.pk)
    else:
        form = EmployeeForm(instance=employee, usuario=request.user)
        formset = EmployeeDocumentFormSet(instance=employee)
        familia = Familia(instance=employee)
    return render(request, 'employees/employee_form.html', _contexto_formulario(form, formset, familia, 'Editar', employee))


# ==========================================
# 3 bis. REINGRESO (la persona vuelve a la empresa: el ingreso anterior queda en el historial)
# ==========================================
@login_required
def employee_rehire_view(request, pk):
    """Registra el reingreso de una persona dada de baja. Exige `employees.change_employee`. El legajo tiene que estar
    de baja: `registrar_reingreso` (en el modelo) archiva el ingreso anterior en el historial y abre el nuevo."""
    if not request.user.has_perm('employees.change_employee'):
        raise PermissionDenied
    employee = get_object_or_404(Employee, pk=pk)
    if employee.is_active and not employee.termination_date:
        messages.warning(request, 'Este legajo está activo: para registrar un reingreso primero tiene que tener la baja.')
        return redirect('employee_detail', pk=employee.pk)
    if request.method == 'POST':
        form = RehireForm(request.POST)
        if form.is_valid():
            try:
                with transaction.atomic():          # si algo falla no queda archivado un ingreso a medias
                    employee.registrar_reingreso(
                        form.cleaned_data['hire_date'], employee_leg=form.cleaned_data['employee_leg'].strip() or None,
                        notes=form.cleaned_data['notes'].strip())
                    anterior = puesto_asignado(employee)
                    puesto = form.cleaned_data['puesto'] or (anterior.puesto if anterior else None)
                    if puesto:
                        asignar(employee, puesto, employee.hire_date, request.user, 'Reingreso')
            except ValidationError as error:
                for mensaje in error.messages:
                    form.add_error(None, mensaje)
            else:
                messages.success(request, 'Reingreso registrado: el ingreso anterior quedó en el historial de ingresos.')
                return redirect('employee_detail', pk=employee.pk)
    else:
        form = RehireForm(initial={'hire_date': timezone.localdate()})
    return render(request, 'employees/employee_rehire.html', {'form': form, 'employee': employee})


# ==========================================
# 4. FICHA DEL LEGAJO (una sección por pantalla: carga rápido aunque haya cientos de filas)
# ==========================================
# (dirección, etiqueta, icono, relaciones que se cuentan)
_MENU = [
    ('resumen', 'Resumen', 'user', ()),
    ('familia', 'Familia', 'users', ('family',)),
    ('formacion', 'Formación', 'book', ('degrees', 'languages', 'certifications')),
    ('documentos', 'Documentación', 'file', ('documents',)),
    ('recibos', 'Recibos de sueldo', 'receipt', ('payslips',)),
    ('asistencia', 'Asistencia', 'clock', ('attendance',)),
    ('licencias', 'Licencias y ausencias', 'doc', ('absence_certificates',)),
    ('viaticos', 'Viáticos', 'wallet', ('expense_reports',)),
    ('casos', 'Casos', 'flag', ('cases',)),
    ('puestos', 'Historial de puestos', 'briefcase', ('cambios_puesto', 'position_history')),
    ('competencias', 'Competencias', 'ok', ()),          # puesto asignado y evaluación de sus factores y competencias (puestos/views_legajo.py)
    ('ingresos', 'Historial de ingresos', 'calendar', ('employment_history',)),
    ('reservado', 'Datos reservados', 'lock', ()),
    ('sistema', 'Sistema anterior', 'db', ()),
]
_SECCIONES = {m[0] for m in _MENU}       # las direcciones válidas de `employee_section`; otra cosa es 404

# Columnas del sistema anterior (en legacy_data) que corresponden a datos reservados: sueldo, banco, salud, beneficiario...
_LEGACY_RESERVADO = re.compile(r'sueldo|salari|banco|cbu|cta|cuenta|sangre|factor|medic|salud|prepaga|benef|apto|seguro', re.I)


def _texto_legacy(valor):
    """Un dato del sistema anterior como texto para la tabla («—» si está vacío)."""
    if valor is None or valor == '':
        return '—'
    if isinstance(valor, bool):
        return 'Sí' if valor else 'No'
    if isinstance(valor, (dict, list)):
        return json.dumps(valor, ensure_ascii=False, sort_keys=True)     # jsonb no conserva el orden de las claves
    return str(valor)


def _filas_legacy(employee, ve_reservado):
    """Pares (columna, valor) de `legacy_data` ordenados por nombre. Sin el permiso de datos reservados se saltean las
    columnas cuyo nombre coincide con `_LEGACY_RESERVADO` (sueldo, banco, salud...)."""
    datos = employee.legacy_data if isinstance(employee.legacy_data, dict) else {}
    return [(clave, _texto_legacy(datos[clave])) for clave in sorted(datos)
            if ve_reservado or not _LEGACY_RESERVADO.search(clave)]


def _cargar_legajo(request, pk):
    """El legajo de la ficha, con las relaciones de uso común ya traídas. 404 si no existe."""
    consulta = Employee.objects.select_related('area_rel', 'sector_rel', 'social_work_rel', 'agreement_rel',
                                               'termination_reason_rel')
    if not request.user.has_perm(PERMISO_SENSIBLES):
        # Sin el permiso los datos reservados ni siquiera se leen de la base.
        consulta = consulta.defer(*CAMPOS_SENSIBLES)
    return get_object_or_404(consulta, pk=pk)


def _menu(employee, activa, ve_recibos, ve_reservado, filas_legacy):
    """Menú lateral de la ficha: una entrada por sección con su cantidad de filas (`n`, None si no corresponde) y su enlace.
    Las secciones «Recibos» y «Datos reservados» solo aparecen si el usuario tiene el permiso."""
    items = []
    for slug, etiqueta, icono, relaciones in _MENU:
        if (slug == 'recibos' and not ve_recibos) or (slug == 'reservado' and not ve_reservado):
            continue
        if slug == 'resumen':
            cantidad = None
        elif slug == 'sistema':
            cantidad = len(filas_legacy)
        elif slug == 'reservado':
            cantidad = None
        elif slug == 'competencias':
            cantidad = _cantidad_competencias(employee)
        else:
            cantidad = sum(getattr(employee, r).count() for r in relaciones)
        url = (reverse('employee_detail', args=[employee.pk]) if slug == 'resumen'
               else reverse('employee_section', args=[employee.pk, slug]))
        items.append({'slug': slug, 'etiqueta': etiqueta, 'icono': icono, 'n': cantidad, 'url': url,
                      'activa': slug == activa})
    return items


@login_required
def employee_detail_view(request, pk, seccion='resumen'):
    """Ficha del legajo: muestra UNA sección por pantalla (así carga rápido aunque haya cientos de filas).
    Cada sección arma su contexto en una función `_sec_*` (ver `_SECCION_VISTAS`) y se dibuja con
    `employees/secciones/<seccion>.html`. Sección desconocida: 404; «recibos» y «reservado» sin permiso: 403."""
    if seccion not in _SECCIONES:
        raise Http404
    ve_recibos = request.user.has_perm(PERMISO_RECIBOS)
    ve_reservado = request.user.has_perm(PERMISO_SENSIBLES)
    if (seccion == 'recibos' and not ve_recibos) or (seccion == 'reservado' and not ve_reservado):
        raise PermissionDenied
    employee = _cargar_legajo(request, pk)
    filas_legacy = _filas_legacy(employee, ve_reservado)
    contexto = _SECCION_VISTAS[seccion](request, employee, filas_legacy)
    contexto.update({
        'employee': employee, 'seccion': seccion, 'plantilla': f'employees/secciones/{seccion}.html',
        'menu': _menu(employee, seccion, ve_recibos, ve_reservado, filas_legacy),
    })
    return render(request, 'employees/employee_detail.html', contexto)


def _meses(desde, hasta):
    """Meses completos entre dos fechas (0 si falta alguna o están al revés). Sirve para sumar la antigüedad de varios ingresos."""
    if not desde or not hasta or hasta < desde:
        return 0
    return max((hasta.year - desde.year) * 12 + hasta.month - desde.month - (1 if hasta.day < desde.day else 0), 0)


def _texto_meses(meses):
    """«3 años y 2 meses» a partir de una cantidad de meses (mismo formato que `_antiguedad`)."""
    anios, resto = divmod(meses, 12)
    partes = []
    if anios:
        partes.append(f"{anios} año{'' if anios == 1 else 's'}")
    if resto:
        partes.append(f"{resto} mes{'' if resto == 1 else 'es'}")
    return ' y '.join(partes) or 'menos de un mes'


# Las funciones `_sec_*` reciben (request, employee, filas_legacy) y devuelven el contexto propio de cada sección de la ficha.
def _sec_resumen(request, employee, filas_legacy):
    hoy = timezone.localdate()
    return {
        'asignado': puesto_asignado(employee),
        'edad': _edad(employee.birth_date, hoy),
        'antiguedad': _antiguedad(employee.hire_date, employee.termination_date or hoy),
        'reingresos': employee.employment_history.count(),
    }


def _sec_ingresos(request, employee, filas_legacy):
    """Historial de ingresos: el período actual (los datos del propio legajo) y, debajo, los anteriores."""
    hoy = timezone.localdate()
    periodos = list(employee.employment_history.select_related('termination_reason_rel'))
    for p in periodos:
        p.duracion = _antiguedad(p.hire_date, p.termination_date)
    total = ''
    if periodos:
        meses = _meses(employee.hire_date, employee.termination_date or hoy) + sum(
            _meses(p.hire_date, p.termination_date) for p in periodos)
        total = _texto_meses(meses)
    return {
        'periodos': periodos, 'antiguedad_total': total,
        'antiguedad': _antiguedad(employee.hire_date, employee.termination_date or hoy),
        'puede_reingresar': (not employee.is_active or bool(employee.termination_date))
                            and request.user.has_perm('employees.change_employee'),
    }


def _sec_familia(request, employee, filas_legacy):
    """Grupo familiar con la edad de cada integrante."""
    hoy = timezone.localdate()
    familiares = list(employee.family.all())
    for f in familiares:
        f.edad = _edad(f.birth_date, hoy)
    return {'familiares': familiares}


def _sec_formacion(request, employee, filas_legacy):
    """Títulos, idiomas y certificaciones."""
    return {
        'titulos': list(employee.degrees.all()),
        'idiomas': list(employee.languages.all()),
        'certificaciones': list(employee.certifications.all()),
    }


def _sec_documentos(request, employee, filas_legacy):
    """Documentos del legajo agrupados por tipo (los más nuevos primero dentro de cada grupo)."""
    docs = list(employee.documents.all())
    for d in docs:
        d.en_pantalla = _en_pantalla(d.document.name)
        d.ext = _ext(d.document.name)
        d.fecha = d.document_date or d.uploaded_at.date()
    grupos = {}
    for d in docs:
        grupos.setdefault(d.doc_type or 'Sin clasificar', []).append(d)
    # «Sin clasificar» va al final; el resto, por orden alfabético
    orden = sorted(grupos, key=lambda t: (t == 'Sin clasificar', t.lower()))
    return {'grupos': [{'tipo': t, 'docs': sorted(grupos[t], key=lambda d: d.fecha, reverse=True)} for t in orden],
            'total': len(docs)}


def _sec_recibos(request, employee, filas_legacy):
    """Recibos de sueldo agrupados por año. El permiso se chequea antes, en `employee_detail_view`."""
    recibos = list(employee.payslips.all())
    for r in recibos:
        r.en_pantalla = _en_pantalla(r.file.name)
        r.ext = _ext(r.file.name)
    # Por año, el más nuevo arriba; dentro de cada año, el mes más nuevo primero; sin fecha, al final.
    recibos.sort(key=lambda r: (r.period or datetime.date.min, r.label), reverse=True)
    grupos = []
    for anio, items in groupby(recibos, key=lambda r: r.period.year if r.period else None):
        grupos.append({'anio': anio, 'items': list(items)})
    grupos.sort(key=lambda g: (g['anio'] is None, -(g['anio'] or 0)))
    return {'grupos': grupos, 'total': len(recibos)}


_POR_PAGINA_ASISTENCIA = 100      # filas por página en la sección «Asistencia» de la ficha


def _comprobantes(r):
    """Archivos de una novedad: los suyos y los del certificado al que pertenece, sin repetir el mismo archivo."""
    docs = list(r.documents.all())
    if r.certificate_id:
        docs += list(r.certificate.documents.all())
    vistos, salida = set(), []
    for d in docs:
        if d.file.name in vistos:
            continue
        vistos.add(d.file.name)
        salida.append({'url': d.file.url, 'nombre': d.filename(), 'en_pantalla': _en_pantalla(d.file.name)})
    return salida


def _agrupar_novedades(registros):
    """Junta las novedades de un certificado en una sola fila (con su período y sus archivos) y los días seguidos del
    mismo tipo (vacaciones, por ejemplo). Las llegadas tarde y los retiros siguen siendo una fila por día.
    `registros` viene ordenado por fecha; devuelve las filas con lo más nuevo arriba."""
    filas, por_certificado = [], {}
    # Los feriados activos cuentan como días no laborables: unas vacaciones que cruzan un feriado siguen siendo un período.
    feriados = set()
    if registros:
        certs = {r.certificate_id: r.certificate for r in registros if r.certificate_id}.values()
        feriados = certificados.feriados_en(min([registros[0].date] + [c.start_date for c in certs]),
                                            max([registros[-1].date] + [c.end_date for c in certs]))

    def nueva(r, cert=None):
        return {'dias': [r], 'tipo': r.leave_type, 'color': _color(r.leave_type.color) if r.leave_type else '',
                'certificado': cert}

    for r in registros:
        if r.certificate_id:
            fila = por_certificado.get(r.certificate_id)
            if fila is None:
                fila = por_certificado[r.certificate_id] = nueva(r, r.certificate)
                filas.append(fila)
            else:
                fila['dias'].append(r)
            continue
        ultima = filas[-1] if filas else None
        if (ultima and not ultima['certificado'] and r.leave_type_id and ultima['dias'][-1].leave_type_id == r.leave_type_id
                and (r.reason_id, r.reason_detail) == (ultima['dias'][-1].reason_id, ultima['dias'][-1].reason_detail)
                and r.absence and ultima['dias'][-1].absence        # solo los días de ausencia seguidos (vacaciones, licencias)
                and not (r.late_arrival or r.early_departure or ultima['dias'][-1].late_arrival or ultima['dias'][-1].early_departure)
                and certificados.son_consecutivos(ultima['dias'][-1].date, r.date, feriados)):
            ultima['dias'].append(r)
        else:
            filas.append(nueva(r))
    for f in filas:
        dias = f['dias']
        cert = f['certificado']
        f['inicio'] = cert.start_date if cert else dias[0].date
        f['fin'] = cert.end_date if cert else dias[-1].date
        f['n'] = len(dias)
        f['total_dias'] = (max(len(certificados.dias_del_periodo(cert.start_date, cert.end_date, feriados)), len(dias))
                           if cert else len(dias))
        f['varios'] = len(dias) > 1
        f['ausencia'] = any(d.absence for d in dias)
        f['tarde'] = any(d.late_arrival for d in dias)
        f['temprano'] = any(d.early_departure for d in dias)
        f['motivos'] = list(dict.fromkeys((d.reason.name, d.reason_detail) for d in dias if d.reason_id))   # sin repetir, en orden
        vistos, archivos = set(), []
        for d in dias:
            for c in _comprobantes(d):
                if c['url'] not in vistos:
                    vistos.add(c['url'])
                    archivos.append(c)
        f['comprobantes'] = archivos
        comentarios = []
        for d in dias:
            if d.comments and d.comments not in comentarios:
                comentarios.append(d.comments)
        f['comentario'] = ' · '.join(comentarios)
        if cert and cert.observations and not f['comentario']:
            f['comentario'] = cert.observations
    filas.sort(key=lambda f: f['dias'][0].date, reverse=True)
    return filas


def _sec_asistencia(request, employee, filas_legacy):
    """Novedades de asistencia de la persona, de a un año por vez (`?anio=`), con filtro por tipo (`?tipo=`: id o «sin»)
    y dos vistas (`?vista=`): «agrupada» junta los días seguidos y los certificados en una fila; «dia» muestra una fila por día.
    Además trae los totales por tipo, los archivos sueltos (sin novedad asociada) y los feriados del año."""
    base = employee.attendance.all()
    anios = sorted({d.year for d in base.dates('date', 'year')}, reverse=True)
    try:
        anio = int(request.GET.get('anio', ''))
    except ValueError:
        anio = None
    if anio not in anios:
        anio = anios[0] if anios else None
    tipo = request.GET.get('tipo', '')       # los totales siempre cuentan todo el año; el tipo solo filtra la lista
    vista = 'dia' if request.GET.get('vista') == 'dia' else 'agrupada'
    if anio is None:
        return {'anios': [], 'anio': None, 'page': Paginator([], 1).get_page(1), 'totales': [], 'tipo': '', 'vista': vista}
    del_anio = base.filter(date__gte=datetime.date(anio, 1, 1), date__lt=datetime.date(anio + 1, 1, 1))
    por_tipo = list(del_anio.values('leave_type_id', 'leave_type__name', 'leave_type__color')
                    .annotate(n=Count('id')).order_by('-n', 'leave_type__name'))
    totales = [{'id': fila['leave_type_id'] if fila['leave_type_id'] is not None else 'sin',
                'nombre': fila['leave_type__name'] or 'Sin tipo', 'color': _color(fila['leave_type__color']),
                'n': fila['n']} for fila in por_tipo]
    for t in totales:
        t['activo'] = str(t['id']) == tipo
    cifras = del_anio.aggregate(total=Count('id'), tardes=Count('id', filter=Q(late_arrival=True)),
                                tempranos=Count('id', filter=Q(early_departure=True)),
                                faltas=Count('id', filter=Q(absence=True)))
    filtradas = del_anio
    if tipo == 'sin':
        filtradas = filtradas.filter(leave_type__isnull=True)
    elif _es_id(tipo):
        filtradas = filtradas.filter(leave_type_id=int(tipo))
    else:
        tipo = ''
    filtradas = (filtradas.select_related('leave_type', 'certificate', 'reason')
                 .prefetch_related('documents', 'certificate__documents'))
    if vista == 'agrupada':
        page = _pagina(request, _agrupar_novedades(list(filtradas.order_by('date', 'pk'))), _POR_PAGINA_ASISTENCIA)
    else:
        page = _pagina(request, filtradas.order_by('-date'), _POR_PAGINA_ASISTENCIA)
        for r in page:
            r.color = _color(r.leave_type.color) if r.leave_type else ''
            r.comprobantes = _comprobantes(r)
    sueltos = []
    if not tipo:
        sueltos = [{'fecha': d.date, 'url': d.file.url, 'nombre': d.filename(), 'en_pantalla': _en_pantalla(d.file.name)}
                   for d in employee.attendance_documents.filter(record__isnull=True, date__gte=datetime.date(anio, 1, 1),
                                                                 date__lt=datetime.date(anio + 1, 1, 1))]
    return {
        'anios': [{'anio': a, 'activo': a == anio} for a in anios], 'anio': anio, 'tipo': tipo, 'vista': vista,
        'totales': totales, 'cifras': cifras, 'page': page, 'sin_p': _sin_p(request), 'sueltos': sueltos,
        'feriados': list(Holiday.objects.filter(active=True, date__year=anio)),
    }


def _sec_licencias(request, employee, filas_legacy):
    """Certificados de ausencia de la persona, los más nuevos primero."""
    return {'ausencias': list(employee.absence_certificates.select_related('leave_type', 'motivo').prefetch_related('documents')
                              .order_by('-start_date', '-created_at'))}


def _sec_viaticos(request, employee, filas_legacy):
    """Rendiciones de viáticos de la persona con el total."""
    rendiciones = list(employee.expense_reports.select_related('batch').order_by(F('batch__date').desc(nulls_last=True), '-batch__number'))
    return {'rendiciones': rendiciones, 'total': sum((r.amount for r in rendiciones), 0)}


def _sec_casos(request, employee, filas_legacy):
    return {'casos': list(employee.cases.prefetch_related('entries'))}


def _sec_puestos(request, employee, filas_legacy):
    """Puesto actual, el registro de cambios (CambioPuesto) y los que vinieron del sistema anterior (PositionHistory)."""
    return {'asignado': puesto_asignado(employee), 'cambios': list(employee.cambios_puesto.select_related('anterior', 'nuevo')),
            'anteriores': list(employee.position_history.all())}


def _cantidad_competencias(employee):
    """Evaluaciones cargadas del puesto actual (el número del menú de «Competencias»)."""
    from puestos.views_legajo import cantidad_menu
    return cantidad_menu(employee)


def _sec_competencias(request, employee, filas_legacy):
    """Puesto asignado y evaluación de competencias: la lógica está en puestos/views_legajo.py (import diferido: evita el ciclo con la app puestos)."""
    from puestos.views_legajo import contexto
    return contexto(request, employee)


def _sec_reservado(request, employee, filas_legacy):
    return {}


def _sec_sistema(request, employee, filas_legacy):
    return {'filas': filas_legacy}


# Qué función arma el contexto de cada sección (las claves son las de `_MENU`).
_SECCION_VISTAS = {
    'resumen': _sec_resumen, 'familia': _sec_familia, 'formacion': _sec_formacion, 'documentos': _sec_documentos,
    'recibos': _sec_recibos, 'asistencia': _sec_asistencia, 'licencias': _sec_licencias, 'viaticos': _sec_viaticos,
    'casos': _sec_casos, 'puestos': _sec_puestos, 'competencias': _sec_competencias, 'ingresos': _sec_ingresos, 'reservado': _sec_reservado,
    'sistema': _sec_sistema,
}


# ==========================================
# 5. CERTIFICADOS DE AUSENCIA
# ==========================================
# Un certificado «pendiente»: sin archivos y con un motivo que lleva comprobante (sin motivo: si es una ausencia total).
_SIN_ARCHIVOS = Q(documents__isnull=True) & ~Q(Exists(AttendanceDocument.objects.filter(record__certificate=OuterRef('pk'))))
_PENDIENTE = _SIN_ARCHIVOS & (
    Q(motivo__requires_document=True)
    | Q(motivo__isnull=True, leave_type__absence_kind='TOTAL')
    | Q(motivo__isnull=True, leave_type__absence_kind='', leave_type__certificate_reason__gt=''))


@login_required
def absence_list_view(request):
    """La dirección del listado de certificados que había antes: ahora está todo en Novedades. Lleva ahí con los mismos filtros,
    para que sigan andando los enlaces guardados."""
    g = request.GET
    parametros = {k: g[k] for k in ('q', 'tipo', 'motivo', 'desde', 'hasta') if g.get(k)}
    clase = {'TOTAL': 'total', 'PARCIAL': 'parcial'}.get(g.get('clase', ''), '')
    cond = {'pendientes': 'pendientes' + (f'_{clase}' if clase else ''), 'sin_archivos': 'sin_archivos'}.get(g.get('ver', ''), clase)
    if cond:
        parametros['cond'] = cond
    return redirect(reverse('attendance_list') + (f'?{urlencode(parametros)}' if parametros else ''))


def _volver(request, cert):
    """A dónde vuelve quien edita o borra un certificado, como (dirección, texto del enlace): al listado con los filtros que
    tenía (los guarda `attendance_list_view`) si entró desde ahí (`?volver=lista`); si no, al legajo de la persona."""
    if request.GET.get('volver') != 'lista':
        return reverse('employee_section', args=[cert.employee_id, 'licencias']), 'Volver al legajo'
    filtros = request.session.get('novedades_filtros', '')
    return reverse('attendance_list') + (f'?{filtros}' if filtros else ''), 'Volver a Novedades'


def _guardar_certificado(request, form, certificado=None):
    """Guarda el certificado, sus archivos y las novedades que genera, todo junto o nada. Devuelve el certificado o None
    (en ese caso el error ya quedó en el formulario). Deja en `cert.resumen` cuántas novedades se crearon, actualizaron
    y quitaron en el legajo (lo usa `_mensaje_certificado`)."""
    try:
        with transaction.atomic():
            cert = form.save()
            creadas, actualizadas, quitadas = certificados.sincronizar(cert, form.cleaned_data.get('reemplazar', False))
            if cert.motivo_id:       # el motivo del certificado es el de todas sus novedades
                AttendanceRecord.objects.filter(certificate=cert).exclude(reason_id=cert.motivo_id).update(
                    reason_id=cert.motivo_id, reason_detail='')
            form.guardar_archivos(cert)          # los archivos al final: si algo falla antes no queda nada en el disco
            if cert.leave_type.clase_ausentismo == 'TOTAL':
                certificados._unir_con_vecinos(cert)
                if not AbsenceCertificate.objects.filter(pk=cert.pk).exists():
                    # se unió con el certificado de los días de al lado: se sigue con ese
                    cert = AbsenceCertificate.objects.filter(records__employee_id=cert.employee_id,
                                                             start_date__lte=cert.start_date, end_date__gte=cert.end_date).first() or cert
    except ValueError as error:          # otra persona cargó una novedad en esos días mientras se completaba el formulario
        form.add_error(None, str(error))
        return None
    except (IntegrityError, OperationalError):
        form.add_error(None, 'Otra persona estaba cargando novedades de esa persona al mismo tiempo. Probá de nuevo.')
        return None
    cert.resumen = (creadas, actualizadas, quitadas)
    return cert


def _mensaje_certificado(cert, accion):
    """Texto de confirmación: «Certificado guardado (2 novedades nuevas, 1 quitada en el legajo).»"""
    creadas, actualizadas, quitadas = cert.resumen
    partes = []
    if creadas:
        partes.append(f'{creadas} novedad{"es" if creadas != 1 else ""} nueva{"s" if creadas != 1 else ""}')
    if actualizadas:
        partes.append(f'{actualizadas} actualizada{"s" if actualizadas != 1 else ""}')
    if quitadas:
        partes.append(f'{quitadas} quitada{"s" if quitadas != 1 else ""}')
    return f'Certificado {accion}' + (f' ({", ".join(partes)} en el legajo).' if partes else '.')


@login_required
def absence_create_view(request):
    """Alta de un certificado con adjuntos. Genera las novedades de cada día hábil en el legajo. Se guarda todo junto o nada."""
    initial = {}
    if _es_id(request.GET.get('employee_id', '')):
        initial['employee'] = get_object_or_404(Employee, id=int(request.GET['employee_id']))
    if _es_id(request.GET.get('tipo', '')):
        initial['leave_type'] = int(request.GET['tipo'])
    if request.method == 'POST':
        form = AbsenceCertificateForm(request.POST, request.FILES)
        if form.is_valid():
            cert = _guardar_certificado(request, form)
            if cert:
                messages.success(request, _mensaje_certificado(cert, 'guardado'))
                if 'otro' in request.POST:       # «Guardar y cargar otro»: queda la misma persona y el mismo tipo
                    return redirect(f'{reverse("absence_create")}?employee_id={cert.employee_id}&tipo={cert.leave_type_id}')
                return redirect('attendance_list')
    else:
        form = AbsenceCertificateForm(initial=initial)
    return render(request, 'absences/absence_form.html', {'form': form, 'accion': 'Cargar', 'volver': (reverse('attendance_list'), 'Volver a Novedades')})


@login_required
def absence_update_view(request, pk):
    """Edición de un certificado: si cambia el período o el tipo, las novedades del legajo se corrigen solas."""
    cert = get_object_or_404(AbsenceCertificate.objects.select_related('employee', 'leave_type'), pk=pk)
    if request.method == 'POST':
        form = AbsenceCertificateForm(request.POST, request.FILES, instance=cert)
        if form.is_valid():
            guardado = _guardar_certificado(request, form)
            if guardado:
                messages.success(request, _mensaje_certificado(guardado, 'actualizado'))
                return redirect(_volver(request, guardado)[0])
    else:
        form = AbsenceCertificateForm(instance=cert)
    return render(request, 'absences/absence_form.html', {'form': form, 'accion': 'Editar', 'certificado': cert,
                                                          'volver': _volver(request, cert)})


@login_required
def absence_delete_view(request, pk):
    """Borra un certificado y las novedades que él generó (las del sistema anterior quedan, sin certificado)."""
    cert = get_object_or_404(AbsenceCertificate.objects.select_related('employee', 'leave_type'), pk=pk)
    if request.method == 'POST':
        generadas = cert.records.filter(auto_generated=True).count()
        volver = _volver(request, cert)[0]
        cert.delete()
        messages.success(request, 'Certificado borrado' + (f' junto con {generadas} novedad{"es" if generadas != 1 else ""} '
                                                            'que había generado.' if generadas else '.'))
        return redirect(volver)
    return render(request, 'absences/absence_confirm_delete.html', {
        'volver': _volver(request, cert), 'certificado': cert, 'generadas': cert.records.filter(auto_generated=True).count(),
        'enlazadas': cert.records.filter(auto_generated=False).count(), 'archivos': cert.documents.count()})


# ==========================================
# 6. NOVEDADES DE ASISTENCIA (todas las personas)
# ==========================================
_CONDICIONES = [
    ('', 'Todas'), ('pendientes', 'Pendientes de certificado'), ('pendientes_total', 'Pendientes: día completo'),
    ('pendientes_parcial', 'Pendientes: parciales'), ('ausencias', 'Ausencias'), ('total', 'Ausencias de día completo'),
    ('parcial', 'Ausencias parciales'), ('tarde', 'Llegadas tarde'), ('temprano', 'Retiros antes de hora'),
    ('comprobante', 'Con comprobante'), ('sin_archivos', 'Ausencias sin archivo'),
]
_MARCAS = {'ausencias': 'absence', 'tarde': 'late_arrival', 'temprano': 'early_departure'}      # condiciones que son de cada día
_ES_TOTAL = Q(leave_type__absence_kind='TOTAL') | Q(leave_type__absence_kind='', leave_type__certificate_reason__gt='')


_ES_PARCIAL = Q(leave_type__absence_kind='PARCIAL')


def _por_condicion(cond):
    """La opción elegida en «Mostrar», como (condición sobre novedades, condición sobre certificados). None si no es válida o si
    es una marca de cada día (`_MARCAS`), que se resuelve aparte."""
    del_certificado = {'pendientes': _PENDIENTE, 'pendientes_total': _PENDIENTE & _ES_TOTAL,
                       'pendientes_parcial': _PENDIENTE & _ES_PARCIAL, 'sin_archivos': _SIN_ARCHIVOS}.get(cond)
    if del_certificado is not None:
        return Q(certificate__in=AbsenceCertificate.objects.filter(del_certificado)), del_certificado
    if cond == 'comprobante':
        return (Exists(AttendanceDocument.objects.filter(record=OuterRef('pk'))) |
                Exists(AbsenceCertificateDocument.objects.filter(certificate=OuterRef('certificate_id'))),
                Exists(AbsenceCertificateDocument.objects.filter(certificate=OuterRef('pk'))) |
                Exists(AttendanceDocument.objects.filter(record__certificate=OuterRef('pk'))))
    if cond == 'total':
        return _ES_TOTAL, _ES_TOTAL
    if cond == 'parcial':
        return _ES_PARCIAL, _ES_PARCIAL
    return None


def _novedades_filtradas(request):
    """Aplica los filtros de la pantalla de novedades a los días (`AttendanceRecord`) y a los certificados.
    Devuelve {'dias', 'certs', 'dias_sin_tipo', 'certs_sin_tipo', 'filtros', 'avisos'}. Lo que está «sin el filtro de tipo»
    sirve para los totales por tipo (si no, al elegir un tipo los otros quedarían en cero). `filtros` trae los valores ya
    limpios (un valor inválido se vacía) y `avisos` los mensajes de fechas mal escritas."""
    filtros = {k: request.GET.get(k, '').replace('\x00', '').strip() for k in ('q', 'tipo', 'motivo', 'desde', 'hasta', 'cond', 'estado')}
    avisos = []
    dias, certs = AttendanceRecord.objects.all(), AbsenceCertificate.objects.all()
    if filtros['q']:
        persona = _q_persona(filtros['q'], 'employee__')
        dias, certs = dias.filter(persona), certs.filter(persona)
    if filtros['estado'] in ('activos', 'bajas'):
        activo = filtros['estado'] == 'activos'
        dias, certs = dias.filter(employee__is_active=activo), certs.filter(employee__is_active=activo)
    # De un certificado interesa que su período toque el rango pedido, aunque empiece antes o termine después.
    en_rango = Q()
    for clave, en_dias, en_certs, nombre in (('desde', 'date__gte', 'end_date__gte', 'Desde'),
                                             ('hasta', 'date__lte', 'start_date__lte', 'Hasta')):
        if filtros[clave]:
            fecha = _fecha(filtros[clave])
            if fecha:
                dias, certs = dias.filter(**{en_dias: fecha}), certs.filter(**{en_certs: fecha})
                en_rango &= Q(**{en_dias: fecha})
            else:
                avisos.append(f'«{nombre}» no es una fecha válida (usá aaaa-mm-dd): se ignoró ese filtro.')
                filtros[clave] = ''
    condicion = _por_condicion(filtros['cond'])
    marca = _MARCAS.get(filtros['cond'])
    if condicion:
        dias, certs = dias.filter(condicion[0]), certs.filter(condicion[1])
    elif not marca:
        filtros['cond'] = ''
    # La marca y el motivo son de cada día: un certificado entra si algún día suyo cumple todo a la vez (también las fechas),
    # así el listado y la exportación dicen lo mismo. Uno sin días (cae en feriados) se busca por su propio motivo.
    del_dia, del_certificado = Q(**{marca: True}) if marca else Q(), None
    if filtros['motivo'] == 'sin':
        del_dia, del_certificado = del_dia & Q(reason__isnull=True), Q(motivo__isnull=True)
    elif _es_id(filtros['motivo']):
        motivo = int(filtros['motivo'])
        del_dia, del_certificado = del_dia & Q(reason_id=motivo), Q(motivo_id=motivo)
    else:
        filtros['motivo'] = ''
    if del_dia:
        dias = dias.filter(del_dia)
        entra = Q(pk__in=AttendanceRecord.objects.filter(del_dia, en_rango, certificate__isnull=False).values('certificate'))
        if del_certificado and not marca:
            entra |= del_certificado & ~Q(Exists(AttendanceRecord.objects.filter(certificate=OuterRef('pk'))))
        certs = certs.filter(entra)
    dias_sin_tipo, certs_sin_tipo = dias, certs
    if filtros['tipo'] == 'sin':
        dias, certs = dias.filter(leave_type__isnull=True), certs.filter(leave_type__isnull=True)
    elif _es_id(filtros['tipo']):
        dias, certs = dias.filter(leave_type_id=int(filtros['tipo'])), certs.filter(leave_type_id=int(filtros['tipo']))
    else:
        filtros['tipo'] = ''
    return {'dias': dias, 'certs': certs, 'dias_sin_tipo': dias_sin_tipo, 'certs_sin_tipo': certs_sin_tipo,
            'filtros': filtros, 'avisos': avisos}


def _renglones(dias, certs):
    """El listado: un renglón por certificado (la ausencia entera, con su período) y uno por cada novedad que no tiene
    certificado. Es una sola consulta de (clase, pk) ordenada por fecha, para poder paginarla; los datos los trae `_armar_renglones`."""
    def columnas(consulta, clase, fecha):
        return (consulta.order_by().annotate(clase=Value(clase), fecha=F(fecha), apellido=F('employee__last_name'),
                                             nombre=F('employee__first_name'))
                .values_list('pk', 'clase', 'fecha', 'apellido', 'nombre'))
    return (columnas(dias.filter(certificate__isnull=True), 0, 'date').union(columnas(certs, 1, 'start_date'), all=True)
            .order_by('-fecha', 'apellido', 'nombre', '-pk'))


def _sin_repetir(textos):
    return list(dict.fromkeys(t for t in textos if t))


def _armar_renglones(claves):
    """Convierte la página de `_renglones` en lo que muestra la plantilla (un dict por renglón, en el mismo orden)."""
    pks = [[pk for pk, clase, *_ in claves if clase == c] for c in (0, 1)]
    sueltas = (AttendanceRecord.objects.select_related('employee', 'leave_type', 'reason').prefetch_related('documents').in_bulk(pks[0]))
    certs = (AbsenceCertificate.objects.select_related('employee', 'leave_type', 'motivo')
             .prefetch_related('documents', Prefetch('records', queryset=AttendanceRecord.objects.order_by('date')
                                                     .select_related('reason').prefetch_related('documents'))).in_bulk(pks[1]))
    salida = []
    for pk, clase, *_ in claves:
        cert = certs.get(pk) if clase else None
        uno = cert or sueltas.get(pk)
        if uno is None:          # se borró justo entre las dos consultas
            continue
        dias = list(cert.records.all()) if cert else [uno]
        archivos = []
        for doc in (list(cert.documents.all()) if cert else []) + [doc for d in dias for doc in d.documents.all()]:
            if doc.file.name not in [a['ruta'] for a in archivos]:
                archivos.append({'ruta': doc.file.name, 'url': doc.file.url, 'nombre': doc.filename(),
                                 'en_pantalla': _en_pantalla(doc.file.name)})
        motivos = [cert.motivo.name] if cert and cert.motivo_id else _sin_repetir(d.reason.name for d in dias if d.reason_id)
        detalles = _sin_repetir(d.reason_detail for d in dias)
        if cert and not motivos and cert.reason:          # historial: solo tiene el motivo de la lista vieja (cuenta como «sin motivo»)
            detalles = detalles or [cert.get_reason_display()]
        observaciones = (cert.observations or '').strip() if cert else ''
        clase = uno.leave_type.clase_ausentismo if cert and uno.leave_type else ''
        implicita = {'absence': clase == 'TOTAL', 'late_arrival': clase and uno.leave_type.marks_late,
                     'early_departure': clase and uno.leave_type.marks_early}      # lo que ya dice el tipo no se repite
        con_horario = [d for d in dias if d.time_in or d.time_out]
        salida.append({
            'pk': pk, 'cert': cert, 'employee': uno.employee, 'tipo': uno.leave_type,
            'color': _color(uno.leave_type.color) if uno.leave_type else '',
            'desde': cert.start_date if cert else uno.date, 'hasta': cert.end_date if cert else uno.date, 'n_dias': len(dias),
            'motivo': ', '.join(motivos), 'detalle': ' · '.join(detalles),
            'horario': con_horario[0] if con_horario else None, 'mas_horarios': len(con_horario) - 1,
            'marcas': {m: not implicita[m] and any(getattr(d, m) for d in dias) for m in implicita},
            # las observaciones de un certificado agrupado ya traen los comentarios de sus días
            'comentario': ' · '.join(_sin_repetir([observaciones] + [d.comments for d in dias if d.comments not in observaciones])),
            'comprobantes': archivos, 'pendiente': bool(cert and not archivos and cert.lleva_comprobante()),
        })
    return salida


def _exportar_novedades(consulta):
    """CSV con las novedades filtradas (una fila por novedad). Se genera en streaming y los textos pasan por `_anti_formula`."""
    consulta = (consulta.select_related('employee', 'leave_type', 'reason')
                .annotate(n_propios=Count('documents', distinct=True), n_del_certificado=Count('certificate__documents', distinct=True))
                .order_by('-date', 'employee__last_name', 'employee__first_name'))
    encabezado = ['Legajo', 'Apellido', 'Nombre', 'Fecha', 'Tipo de novedad', 'Motivo', 'Detalle del motivo', 'Entrada', 'Salida', 'Horas', 'Llegó tarde',
                  'Se retiró antes', 'Ausencia', 'Día laborable', 'Comentario', 'Comprobantes']

    def filas():
        for r in consulta.iterator(chunk_size=2000):
            yield [_anti_formula(r.employee.employee_leg), _anti_formula(r.employee.last_name),
                   _anti_formula(r.employee.first_name), f'{r.date:%d/%m/%Y}',
                   _anti_formula(r.leave_type.name if r.leave_type else ''),
                   _anti_formula(r.reason.name if r.reason_id else ''), _anti_formula(r.reason_detail),
                   f'{r.time_in:%H:%M}' if r.time_in else '', f'{r.time_out:%H:%M}' if r.time_out else '',
                   _anti_formula(r.hours), _si_no(r.late_arrival), _si_no(r.early_departure), _si_no(r.absence),
                   _si_no(r.working_day), _anti_formula(r.comments), max(r.n_propios, r.n_del_certificado)]

    return _csv_respuesta(f'novedades_{timezone.localdate():%Y-%m-%d}.csv', encabezado, filas())


@login_required
def attendance_list_view(request):
    """Novedades y certificados de todo el personal en un solo listado: cada ausencia con su período, su comprobante y si está
    pendiente, junto con las novedades que no llevan certificado. Búsqueda por persona, tipo, motivo, fechas y condición;
    paginado y exportable (la exportación sale con una fila por día, como la planilla que se importa)."""
    f = _novedades_filtradas(request)
    filtros = f['filtros']
    # La misma pantalla exporta lo que se está viendo: `?formato=csv` o `?formato=xlsx` (sin paginar).
    if request.GET.get('formato') == 'csv':
        return _exportar_novedades(f['dias'])
    if request.GET.get('formato') == 'xlsx':
        return novedades_excel.exportar_xlsx(f['dias'])
    hoy = timezone.localdate()
    ini_mes = hoy.replace(day=1)
    ini_anio = datetime.date(hoy.year, 1, 1)
    atajos = [('Este mes', f'desde={ini_mes:%Y-%m-%d}&hasta={hoy:%Y-%m-%d}'),
              ('Este año', f'desde={ini_anio:%Y-%m-%d}&hasta={hoy:%Y-%m-%d}'),
              ('Año pasado', f'desde={hoy.year - 1}-01-01&hasta={hoy.year - 1}-12-31')]
    # Se arman dos juegos de parámetros para los enlaces: uno para los botones de exportar (sin `formato`) y otro
    # para los de cada tipo (sin página, tipo ni formato).
    sin_formato = request.GET.copy()
    sin_formato.pop('formato', None)
    base_formato = sin_formato.urlencode()
    otros = request.GET.copy()
    for k in ('p', 'tipo', 'formato'):
        otros.pop(k, None)
    base_qs = otros.urlencode()
    # Totales por tipo, contando renglones (una ausencia de cinco días es una): coinciden con lo que lista cada tipo al tocarlo.
    por_tipo = {}
    for consulta in (f['dias_sin_tipo'].filter(certificate__isnull=True), f['certs_sin_tipo']):
        for fila in consulta.order_by().values('leave_type_id', 'leave_type__name', 'leave_type__color').annotate(n=Count('pk')):
            ident = fila['leave_type_id'] if fila['leave_type_id'] is not None else 'sin'
            total = por_tipo.setdefault(ident, {
                'id': ident, 'nombre': fila['leave_type__name'] or 'Sin tipo', 'color': _color(fila['leave_type__color']), 'n': 0,
                'activo': str(ident) == filtros['tipo'], 'url': f'?{base_qs + "&" if base_qs else ""}tipo={ident}'})
            total['n'] += fila['n']
    totales = sorted(por_tipo.values(), key=lambda t: (-t['n'], t['nombre']))
    page = _pagina(request, _renglones(f['dias'], f['certs']), 50)
    page.object_list = _armar_renglones(list(page.object_list))
    if request.session.get('novedades_filtros', '') != base_formato:
        request.session['novedades_filtros'] = base_formato          # para volver acá después de editar o borrar
    return render(request, 'attendance/attendance_list.html', {
        'page': page, 'filtros': filtros, 'avisos': f['avisos'], 'sin_p': _sin_p(request), 'tipos': LeaveType.objects.all(),
        'motivos': NoveltyReason.objects.order_by('-active', 'name'), 'condiciones': _CONDICIONES, 'atajos': atajos,
        'totales': totales[:12], 'hay_mas_tipos': len(totales) > 12, 'total_sin_tipo': sum(t['n'] for t in totales),
        'n_dias': f['dias'].count(), 'n_pendientes': AbsenceCertificate.objects.filter(_PENDIENTE).count(), 'base_qs': base_qs,
        'csv_qs': f'{base_formato}&formato=csv' if base_formato else 'formato=csv',
        'xlsx_qs': f'{base_formato}&formato=xlsx' if base_formato else 'formato=xlsx',
        'hay_filtros': any(filtros.values()),
    })


# ==========================================
# 6 bis. CARGA RÁPIDA DE NOVEDADES Y CERTIFICADOS (pantalla tipo planilla: una fila por novedad, con sus comprobantes)
# ==========================================
_MAX_ARCHIVOS_POR_FILA = 10      # tope de comprobantes que se pueden subir en una misma fila de la planilla


def _resolver_persona(texto):
    """La persona que se escribió o se eligió de la lista («499 · Pérez, Ana»): por legajo, legajo anterior, DNI o nombre.
    Devuelve un `Employee` o levanta `certificados.ErrorDeCarga` si no encuentra a nadie o si hay más de una coincidencia
    (nunca adivina: ante la duda pide que se elija de la lista)."""
    t = re.sub(r'\(baja\)', '', texto or '', flags=re.I).strip()
    if not t:
        raise certificados.ErrorDeCarga('Falta la persona.')
    legajo, separador, nombre = (x.strip() for x in t.partition('·'))
    if legajo.upper() == 'S/N':
        legajo = ''
    solo_numero = not separador and ' ' not in t and any(ch.isdigit() for ch in t)
    if legajo and (separador or legajo.replace('-', '').isalnum() and ' ' not in legajo):
        persona = Employee.objects.filter(employee_leg__iexact=legajo).first()
        if persona:
            return persona
        if legajo.isdigit():
            anteriores = set(EmploymentPeriod.objects.filter(employee_leg=legajo).values_list('employee_id', flat=True))
            if len(anteriores) == 1:
                return Employee.objects.get(pk=anteriores.pop())
            if len(legajo) >= 6:
                persona = Employee.objects.filter(dni=legajo).first()
                if persona:
                    return persona
    if solo_numero:
        # un número suelto se acepta solo si es exacto: «49» no puede terminar en el legajo 1049
        raise certificados.ErrorDeCarga(f'No encontré el legajo «{t}». Revisá el número o elegí a la persona de la lista.')
    buscado = (nombre or legajo) if separador else t
    encontrados = list(Employee.objects.filter(_q_persona(buscado.replace(',', ' ')))[:6])
    if len(encontrados) == 1:
        return encontrados[0]
    if not encontrados:
        raise certificados.ErrorDeCarga(f'No encontré a nadie con «{texto.strip()}». Escribí el legajo o elegí de la lista.')
    raise certificados.ErrorDeCarga(f'Hay varias personas con «{texto.strip()}»: escribí el legajo o elegí una de la lista.')


@login_required
def novedades_cargar_view(request):
    """Planilla para cargar muchas novedades seguidas (llegadas tarde, certificados escaneados, vacaciones...).
    Solo arma la pantalla (tipos, motivos y lista de personas); cada fila se guarda después con `novedades_cargar_fila_view`.
    Los tipos de ausentismo (generan certificado) van como «licencias» y el resto como «otros»; los más usados salen primero."""
    tipos = list(LeaveType.objects.filter(active=True).annotate(usos=Count('records')).order_by('-usos', 'name'))
    personas = [{'valor': f'{p.employee_leg or "S/N"} · {p.last_name}, {p.first_name}' + ('' if p.is_active else ' (baja)')}
                for p in Employee.objects.only('employee_leg', 'last_name', 'first_name', 'is_active')
                .order_by('-is_active', 'last_name', 'first_name')]
    return render(request, 'attendance/attendance_load.html', {
        'motivos': NoveltyReason.objects.filter(active=True), 'licencias': [t for t in tipos if t.clase_ausentismo],
        'otros': [t for t in tipos if not t.clase_ausentismo],
        'personas': personas, 'max_mb': settings.SUBIDA_MAX_MB, 'max_archivos': _MAX_ARCHIVOS_POR_FILA,
    })


@login_required
def novedades_cargar_fila_view(request):
    """Guarda UNA fila de la planilla (la pantalla las envía de a una, así cada comprobante sube por separado).
    Responde siempre JSON: `{'ok': True, 'mensaje', 'persona', 'url'}` o `{'ok': False, 'error'}` (con `conflicto` si
    ya había novedades cargadas en esos días y hay que confirmar el reemplazo). Un solo día = «desde» sin «hasta».
    La carga en sí (certificado, novedades y archivos) la hace `certificados.registrar`."""
    from django.http import JsonResponse
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'Método no permitido.'}, status=405)
    datos = request.POST
    try:
        persona = _resolver_persona(datos.get('persona', ''))
        if not _es_id(str(datos.get('tipo', ''))):
            raise certificados.ErrorDeCarga('Elegí el tipo de novedad.')
        tipo = LeaveType.objects.filter(pk=int(datos['tipo']), active=True).first()
        if tipo is None:
            raise certificados.ErrorDeCarga('El tipo de novedad no existe o ya no está en uso.')
        fechas = []
        for clave, rotulo in (('desde', 'desde'), ('hasta', 'hasta')):
            texto = (datos.get(clave) or '').strip()
            if not texto:
                fechas.append(None)
                continue
            try:
                fechas.append(parsear_fecha(texto))
            except ValueError:
                raise certificados.ErrorDeCarga(f'La fecha «{rotulo}» no es válida: «{texto}».')
        desde, hasta = fechas
        if desde is None:
            raise certificados.ErrorDeCarga('Falta la fecha «desde».')
        archivos = request.FILES.getlist('archivos')
        if len(archivos) > _MAX_ARCHIVOS_POR_FILA:
            raise certificados.ErrorDeCarga(f'Son demasiados archivos para una fila (máximo {_MAX_ARCHIVOS_POR_FILA}).')
        motivo = None
        texto_motivo = str(datos.get('motivo', '')).strip()
        if texto_motivo:
            if _es_id(texto_motivo):
                motivo = NoveltyReason.objects.filter(pk=int(texto_motivo), active=True).first()
            if motivo is None:
                raise certificados.ErrorDeCarga('El motivo no existe o ya no está en uso.')
        mensaje = certificados.registrar(persona, tipo, desde, hasta, datos.get('comentario', ''), archivos,
                                         reemplazar=datos.get('reemplazar') in ('1', 'on', 'true'),
                                         motivo=motivo, detalle_motivo=datos.get('detalle_motivo', ''))
    except certificados.ErrorDeCarga as error:
        return JsonResponse({'ok': False, 'error': error.mensaje, 'conflicto': bool(error.conflictos)})
    except ValidationError as error:
        texto = '; '.join(sum(error.message_dict.values(), [])) if hasattr(error, 'message_dict') else ' '.join(error.messages)
        return JsonResponse({'ok': False, 'error': texto})
    except ValueError as error:            # otra persona cargó algo en esos días justo ahora
        return JsonResponse({'ok': False, 'error': str(error)})
    except (IntegrityError, OperationalError):
        return JsonResponse({'ok': False, 'error': 'Otra persona estaba cargando novedades de esa persona al mismo tiempo: probá de nuevo.'})
    return JsonResponse({'ok': True, 'mensaje': mensaje,
                         'persona': f'{persona.last_name}, {persona.first_name}',
                         'url': reverse('employee_section', args=[persona.pk, 'asistencia']) + f'?anio={desde.year}'})


# ==========================================
# 7. VIÁTICOS (lotes de rendición con lo rendido por cada persona)
# ==========================================
@login_required
def expense_list_view(request):
    """Lotes de viáticos con búsqueda (detalle, número de lote o persona) y filtro por fechas. Cada lote muestra sus
    rendiciones, resalta las de la persona buscada y marca si la suma de las filas no coincide con el total del lote."""
    q = request.GET.get('q', '').replace('\x00', '').strip()
    desde, hasta = _fecha(request.GET.get('desde')), _fecha(request.GET.get('hasta'))
    lotes = ExpenseBatch.objects.all()
    if q:
        condicion = Q(detail__sin_tildes__contains=sin_tildes(q)) | Q(items__in=ExpenseReport.objects.filter(_q_persona(q, 'employee__')))
        if q.isdigit():
            condicion |= Q(number=int(q))
        lotes = lotes.filter(condicion).distinct()
    if desde:
        lotes = lotes.filter(date__gte=desde)
    if hasta:
        lotes = lotes.filter(date__lte=hasta)
    suma = ExpenseReport.objects.filter(batch__in=lotes.order_by().values('pk')).aggregate(n=Count('id'), total=Sum('amount'))
    page = _pagina(request, lotes.order_by(F('date').desc(nulls_last=True), '-number').prefetch_related(
        Prefetch('items', queryset=ExpenseReport.objects.select_related('employee')
                 .order_by('employee__last_name', 'employee__first_name'))), 20)
    coinciden = set()
    if q:
        coinciden = set(ExpenseReport.objects.filter(batch__in=[lote.pk for lote in page])
                        .filter(_q_persona(q, 'employee__')).values_list('pk', flat=True))
    for lote in page:
        lote.rendiciones = list(lote.items.all())
        for r in lote.rendiciones:
            r.coincide = r.pk in coinciden
        lote.suma = sum((r.amount for r in lote.rendiciones), 0)
        lote.diferencia = lote.total is not None and lote.total != lote.suma
    return render(request, 'expenses/expense_list.html', {
        'page': page, 'query': q, 'desde': desde.isoformat() if desde else '', 'hasta': hasta.isoformat() if hasta else '',
        'sin_p': _sin_p(request), 'lotes': page.paginator.count, 'rendiciones': suma['n'], 'total': suma['total'],
    })


# ==========================================
# 8. ARCHIVOS SUBIDOS (fotos, documentos, recibos, comprobantes, certificados)
# ==========================================
_VER_EN_PANTALLA = {'application/pdf', 'image/jpeg', 'image/png', 'image/webp'}


def _es_ruta_de_recibos(ruta):
    """True si la ruta (relativa a media) está dentro de legajos/<nro>/recibos/ en cualquier nivel."""
    partes = [p.lower() for p in re.split(r'[\\/]+', ruta) if p]
    return len(partes) > 2 and partes[0] == 'legajos' and CARPETA_RECIBOS in partes[1:-1]


@login_required
def media_view(request, path):
    """Entrega un archivo subido solo a quien inició sesión. Los recibos de sueldo (legajos/<nro>/recibos/...)
    además exigen el permiso «Puede ver recibos de sueldo»."""
    try:
        ruta = safe_join(settings.MEDIA_ROOT, path)
    except SuspiciousFileOperation:
        raise Http404
    es_recibo = _es_ruta_de_recibos(path) or _es_ruta_de_recibos(os.path.relpath(ruta, settings.MEDIA_ROOT))
    if es_recibo and not request.user.has_perm(PERMISO_RECIBOS):
        raise PermissionDenied          # antes de mirar si existe: no se revela qué recibos hay
    # Se chequea también la ruta ya resuelta por si el path trae «..» o alias que apunten a la carpeta de recibos.
    # Los CV de postulantes (cvs/...) son datos personales: solo con acceso a Reclutamiento
    rel = os.path.relpath(ruta, settings.MEDIA_ROOT).replace(os.sep, '/')
    es_cv = rel.lower().startswith('cvs/')
    if es_cv and get_user_role(request.user) is None:
        raise PermissionDenied
    if not os.path.isfile(ruta):
        raise Http404
    # PDF e imágenes se abren en el navegador; todo lo demás se descarga.
    tipo = mimetypes.guess_type(ruta)[0] or 'application/octet-stream'
    en_pantalla = tipo in _VER_EN_PANTALLA
    respuesta = FileResponse(open(ruta, 'rb'), content_type=tipo if en_pantalla else 'application/octet-stream',
                             as_attachment=not en_pantalla, filename=os.path.basename(ruta))
    # documentos del legajo, certificados médicos, recibos y CV: que no queden en la caché de una PC compartida.
    # Solo el logo de la empresa (company/...) se puede guardar un rato.
    respuesta['Cache-Control'] = 'private, max-age=300' if rel.startswith('company/') else 'private, no-store'
    return respuesta
