"""Exportación masiva a Excel (.xlsx): los legajos y todo lo que cuelga de ellos, para revisar, respaldar o migrar.

Una hoja por tabla, con una fila de títulos y una columna de «Nº de legajo» + «DNI» + nombre en las hojas de detalle (así cada
fila se puede volver a enlazar con su persona). Las fechas salen como fechas de Excel (se pueden filtrar y ordenar) y los
números de legajo, DNI y CUIL como texto (no se pierden ceros ni se les da formato de número).

Qué NO va en el Excel: los archivos (documentos, recibos, fotos, comprobantes). Las hojas «Documentos» y «Recibos» listan la ruta
de cada uno dentro de la carpeta de archivos del servidor; los archivos en sí se respaldan copiando esa carpeta.

Los datos reservados (sueldo, banco, salud, beneficiario) y los recibos solo salen para quien tiene el permiso correspondiente.
Se arma con openpyxl en modo «solo escritura»: las filas se van volcando a disco de a poco, sin cargar todo en memoria.
"""
import datetime
import json
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from operator import attrgetter

from django.db.models import F
from django.http import FileResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from puestos.models import CambioPuesto

from .forms import CAMPOS_SENSIBLES
from .models import (AbsenceCertificate, AttendanceRecord, CaseEntry, Employee, EmployeeCase, EmployeeCertification,
                     EmployeeDegree, EmployeeDocument, EmployeeLanguage, EmploymentPeriod, ExpenseReport, FamilyMember,
                     PaySlip, PositionHistory)

TIPO_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_LIMITE_CELDA = 32000          # Excel no admite más de 32 767 caracteres en una celda


@dataclass
class Hoja:
    """Definición de una hoja del Excel: su nombre, qué filas lleva y cómo se calcula cada columna."""
    nombre: str                                    # hasta 31 caracteres, sin [ ] : * ? / \
    consulta: object                               # QuerySet; una fila por objeto
    columnas: list = field(default_factory=list)   # (título, ancho, función objeto -> valor); cada función recibe una fila de `consulta`


# ------------------------------------------------------------------------------------------------
# Valores de celda
# ------------------------------------------------------------------------------------------------
def _celda(ws, valor):
    """Valor de Python -> celda de Excel. Nunca deja que un texto se tome como fórmula ni que un carácter de control rompa el archivo."""
    if valor is None or valor == '':
        return None
    # Según el tipo se elige el formato de celda; los valores de otros tipos (números) pasan tal cual.
    formato = None
    if isinstance(valor, bool):
        valor = 'Sí' if valor else 'No'
    elif isinstance(valor, datetime.datetime):
        if timezone.is_aware(valor):
            valor = timezone.localtime(valor)
        valor, formato = valor.replace(tzinfo=None, microsecond=0), 'DD/MM/YYYY HH:MM'
    elif isinstance(valor, datetime.date):
        formato = 'DD/MM/YYYY'
    elif isinstance(valor, Decimal):
        formato = '#,##0.00'
    elif isinstance(valor, str):
        valor = ILLEGAL_CHARACTERS_RE.sub('', valor)[:_LIMITE_CELDA]
        if valor.startswith('='):                  # openpyxl lo guardaría como fórmula: se fuerza a texto
            celda = WriteOnlyCell(ws, value=valor)
            celda.data_type = 's'
            return celda
        return valor
    if formato is None:
        return valor
    celda = WriteOnlyCell(ws, value=valor)
    celda.number_format = formato
    return celda


_TITULO_FUENTE = Font(bold=True, color='FFFFFF')
_TITULO_RELLENO = PatternFill('solid', fgColor='1F3C88')
_TITULO_ALINEACION = Alignment(vertical='center', wrap_text=True)


def _titulo(ws, texto):
    """Celda de título: negrita, letra blanca sobre azul."""
    celda = WriteOnlyCell(ws, value=texto)
    celda.font, celda.fill, celda.alignment = _TITULO_FUENTE, _TITULO_RELLENO, _TITULO_ALINEACION
    return celda


def _hora(valor):
    """Hora como «HH:MM»; vacío si no hay."""
    return f'{valor:%H:%M}' if valor else ''


