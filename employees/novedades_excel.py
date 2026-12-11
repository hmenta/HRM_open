"""Excel de novedades: la plantilla para completar y la exportación del listado, con LAS MISMAS columnas que lee el importador.

Así una exportación se puede corregir en Excel y volver a subir en «Importar datos» (las filas que no cambian salen «sin cambios»).

Columnas (en este orden): Legajo · Tipo de novedad · Motivo · Desde · Hasta · Tiempo a justificar · Detalle del motivo · Comentario ·
Empleado / Persona. Una fila por día.

Qué se conserva al exportar y volver a importar: persona, tipo, motivo y su detalle, día, comentario y las horas de entrada y salida
(salen como filas «Entrada» y «Salida», que el importador junta con la novedad del mismo día).
Qué NO: el campo «Horas» (hh:mm) de las novedades viejas, el vínculo con el certificado de ausencia, los comprobantes adjuntos y las
novedades que no tienen ni tipo ni marcas (no hay nada que decir de ellas). El Excel no trae «Hasta»: cada día va en su propia fila.
"""
import io
import re

from django.http import FileResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from . import exportar
from .importer import COLUMNAS_NOVEDADES, _tiempo_texto
from .models import LeaveType, NoveltyReason

_FILAS_LISTA = 5000          # hasta dónde se ofrecen las listas desplegables en la plantilla
_ANCHOS = {'employee_leg': 10, 'novelty': 30, 'reason': 28, 'date': 13, 'date_to': 13, 'time': 18, 'reason_detail': 30,
           'observations': 34, 'nombre_completo': 28}
# el tiempo y el legajo van como texto: 0:04 no es «0,0027 días» y 0023 no es 23
_FORMATOS = {'date': 'DD/MM/YYYY', 'date_to': 'DD/MM/YYYY', 'time': '@', 'employee_leg': '@'}
_NEGRITA = Font(bold=True)


def _lista(ws, columna, titulo, nombres):
    """Escribe una lista de valores (título en la fila 1) en una columna de la hoja auxiliar «Listas»; alimenta los desplegables."""
    ws.cell(row=1, column=columna, value=titulo).font = _NEGRITA
    for i, nombre in enumerate(nombres, 2):
        celda = ws.cell(row=i, column=columna, value=nombre)
        celda.data_type = 's'            # sin esto, un nombre que empieza con «=» se guardaría como fórmula


def plantilla_xlsx():
    """El libro de la plantilla (bytes). La hoja «Novedades» queda con los títulos solamente: los ejemplos están en «Instrucciones»
    (así, si alguien no los borra, no se importan por error)."""
    # Hoja «Novedades» (títulos con formato por columna) + hoja oculta «Listas» (opciones de los desplegables)
    # + hoja «Instrucciones» (ayuda por columna y ejemplos).
    libro = Workbook()
    ws = libro.active
    ws.title = 'Novedades'
    relleno = PatternFill('solid', fgColor='DCE6F7')
    for i, campo in enumerate(COLUMNAS_NOVEDADES, 1):
        celda = ws.cell(row=1, column=i, value=campo.etiqueta)
        celda.font, celda.fill = _NEGRITA, relleno
        celda.alignment = Alignment(vertical='center', wrap_text=True)
        columna = ws.column_dimensions[get_column_letter(i)]
        columna.width = _ANCHOS.get(campo.clave, 20)
        if campo.clave in _FORMATOS:
            columna.number_format = _FORMATOS[campo.clave]
    ws.freeze_panes = 'A2'

    tipos = ['Entrada', 'Salida'] + [n for n in LeaveType.objects.filter(active=True).order_by('name').values_list('name', flat=True)]
    motivos = list(NoveltyReason.objects.filter(active=True).order_by('name').values_list('name', flat=True))
    listas = libro.create_sheet('Listas')
    _lista(listas, 1, 'Tipos de novedad', tipos)
    _lista(listas, 2, 'Motivos', motivos)
    listas.sheet_state = 'hidden'
    # Letra de columna de cada campo, para aplicar la validación (desplegable) a la columna correcta.
    letras = {c.clave: get_column_letter(i) for i, c in enumerate(COLUMNAS_NOVEDADES, 1)}
    for clave, columna, cantidad in (('novelty', 'A', len(tipos)), ('reason', 'B', len(motivos))):
        # el rango va sin «=»: así lo guarda Excel (con «=» delante, Excel avisa que el archivo tiene problemas)
        validacion = DataValidation(type='list', formula1=f'Listas!${columna}$2:${columna}${max(cantidad, 1) + 1}',
                                    allow_blank=True, errorStyle='warning', showErrorMessage=True,
                                    errorTitle='Valor fuera de la lista',
                                    error='Ese valor no está en la lista. Si lo dejás, el importador lo crea (tipos) o lo carga como '
                                          'detalle del motivo que pide detalle (motivos), según las opciones que elijas al importar.')
        # errorStyle='warning': avisa pero deja escribir otro valor (el importador sabe qué hacer con los que no están).
        validacion.add(f'{letras[clave]}2:{letras[clave]}{_FILAS_LISTA}')
        ws.add_data_validation(validacion)

    ayuda = libro.create_sheet('Instrucciones', 1)
    ayuda.column_dimensions['A'].width = 24
    for col in 'BCDEFGHI':
        ayuda.column_dimensions[col].width = 22
    ayuda['A1'] = 'Cómo completar la hoja «Novedades»'
    ayuda['A1'].font = Font(bold=True, size=13)
    filas = [(c.etiqueta, c.ayuda or ('Opcional.' if not c.requerido else '')) for c in COLUMNAS_NOVEDADES]
    r = 3
    for etiqueta, texto in filas:
        ayuda.cell(row=r, column=1, value=etiqueta).font = _NEGRITA
        ayuda.cell(row=r, column=2, value=texto)
        r += 1
    r += 1
    ayuda.cell(row=r, column=1, value='Una fila por persona y día (o por período, con «Hasta»). «Tiempo a justificar» es solo un texto '
                                      'que queda en el comentario de la novedad.')
    r += 1
    ayuda.cell(row=r, column=1, value='Dejar vacía una celda no borra lo que ya está cargado.')
    r += 2
    ayuda.cell(row=r, column=1, value='Ejemplos (no están en la hoja «Novedades»: copiá lo que te sirva)').font = _NEGRITA
    r += 1
    for i, campo in enumerate(COLUMNAS_NOVEDADES, 1):
        ayuda.cell(row=r, column=i, value=campo.etiqueta).font = _NEGRITA
    ejemplos = [
        ('23', 'Llegada Tarde', 'Problema de Transporte', '30/10/2026', '', '0:04', '', '', 'Pérez, Ana'),
        ('59', 'Día Completo', 'Cita Médica', '04/11/2026', '', '8:00', '', '', 'Gómez, Luis'),
        ('23', 'Vacaciones', '', '09/11/2026', '13/11/2026', '', '', '', 'Pérez, Ana'),
        ('59', 'Entrada', '', '10/11/2026', '', '08:55', '', '', 'Gómez, Luis'),
    ]
    for ejemplo in ejemplos:
        r += 1
        for i, valor in enumerate(ejemplo, 1):
            celda = ayuda.cell(row=r, column=i, value=valor)
            celda.data_type = 's'
    buffer = io.BytesIO()
    libro.save(buffer)
    return buffer.getvalue()