def _nombre(objeto):
    """Nombre de un catálogo opcional (área, obra social...) o vacío si no está asignado."""
    return objeto.name if objeto else ''


def _puesto_desde(employee):
    asignado = getattr(employee, 'puesto_asignado', None)
    return asignado.desde if asignado else None


# ------------------------------------------------------------------------------------------------
# Las hojas
# ------------------------------------------------------------------------------------------------
def _persona(obtener):
    """Las cuatro columnas que identifican a la persona en las hojas de detalle; `obtener` saca el legajo de cada fila."""
    return [('Nº de legajo', 11, lambda o: obtener(o).employee_leg), ('DNI', 11, lambda o: obtener(o).dni),
            ('Apellido', 18, lambda o: obtener(o).last_name), ('Nombre', 18, lambda o: obtener(o).first_name)]


def _datos_del_sistema_anterior(patron_reservado, ve_reservados):
    """Columna con el JSON de legacy_data. Si quien exporta no ve datos reservados, se sacan las claves que coinciden con
    `patron_reservado` (columnas viejas de sueldo, banco o salud que se guardaron ahí)."""
    def valor(empleado):
        datos = empleado.legacy_data if isinstance(empleado.legacy_data, dict) else {}
        if not ve_reservados:
            datos = {k: v for k, v in datos.items() if not patron_reservado.search(k)}
        return json.dumps(datos, ensure_ascii=False, default=str, sort_keys=True) if datos else ''
    return valor


def _hojas(empleados, ve_reservados, ve_recibos, patron_reservado):
    """Devuelve la lista de Hoja del libro. La primera es «Legajos»; las demás son detalle de las mismas personas.

    `empleados` ya viene filtrado: las hojas de detalle usan `ids` (una subconsulta) para quedarse con las filas de esas
    personas. Los datos reservados y los recibos solo se agregan si el usuario tiene el permiso.
    """
    ids = empleados.order_by().values('pk')
    de_la_persona = ('employee__last_name', 'employee__first_name')

    legajos = empleados.select_related('puesto_asignado', 'area_rel', 'sector_rel', 'social_work_rel', 'agreement_rel', 'termination_reason_rel')
    if not ve_reservados:
        # defer: ni siquiera se leen de la base los campos sensibles.
        legajos = legajos.defer(*CAMPOS_SENSIBLES)
    columnas = [
        ('Nº de legajo', 12, attrgetter('employee_leg')), ('DNI', 12, attrgetter('dni')), ('CUIL / NIF', 15, attrgetter('cuil')),
        ('Apellido', 20, attrgetter('last_name')), ('Nombre', 20, attrgetter('first_name')),
        ('Correo electrónico', 32, attrgetter('email')), ('Teléfono', 16, attrgetter('phone')),
        ('Celular', 16, attrgetter('mobile_phone')), ('Sexo', 11, lambda e: e.get_sex_display()),
        ('Fecha de nacimiento', 14, attrgetter('birth_date')), ('País de nacimiento', 16, attrgetter('birth_country')),
        ('Estado civil', 14, attrgetter('marital_status')), ('Contacto de emergencia', 30, attrgetter('emergency_contact')),
        ('Calle', 26, attrgetter('street')), ('Número (domicilio)', 10, attrgetter('street_number')),
        ('Piso', 7, attrgetter('floor')), ('Dpto.', 7, attrgetter('apartment')), ('Código postal', 10, attrgetter('postal_code')),
        ('Localidad', 18, attrgetter('city')), ('Provincia', 18, attrgetter('state')),
        ('Puesto / Posición', 26, attrgetter('position')), ('Ocupa el puesto desde', 14, _puesto_desde), ('Área', 20, lambda e: _nombre(e.area_rel)),
        ('Sector', 20, lambda e: _nombre(e.sector_rel)), ('Obra social', 20, lambda e: _nombre(e.social_work_rel)),
        ('Convenio colectivo', 20, lambda e: _nombre(e.agreement_rel)), ('Tipo de contratación', 18, attrgetter('hiring_type')),
        ('Fecha de ingreso', 14, attrgetter('hire_date')), ('Activo (Sí / No)', 10, attrgetter('is_active')),
        ('Fecha de egreso', 14, attrgetter('termination_date')),
        ('Motivo de baja', 22, lambda e: _nombre(e.termination_reason_rel)),
        ('Detalle de la baja', 26, attrgetter('termination_notes')),
        ('Último nivel de estudios', 22, attrgetter('education_level')),
        ('Estudios finalizados', 12, attrgetter('education_completed')), ('Estudia actualmente', 12, attrgetter('studying')),
        ('Tiene registro de conducir', 12, attrgetter('driver_license')), ('Clase de registro', 10, attrgetter('driver_license_class')),
    ]
    if ve_reservados:
        columnas += [(str(Employee._meta.get_field(n).verbose_name), 20, attrgetter(n)) for n in CAMPOS_SENSIBLES]
    columnas += [
        ('Código en el sistema anterior', 14, attrgetter('legacy_id')),
        ('Datos del sistema anterior (JSON)', 40, _datos_del_sistema_anterior(patron_reservado, ve_reservados)),
        ('Alta en el sistema', 16, attrgetter('created_at')),
    ]
    hojas = [Hoja('Legajos', legajos, columnas)]

    persona = _persona(attrgetter('employee'))
    hojas.append(Hoja('Historial de ingresos',
                      EmploymentPeriod.objects.filter(employee__in=ids).select_related('employee', 'termination_reason_rel')
                      .order_by(*de_la_persona, F('hire_date').desc(nulls_last=True)),
                      persona + [('Nº de legajo en ese período', 14, attrgetter('employee_leg')),
                                 ('Fecha de ingreso', 14, attrgetter('hire_date')), ('Fecha de egreso', 14, attrgetter('termination_date')),
                                 ('Motivo de baja', 22, lambda o: _nombre(o.termination_reason_rel)),
                                 ('Detalle de la baja', 26, attrgetter('termination_notes')),
                                 ('Puesto', 24, attrgetter('position')), ('Observaciones', 30, attrgetter('notes'))]))
    hojas.append(Hoja('Cambios de puesto',
                      CambioPuesto.objects.filter(employee__in=ids).select_related('employee').order_by(*de_la_persona, '-registrado', '-id'),
                      persona + [('Qué cambió', 18, lambda o: o.get_tipo_display()), ('Puesto anterior', 28, attrgetter('anterior_nombre')),
                                 ('Desde (anterior)', 14, attrgetter('desde_anterior')), ('Puesto nuevo', 28, attrgetter('nuevo_nombre')),
                                 ('Desde', 14, attrgetter('desde')), ('Registrado', 18, attrgetter('registrado')),
                                 ('Usuario', 20, attrgetter('usuario_nombre')), ('Dónde se cargó', 18, attrgetter('origen'))]))
    # Los que vinieron del sistema anterior.
    hojas.append(Hoja('Historial de puestos',
                      PositionHistory.objects.filter(employee__in=ids).select_related('employee').order_by(*de_la_persona, '-since'),
                      persona + [('Desde', 14, attrgetter('since')), ('Puesto', 28, attrgetter('position'))]))

    familia = persona + [('Apellido y nombre del familiar', 28, attrgetter('full_name')), ('Parentesco', 14, attrgetter('relationship')),
                         ('Fecha de nacimiento', 14, attrgetter('birth_date')), ('Tipo de documento', 12, attrgetter('document_type')),
                         ('Nº de documento', 14, attrgetter('document_number')), ('Vive', 8, attrgetter('alive')),
                         ('Declarado en ANSES', 11, attrgetter('anses'))]
    if ve_reservados:      # como en la ficha: a cargo de la prepaga es un dato de salud
        familia.append(('A cargo en la prepaga / obra social', 14, attrgetter('in_health_plan')))
    hojas.append(Hoja('Grupo familiar', FamilyMember.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, 'order'), familia))
    hojas.append(Hoja('Títulos', EmployeeDegree.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, 'title'),
                      persona + [('Título', 34, attrgetter('title')), ('Institución', 30, attrgetter('institution'))]))
    hojas.append(Hoja('Certificaciones', EmployeeCertification.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, F('date').desc(nulls_last=True)),
                      persona + [('Certificación', 34, attrgetter('name')), ('Fecha', 14, attrgetter('date'))]))
    hojas.append(Hoja('Idiomas', EmployeeLanguage.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, 'language'),
                      persona + [('Idioma', 18, attrgetter('language')), ('Habla', 8, attrgetter('speaks')),
                                 ('Escribe', 8, attrgetter('writes'))]))

    hojas.append(Hoja('Ausencias', AbsenceCertificate.objects.filter(employee__in=ids).select_related('employee', 'leave_type', 'motivo')
                      .order_by(*de_la_persona, '-start_date'),
                      persona + [('Motivo de la ausencia', 26, lambda o: o.motivo_texto()),
                                 ('Tipo de ausencia', 24, lambda o: _nombre(o.leave_type)),
                                 ('Fecha de inicio', 14, attrgetter('start_date')), ('Fecha de fin', 14, attrgetter('end_date')),
                                 ('Observaciones', 40, attrgetter('observations')), ('Cargado el', 16, attrgetter('created_at'))]))
    hojas.append(Hoja('Novedades', AttendanceRecord.objects.filter(employee__in=ids).select_related('employee', 'leave_type', 'reason')
                      .order_by(*de_la_persona, 'date'),
                      persona + [('Fecha', 12, attrgetter('date')), ('Tipo de novedad', 26, lambda o: _nombre(o.leave_type)),
                                 ('Motivo', 22, lambda o: _nombre(o.reason)), ('Detalle del motivo', 30, attrgetter('reason_detail')),
                                 ('Entrada', 9, lambda o: _hora(o.time_in)), ('Salida', 9, lambda o: _hora(o.time_out)),
                                 ('Horas', 8, attrgetter('hours')), ('Llegó tarde', 9, attrgetter('late_arrival')),
                                 ('Se retiró antes', 9, attrgetter('early_departure')), ('Ausencia', 9, attrgetter('absence')),
                                 ('Día laborable', 9, attrgetter('working_day')), ('Comentario', 36, attrgetter('comments'))]))

    hojas.append(Hoja('Casos', EmployeeCase.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, 'number'),
                      persona + [('Nº de caso', 9, attrgetter('number')), ('Caso', 40, attrgetter('title')),
                                 ('Inicio', 12, attrgetter('opened_on')), ('Abierto', 9, attrgetter('is_open')),
                                 ('Cierre', 12, attrgetter('closed_on'))]))
    hojas.append(Hoja('Anotaciones de casos', CaseEntry.objects.filter(case__employee__in=ids).select_related('case__employee')
                      .order_by('case__employee__last_name', 'case__employee__first_name', 'case__number', 'date'),
                      _persona(lambda o: o.case.employee) + [
                          ('Nº de caso', 9, lambda o: o.case.number), ('Fecha', 16, attrgetter('date')),
                          ('Usuario', 14, attrgetter('user')), ('Detalle', 60, attrgetter('detail'))]))

    hojas.append(Hoja('Viáticos', ExpenseReport.objects.filter(employee__in=ids).select_related('employee', 'batch')
                      .order_by(*de_la_persona, F('date_from').desc(nulls_last=True)),
                      persona + [('Nº de lote', 9, lambda o: o.batch.number), ('Fecha del lote', 13, lambda o: o.batch.date),
                                 ('Detalle del lote', 26, lambda o: o.batch.detail), ('Desde', 12, attrgetter('date_from')),
                                 ('Hasta', 12, attrgetter('date_to')), ('Monto', 14, attrgetter('amount')),
                                 ('Detalle', 36, attrgetter('detail'))]))

    hojas.append(Hoja('Documentos', EmployeeDocument.objects.filter(employee__in=ids).select_related('employee')
                      .order_by(*de_la_persona, 'doc_type', F('document_date').desc(nulls_last=True)),
                      persona + [('Tipo de documento', 22, attrgetter('doc_type')), ('Título', 30, attrgetter('title')),
                                 ('Fecha del documento', 14, attrgetter('document_date')),
                                 ('Nombre original', 30, attrgetter('original_name')),
                                 ('Archivo (ruta en el servidor)', 50, lambda o: o.document.name),
                                 ('Cargado el', 16, attrgetter('uploaded_at'))]))
    if ve_recibos:
        hojas.append(Hoja('Recibos', PaySlip.objects.filter(employee__in=ids).select_related('employee')
                          .order_by(*de_la_persona, F('period').desc(nulls_last=True), 'label'),
                          persona + [('Liquidación', 28, attrgetter('label')), ('Período (mes)', 13, attrgetter('period')),
                                     ('Archivo (ruta en el servidor)', 50, lambda o: o.file.name),
                                     ('Cargado el', 16, attrgetter('uploaded_at'))]))
    return hojas