_TIEMPO_Y_RESTO = re.compile(r'(\d{1,2}:\d{2})(?: · (\S(?:.*\S)?))?')


def separar_tiempo(comentario):
    """Un comentario «H:MM» o «H:MM · resto» -> («H:MM», «resto»): como lo escribiría RRHH, el tiempo en su columna. Es la inversa
    exacta de lo que hace el importador (tiempo · comentario). Si no se puede separar sin cambiar el texto, ('', comentario)."""
    m = _TIEMPO_Y_RESTO.fullmatch(comentario or '')
    if m and _tiempo_texto(m.group(1)) == m.group(1) and '\n' not in comentario and '\r' not in comentario:
        return m.group(1), m.group(2) or ''
    return '', comentario


def _fila(r, tipo, tiempo='', con_motivo=True, comentario=None):
    """Una fila del Excel (en el orden de COLUMNAS_NOVEDADES) para la novedad `r`.

    `tipo` es el nombre del tipo, o «Entrada»/«Salida» para las filas de horario; en esas el motivo y el comentario
    van vacíos (`con_motivo=False`) porque pertenecen a la fila principal del día.
    """
    e = r.employee
    if comentario is None:
        comentario = r.comments if con_motivo else ''
    return [e.employee_leg, tipo, (r.reason.name if r.reason_id else '') if con_motivo else '', r.date, None, tiempo,
            r.reason_detail if con_motivo else '', comentario, f'{e.last_name}, {e.first_name}']


def filas_novedades(consulta):
    """Las filas del Excel: una por novedad con tipo (más una «Entrada» y una «Salida» si tiene horas), o una por marca."""
    consulta = (consulta.select_related('employee', 'leave_type', 'reason')
                .order_by('date', 'employee__last_name', 'employee__first_name', 'pk'))
    for r in consulta.iterator(chunk_size=2000):
        # El importador junta las filas «Entrada»/«Salida» con la novedad del mismo día, por eso se exportan aparte.
        marcas = [(n, h) for n, h in (('Entrada', r.time_in), ('Salida', r.time_out)) if h]
        if r.leave_type_id:
            tiempo, resto = separar_tiempo(r.comments)
            yield _fila(r, r.leave_type.name, tiempo, comentario=resto)
            for nombre, hora in marcas:
                yield _fila(r, nombre, f'{hora:%H:%M}', con_motivo=False)
        else:
            # Sin tipo: solo se exporta si tiene horarios; el motivo y el detalle van en la primera fila nada más.
            for i, (nombre, hora) in enumerate(marcas):
                yield _fila(r, nombre, f'{hora:%H:%M}', con_motivo=(i == 0))


def exportar_xlsx(consulta):
    """Descarga del listado de novedades (el QuerySet ya viene filtrado) con las columnas de la plantilla."""
    libro = Workbook(write_only=True)
    ws = libro.create_sheet('Novedades')
    for i, campo in enumerate(COLUMNAS_NOVEDADES, 1):
        ws.column_dimensions[get_column_letter(i)].width = _ANCHOS.get(campo.clave, 20)
    ws.freeze_panes = 'A2'
    # Libro en modo «solo escritura» (streaming): las columnas y filas fijas se definen antes de agregar filas.
    ws.append([exportar._titulo(ws, c.etiqueta) for c in COLUMNAS_NOVEDADES])
    for fila in filas_novedades(consulta):
        ws.append([exportar._celda(ws, v) for v in fila])
    return exportar.respuesta_excel(libro, f'novedades_{timezone.localdate():%Y-%m-%d}.xlsx')