# ------------------------------------------------------------------------------------------------
# El libro
# ------------------------------------------------------------------------------------------------
def _hoja_de_datos(libro, hoja, total):
    """Agrega al libro la hoja de datos: títulos, anchos, filtro automático y una fila por cada objeto de la consulta."""
    ws = libro.create_sheet(hoja.nombre)
    for i, (_, ancho, _) in enumerate(hoja.columnas, 1):
        ws.column_dimensions[get_column_letter(i)].width = ancho
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(hoja.columnas))}{max(total, 1) + 1}'
    ws.append([_titulo(ws, titulo) for titulo, _, _ in hoja.columnas])
    # iterator() trae las filas de a tandas para no cargar todo en memoria.
    for objeto in hoja.consulta.iterator(chunk_size=1000):
        ws.append([_celda(ws, obtener(objeto)) for _, _, obtener in hoja.columnas])


def _hoja_de_resumen(libro, cantidades, usuario, filtros, ve_reservados, ve_recibos):
    """Primera hoja del libro: quién y cuándo exportó, qué incluye y cuántas filas tiene cada hoja."""
    ws = libro.create_sheet('Exportación')
    ws.column_dimensions['A'].width = 36
    ws.column_dimensions['B'].width = 70
    negrita = Font(bold=True)

    def fila(a, b=None):
        # Una fila «etiqueta en negrita / valor».
        celda = WriteOnlyCell(ws, value=a)
        celda.font = negrita
        ws.append([celda, _celda(ws, b)])

    ws.append([_titulo(ws, 'Exportación de Recursos Humanos'), _titulo(ws, '')])
    fila('Generada el', timezone.now())
    fila('Generada por', usuario)
    fila('Qué incluye', filtros)
    fila('Datos reservados (sueldo, banco, salud)', 'Incluidos' if ve_reservados else 'No incluidos (falta el permiso)')
    fila('Recibos de sueldo (índice)', 'Incluidos' if ve_recibos else 'No incluidos (falta el permiso)')
    ws.append([])
    ws.append([_titulo(ws, 'Hoja'), _titulo(ws, 'Filas')])
    for nombre, cantidad in cantidades.items():
        ws.append([nombre, cantidad])
    ws.append([])
    ws.append(['Los archivos (documentos, recibos, fotos, comprobantes) no van dentro del Excel: las hojas «Documentos» y '
               '«Recibos» listan la ruta de cada uno en la carpeta de archivos del servidor, que se respalda aparte.'])


def armar_libro(empleados, ve_reservados, ve_recibos, usuario, filtros, patron_reservado):
    """Arma el libro de Excel con los legajos de `empleados` (un QuerySet de Employee) y todo lo que cuelga de ellos.
    Devuelve (libro, {nombre de hoja: cantidad de filas})."""
    hojas = _hojas(empleados, ve_reservados, ve_recibos, patron_reservado)
    # Las cantidades se calculan antes: el resumen va primero en el libro y el filtro automático necesita el total de filas.
    cantidades = {hoja.nombre: hoja.consulta.count() for hoja in hojas}
    libro = Workbook(write_only=True)
    _hoja_de_resumen(libro, cantidades, usuario, filtros, ve_reservados, ve_recibos)
    for hoja in hojas:
        _hoja_de_datos(libro, hoja, cantidades[hoja.nombre])
    return libro, cantidades


def respuesta_excel(libro, nombre):
    """El libro como descarga. Se guarda en un archivo temporal (se borra solo al terminar de enviarlo)."""
    temporal = tempfile.TemporaryFile()
    libro.save(temporal)
    temporal.seek(0)
    respuesta = FileResponse(temporal, as_attachment=True, filename=nombre, content_type=TIPO_XLSX)
    respuesta['Cache-Control'] = 'private, no-store'
    return respuesta
