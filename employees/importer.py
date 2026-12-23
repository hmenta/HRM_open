"""Importación de datos desde archivos CSV o Excel: leer, asignar columnas, revisar (simulación) y aplicar.

Sirve para migrar el sistema anterior de RRHH. Hay tres tipos de datos:
  · legajos (empleados)               -> modelo Employee
  · certificados de ausencia          -> modelo AbsenceCertificate (sin archivos adjuntos)
  · novedades de asistencia (marcas)  -> modelo AttendanceRecord (una por persona y día)

Flujo completo (las pantallas están en `import_views.py`; cada paso usa lo de este módulo):
  1. SUBIR. `leer_archivo` recibe los bytes y devuelve el texto CSV y una `Lectura` (codificación, delimitador,
     encabezados y filas). Un .xlsx se convierte a CSV (`leer_xlsx`) para que el resto del proceso lea siempre texto.
     El texto, los encabezados y las opciones se guardan en un `ImportJob`; así el archivo original no hace falta después.
  2. COLUMNAS. `sugerir_mapeo` propone qué columna del archivo va a cada `Campo` (usa nombres y alias de CAMPOS_*);
     la persona lo corrige y `validar_mapeo` avisa si falta algo imprescindible.
  3. REVISAR. `planear` llama a `planear_legajos`, `planear_ausencias` o `planear_novedades`, que recorren las filas,
     las convierten y las comparan con la base SIN guardar nada. Devuelven un `Plan` con una `Fila` por registro:
     su estado (nuevo, actualiza, igual, omitida o error), sus errores, avisos y cambios.
  4. IMPORTAR. `aplicar` vuelve a armar el plan y guarda cada fila con `_guardar_legajo`, `_guardar_ausencia` o
     `_guardar_novedad`. Si hubo errores y se pidió «no importar nada», se deshace todo.
  5. RESULTADO. `filas_con_error` y `errores_csv` arman el archivo con las filas a corregir para volver a subirlas.

Principios:
  · Primero se REVISA (planear_*) sin escribir nada; recién después se aplica (aplicar).
  · Se puede volver a importar el mismo archivo sin duplicar: los legajos se reconocen por
    número de legajo, DNI, CUIL o correo; las ausencias por empleado + fechas + motivo.
  · Un dato vacío en el CSV nunca borra un dato que ya está cargado.
  · Los números de fila que se muestran son los del archivo (el encabezado es la fila 1), para que se encuentren fácil.
"""
import codecs
import csv
import datetime
import io
import logging
import re
import unicodedata
import zipfile
from decimal import Decimal
from collections import Counter
from dataclasses import dataclass, field
from functools import partial

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from puestos.asignacion import asignar, error_de_fecha
from puestos.models import Puesto, PuestoAsignado

from . import certificados
from .busqueda import sin_tildes
from .models import (AbsenceCertificate, AttendanceRecord, LeaveType, Area, CollectiveAgreement, Employee, EmploymentPeriod,
                     Holiday, NoveltyReason, Sector, SocialWork, TerminationReasonCatalog)

log = logging.getLogger(__name__)


# =====================================================================================
# Lectura del archivo
# =====================================================================================
class ErrorArchivo(Exception):
    """El archivo no se puede usar (dañado, protegido, demasiado grande...); el mensaje está pensado para mostrárselo a la persona."""


def norm(texto):
    """Minúsculas, sin acentos ni símbolos: 'Nº Legajo' -> 'nolegajo'. Sirve para comparar nombres de columnas."""
    t = unicodedata.normalize('NFKD', str(texto or '')).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]+', '', t)


_PALABRAS_VACIAS = {'de', 'del', 'la', 'el', 'los', 'las'}


def norm_col(texto):
    """Como norm(), pero ignorando «de», «del», «la»...: 'Fecha de Ingreso' y 'Fecha Ingreso' dan lo mismo."""
    t = unicodedata.normalize('NFKD', str(texto or '')).encode('ascii', 'ignore').decode().lower()
    return ''.join(p for p in re.split(r'[^a-z0-9]+', t) if p and p not in _PALABRAS_VACIAS)


def decodificar(crudo):
    """Convierte los bytes del archivo en texto. Devuelve (texto, codificación).
    Prueba UTF-8 (con o sin BOM) y UTF-16 y, si no es UTF-8 válido, asume Windows-1252. Rechaza los Excel y los binarios."""
    if crudo.startswith(_MAGIC_XLSX) or crudo.startswith(_MAGIC_OLE):
        raise ErrorArchivo('Ese archivo es de Excel y no un CSV. Subilo como .xlsx o guardalo como CSV.')
    if crudo.startswith(codecs.BOM_UTF8):
        return crudo[3:].decode('utf-8'), 'utf-8-sig'
    if crudo.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return crudo.decode('utf-16'), 'utf-16'
    if b'\x00' in crudo[:4096]:
        raise ErrorArchivo('El archivo no parece de texto. Guardalo como CSV desde el programa de donde lo exportaste.')
    try:
        return crudo.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError:
        # Las exportaciones de Excel en Windows suelen venir en Windows-1252 (con ñ y acentos)
        return crudo.decode('cp1252', errors='replace'), 'cp1252'


def detectar_delimitador(texto):
    """Elige entre ; , tabulación y | según cuál deja las filas con la misma cantidad de columnas."""
    # Alcanza con mirar las primeras líneas. Gana el separador que más filas deja con el mismo ancho que el encabezado.
    muestra = '\n'.join(texto.splitlines()[:60])
    mejor, mejor_puntaje = ';', (-1, -1)
    for d in (';', ',', '\t', '|'):
        try:
            filas = [f for f in csv.reader(io.StringIO(muestra, newline=''), delimiter=d) if any(c.strip() for c in f)]
        except csv.Error:
            continue
        if not filas or len(filas[0]) < 2:
            continue
        n = len(filas[0])
        puntaje = (sum(1 for f in filas if len(f) == n), n)
        if puntaje > mejor_puntaje:
            mejor, mejor_puntaje = d, puntaje
    return mejor


@dataclass
class Lectura:
    """Resultado de leer un archivo: cómo estaba codificado y separado y qué trae."""
    encoding: str
    delimiter: str
    headers: list
    filas: list          # [(nro de línea, [celdas]), ...] sin el encabezado ni las filas vacías
    hoja: str = ''       # solo en Excel: la hoja que se leyó
    hojas: int = 1       # solo en Excel: cuántas hojas tiene el libro


def leer_csv(texto, delimitador, max_filas):
    """Separa el texto en encabezados y filas. Los números de fila son los del archivo (el encabezado es la 1).
    Saltea las filas totalmente vacías, corta si superan `max_filas` y renombra los encabezados vacíos o repetidos
    («Columna 3», «Nombre (2)») para que cada uno sirva como clave."""
    try:
        lector = csv.reader(io.StringIO(texto, newline=''), delimiter=delimitador)
        encabezado = None
        filas = []
        for celdas in lector:
            if not any(c.strip() for c in celdas):
                continue
            if encabezado is None:
                encabezado = celdas
                continue
            filas.append((lector.line_num, [c.strip() for c in celdas]))
            if len(filas) > max_filas:
                raise ErrorArchivo(f'El archivo tiene más de {max_filas} filas. Dividilo en varios archivos.')
    except csv.Error as e:
        raise ErrorArchivo(f'No pude leer el archivo como CSV: {e}')
    if not encabezado or len(encabezado) < 2:
        raise ErrorArchivo('No encontré columnas. Revisá que la primera fila tenga los nombres de las columnas '
                           'y que estén separadas por «;» o «,».')
    if not filas:
        raise ErrorArchivo('El archivo tiene encabezados pero ninguna fila de datos.')
    # Encabezados únicos: el BOM que pueda quedar se saca y los repetidos se numeran.
    headers, usados = [], Counter()
    for i, h in enumerate(encabezado, 1):
        h = h.replace('﻿', '').strip() or f'Columna {i}'
        usados[h] += 1
        headers.append(h if usados[h] == 1 else f'{h} ({usados[h]})')
    return headers, filas


_MAGIC_XLSX = b'PK\x03\x04'
_MAGIC_OLE = b'\xd0\xcf\x11\xe0'          # .xls viejo (binario) o Excel protegido con contraseña

# límites contra «bombas» ZIP (un .xlsx es un ZIP): ya hay un tope para lo que se sube (IMPORT_MAX_MB)
XLSX_MAX_ENTRADAS = 2000
XLSX_MAX_BYTES = 40 * 1024 * 1024          # todo lo descomprimido
XLSX_MAX_RATIO = 500                        # una entrada de más de 1 MB no puede descomprimirse más de 500 veces
XLSX_MAX_COLUMNAS = 60
XLSX_MAX_VACIAS = 1000                      # tantas filas en blanco seguidas: ahí termina la hoja (lo que haya más abajo se ignora)


def _a_minutos(segundos):
    """Segundos redondeados al minuto más cercano."""
    return int(round(segundos / 60))


def _hmm(minutos):
    """Minutos como «H:MM» (125 -> «2:05»)."""
    return f'{minutos // 60}:{minutos % 60:02d}'


def _es_formato_hora(formato):
    """True si el formato de número de la celda es de hora (h:mm, [h]:mm...) y no de fecha. Así un decimal como 0,25 se lee como 6:00."""
    f = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', '', (formato or '').lower())      # sin textos entre comillas ni [h]
    return 'h' in (formato or '').lower() and 'mm' in f and not re.search(r'[dy]', f)


def _valor_excel(valor, formato=''):
    """Celda de Excel -> texto, como lo escribiría una persona en un CSV: fechas dd/mm/aaaa, horas H:MM, enteros sin «.0»."""
    if valor is None:
        return ''
    if isinstance(valor, bool):
        return 'Sí' if valor else 'No'
    if isinstance(valor, datetime.datetime):
        # Una celda con solo una hora llega como datetime del «día cero» de Excel (1899): se muestra solo la hora.
        if valor.date() in (datetime.date(1899, 12, 30), datetime.date(1899, 12, 31)):       # una hora sola
            return _hmm(_a_minutos(valor.hour * 3600 + valor.minute * 60 + valor.second + valor.microsecond / 1e6))
        return f'{valor:%d/%m/%Y}'
    if isinstance(valor, datetime.date):
        return f'{valor:%d/%m/%Y}'
    if isinstance(valor, datetime.time):
        return _hmm(_a_minutos(valor.hour * 3600 + valor.minute * 60 + valor.second + valor.microsecond / 1e6))
    if isinstance(valor, datetime.timedelta):
        return _hmm(_a_minutos(valor.total_seconds()))
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        if valor != valor or valor in (float('inf'), float('-inf')):
            return ''
        # Una hora en Excel es una fracción de día (0,5 = 12:00); si la celda tiene formato de hora se pasa a H:MM.
        if _es_formato_hora(formato) and 0 <= valor < 100000:
            return _hmm(_a_minutos(valor * 86400))
        if valor == int(valor):
            return str(int(valor))
        return format(Decimal(repr(valor)), 'f')
    if isinstance(valor, Decimal):
        return format(valor, 'f')
    return re.sub(r'\s*[\r\n]+\s*', ' ', str(valor)).strip()


def _leer_hoja(hoja, max_filas):
    """Las filas de una hoja como listas de texto (una lista vacía = fila en blanco). Cuenta solo las filas con contenido
    para el tope, y da por terminada la hoja después de XLSX_MAX_VACIAS filas en blanco seguidas: una celda suelta
    muy abajo (p. ej. con formato) no cuenta como «millones de filas»."""
    filas, ultima_con_datos, nuevas, vacias = [], 0, 0, 0
    for n, fila in enumerate(hoja.iter_rows(max_col=XLSX_MAX_COLUMNAS), 1):
        celdas = [_valor_excel(c.value, getattr(c, 'number_format', '')) for c in fila]
        while celdas and not celdas[-1].strip():
            celdas.pop()
        if celdas:
            nuevas += 1
            vacias = 0
            if nuevas > max_filas + 1:
                texto = f'El archivo tiene más de {max_filas} filas. Dividilo en varios archivos.'
                if n > 2 * nuevas:
                    texto += ' Hay celdas con contenido muy abajo en la hoja: borrá las filas vacías de más.'
                raise ErrorArchivo(texto)
            ultima_con_datos = n
        else:
            vacias += 1
            if vacias > XLSX_MAX_VACIAS:
                break
        filas.append(celdas)
    return filas[:ultima_con_datos]


def _filas_xlsx(crudo, max_filas):
    """(filas, nombre de la hoja, cantidad de hojas) de la primera hoja VISIBLE con datos del .xlsx; las filas son listas de texto
    (una lista vacía = fila en blanco). Nunca evalúa fórmulas. Las hojas ocultas y las de gráficos se saltean."""
    from openpyxl import load_workbook
    # Antes de abrir el libro se revisa el ZIP por dentro (cantidad de partes, tamaño descomprimido, contraseña,
    # proporción de compresión) para no caer en una «bomba» de descompresión.
    try:
        with zipfile.ZipFile(io.BytesIO(crudo)) as z:
            infos = z.infolist()
            if len(infos) > XLSX_MAX_ENTRADAS:
                raise ErrorArchivo('No pude leer el Excel: tiene demasiadas partes internas.')
            if sum(i.file_size for i in infos) > XLSX_MAX_BYTES:
                raise ErrorArchivo('No pude leer el Excel: pesa demasiado una vez descomprimido.')
            for i in infos:
                if i.flag_bits & 0x1:
                    raise ErrorArchivo('No pude leer el Excel: está protegido con contraseña. Guardalo sin contraseña.')
                if i.file_size > 1024 * 1024 and i.file_size > XLSX_MAX_RATIO * max(i.compress_size, 1):
                    raise ErrorArchivo('No pude leer el Excel: el contenido es desproporcionado.')
            if 'xl/workbook.xml' not in z.namelist():
                raise ErrorArchivo('No pude leer el Excel: no es un libro de Excel (.xlsx).')
    except zipfile.BadZipFile:
        raise ErrorArchivo('No pude leer el Excel: el archivo está dañado o no es un .xlsx.')
    try:
        # data_only=True: se leen los valores ya calculados, nunca se ejecutan fórmulas.
        libro = load_workbook(io.BytesIO(crudo), read_only=True, data_only=True)
        try:
            visibles = [h for h in libro.worksheets if getattr(h, 'sheet_state', 'visible') == 'visible']
            if not visibles:
                raise ErrorArchivo('No pude leer el Excel: no tiene hojas con datos.')
            filas, nombre = [], visibles[0].title
            for hoja in visibles:
                filas = _leer_hoja(hoja, max_filas)
                if filas:
                    nombre = hoja.title
                    break
            cantidad = len(libro.worksheets)
        finally:
            libro.close()
    except ErrorArchivo:
        raise
    except Exception:           # openpyxl lanza muchas clases distintas según cómo esté roto el archivo
        log.warning('No pude leer un .xlsx', exc_info=True)
        raise ErrorArchivo('No pude leer el Excel: el archivo está dañado o tiene un formato que no reconozco. '
                           'Probá guardarlo de nuevo como .xlsx o como CSV.')
    # Se vacían las filas de arriba hasta la primera con al menos dos celdas: esa es el encabezado.
    for i, celdas in enumerate(filas):       # un título suelto arriba (p. ej. «Planilla de novedades» combinado) no es el encabezado
        if sum(1 for c in celdas if c.strip()) >= 2:
            break
        filas[i] = []
    return filas, nombre, cantidad


def leer_xlsx(crudo, max_filas):
    """Pasa la primera hoja visible con datos de un .xlsx a texto CSV (separador «;») y lo lee como cualquier CSV.
    Las filas en blanco se conservan como líneas vacías: así el «Fila en el archivo» coincide con el número de fila de Excel."""
    filas_hoja, nombre, cantidad = _filas_xlsx(crudo, max_filas)
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=';', lineterminator='\r\n')
    for celdas in filas_hoja:
        escritor.writerow(celdas)
    texto = salida.getvalue()
    headers, filas = leer_csv(texto, ';', max_filas)
    return texto, Lectura('xlsx', ';', headers, filas, nombre, cantidad)


def leer_archivo(crudo, max_filas):
    """(texto CSV, Lectura). Acepta CSV/texto y Excel .xlsx (que se convierte a CSV: el resto del proceso lee siempre el texto)."""
    if crudo.startswith(_MAGIC_XLSX):
        return leer_xlsx(crudo, max_filas)
    if crudo.startswith(_MAGIC_OLE):
        raise ErrorArchivo('Ese archivo es un Excel viejo (.xls) o está protegido con contraseña. '
                           'Guardalo como .xlsx (sin contraseña) o como CSV.')
    # Es un CSV o un texto: se decodifica, se detecta el separador y se lee.
    texto, codificacion = decodificar(crudo)
    if '\x00' in texto:             # PostgreSQL no guarda el carácter NUL en un texto; en un CSV de verdad no debería haber
        raise ErrorArchivo('El archivo tiene caracteres nulos (bytes 00): no parece un CSV de texto. '
                           'Guardalo de nuevo como CSV desde el programa de donde lo exportaste.')
    delimitador = detectar_delimitador(texto)
    headers, filas = leer_csv(texto, delimitador, max_filas)
    return texto, Lectura(codificacion, delimitador, headers, filas)


# =====================================================================================
# Campos que se pueden importar
# =====================================================================================
@dataclass(frozen=True)
class Campo:
    """Un campo que se puede importar: su clave interna, el rótulo que ve la persona, los nombres alternativos de columna
    (`alias`, ya normalizados con `norm`) con los que se lo reconoce solo, si es obligatorio y un texto de ayuda y de ejemplo
    (el ejemplo sale en la plantilla descargable)."""
    clave: str
    etiqueta: str
    alias: tuple = ()
    requerido: bool = False
    ayuda: str = ''
    ejemplo: str = ''


# Los CAMPOS_* definen qué columnas acepta cada tipo de importación. El orden es el de la plantilla.
CAMPOS_LEGAJO = [
    Campo('employee_leg', 'Nº de legajo', ('legajo', 'nrolegajo', 'numerolegajo', 'nlegajo', 'nolegajo', 'leg', 'nrodelegajo',
                                           'numerodelegajo', 'nodelegajo', 'ndelegajo', 'codigo', 'nroempleado',
                                           'codigoempleado'), ejemplo='1025',
          ayuda='Para reconocer a la persona alcanza con uno: legajo, DNI o CUIL.'),
    Campo('dni', 'DNI', ('documento', 'nrodocumento', 'numerodocumento', 'nrodni', 'nrodedocumento', 'documentodeidentidad'),
          ejemplo='30111222', ayuda='También sirve para reconocer a la persona. Se guardan solo los números (sin puntos).'),
    Campo('cuil', 'CUIL / NIF', ('cuit', 'cuilcuit', 'nif', 'cuilnif'), ejemplo='20-30111222-4',
          ayuda='También sirve para reconocer a la persona.'),
    Campo('first_name', 'Nombre', ('nombres', 'primernombre', 'name', 'firstname'), ejemplo='Ana',
          ayuda='Solo hace falta para dar de alta a alguien nuevo.'),
    Campo('last_name', 'Apellido', ('apellidos', 'lastname', 'surname'), ejemplo='Pérez',
          ayuda='Solo hace falta para dar de alta a alguien nuevo.'),
    Campo('nombre_completo', 'Apellido y nombre (en una sola columna)',
          ('apellidoynombre', 'apellidoynombres', 'apellidonombre', 'nombrecompleto', 'apynom', 'empleado', 'colaborador', 'personal'),
          ayuda='Solo si el archivo no trae apellido y nombre por separado. Formato: «Apellido, Nombre».'),
    Campo('email', 'Correo electrónico', ('mail', 'correo', 'correoelectronico', 'emailcorporativo', 'mailcorporativo',
                                          'correocorporativo'), ejemplo='ana.perez@cronon.com.ar',
          ayuda='Opcional. No se puede repetir entre legajos.'),
    Campo('phone', 'Teléfono', ('tel', 'celular', 'movil', 'telefonodecontacto', 'telefonocontacto', 'telcelular', 'contacto'),
          ejemplo='11 5555-1234'),
    Campo('street', 'Calle', ('domicilio', 'direccion'), ejemplo='Av. Rivadavia'),
    Campo('street_number', 'Número (domicilio)', ('numero', 'nro', 'altura', 'numerocalle', 'nrocalle', 'numerodecalle'), ejemplo='1234'),
    Campo('floor', 'Piso', (), ejemplo='3'),
    Campo('apartment', 'Dpto.', ('dpto', 'depto', 'dto'), ejemplo='B'),
    Campo('postal_code', 'Código postal', ('cp', 'codpostal'), ejemplo='1406'),
    Campo('city', 'Localidad', ('ciudad', 'partido'), ejemplo='CABA'),
    Campo('state', 'Provincia', ('provinciaestado',), ejemplo='Buenos Aires'),
    Campo('position', 'Puesto / Posición', ('puesto', 'cargo', 'posicion', 'funcion', 'categoria', 'tarea'),
          ejemplo='Técnica de laboratorio', ayuda='Tiene que ser uno de los cargados en Puestos.'),
    Campo('position_since', 'Ocupa el puesto desde', ('puestodesde', 'fechapuesto', 'fechadelpuesto', 'fechadepuesto', 'desdepuesto'),
          ejemplo='01/03/2022', ayuda='Hace falta si la persona cambia de puesto.'),
    Campo('area', 'Área', ('departamento', 'gerencia'), ejemplo='Laboratorio',
          ayuda='Si no existe, se puede crear automáticamente.'),
    Campo('sector', 'Sector', ('seccion', 'subarea'), ejemplo='Reparaciones'),
    Campo('social_work', 'Obra social', ('os', 'prepaga', 'cobertura', 'obrasocialprepaga'), ejemplo='OSDE'),
    Campo('agreement', 'Convenio colectivo', ('convenio', 'convenios', 'cct', 'convenioncolectivo'), ejemplo='Comercio 130/75'),
    Campo('hire_date', 'Fecha de ingreso', ('ingreso', 'fechadeingreso', 'fechaingreso', 'fechaalta', 'fechadealta', 'fingreso',
                                            'fecingreso', 'fechainicio'), ejemplo='01/03/2022',
          ayuda='Solo hace falta para dar de alta a alguien nuevo. Formato día/mes/año (también se entiende año-mes-día).'),
    Campo('is_active', 'Activo (Sí / No)', ('activo', 'estado', 'situacion', 'vigente', 'habilitado', 'estadoempleado',
                                            'estadodelempleado'), ejemplo='Sí',
          ayuda='Acepta Sí/No, Activo/Baja, 1/0. Si falta, se toma como activo (o inactivo si hay fecha de egreso).'),
    Campo('termination_date', 'Fecha de egreso', ('egreso', 'fechadeegreso', 'fechaegreso', 'fechabaja', 'fechadebaja', 'fbaja',
                                                  'fecegreso', 'fechafin'), ejemplo=''),
    Campo('termination_reason', 'Motivo de baja', ('motivobaja', 'motivodebaja', 'motivoegreso', 'motivodeegreso', 'causabaja',
                                                   'causadebaja', 'motivo'), ejemplo=''),
]

CAMPOS_AUSENCIA = [
    Campo('employee_leg', 'Nº de legajo', CAMPOS_LEGAJO[0].alias, ejemplo='1025',
          ayuda='Para saber de quién es la ausencia hace falta al menos una de estas columnas: legajo, DNI o correo.'),
    Campo('dni', 'DNI', CAMPOS_LEGAJO[1].alias, ejemplo='30111222'),
    Campo('email', 'Correo electrónico', CAMPOS_LEGAJO[6].alias, ejemplo='ana.perez@cronon.com.ar'),
    Campo('reason', 'Motivo de la ausencia', ('motivo', 'tipo', 'causa', 'tipoausencia', 'motivoausencia', 'tipodeausencia',
                                              'licencia', 'tipolicencia'), ejemplo='Enfermedad',
          ayuda='Se reconoce: enfermedad, familiar, estudio/examen, mudanza. Lo demás queda como «Otro motivo».'),
    Campo('start_date', 'Fecha de inicio', ('desde', 'fechadesde', 'inicio', 'fechadeinicio', 'fechaini', 'fechainicio'),
          requerido=True, ejemplo='10/03/2025'),
    Campo('end_date', 'Fecha de fin', ('hasta', 'fechahasta', 'fin', 'fechadefin', 'fechafinal', 'fechafin'), ejemplo='12/03/2025',
          ayuda='Si falta, se toma como un solo día.'),
    Campo('observations', 'Observaciones', ('observacion', 'detalle', 'comentarios', 'comentario', 'notas', 'obs'),
          ejemplo='Certificado médico'),
]

CAMPOS_NOVEDAD = [   # en el mismo orden que la planilla de RRHH (Legajo, Tipo, Motivo, Desde, Hasta, Tiempo...)
    Campo('employee_leg', 'Legajo', CAMPOS_LEGAJO[0].alias + ('legajo',), ejemplo='1025',
          ayuda='Es lo que mejor reconoce a la persona. También se entiende el DNI o el correo.'),
    Campo('novelty', 'Tipo de novedad', ('novedad', 'novedadainformar', 'novedadainformarmarcas', 'marcas', 'marca',
                                         'tipodenovedad', 'tipo', 'concepto'),
          requerido=True, ejemplo='Llegada Tarde',
          ayuda='Nombre del tipo de novedad (o su código). «Entrada» y «Salida» cargan solo la hora de la marca.'),
    Campo('reason', 'Motivo', ('motivodelanovedad', 'motivonovedad', 'motivo', 'causa', 'razon'), ejemplo='Problema de Transporte',
          ayuda='Opcional. Tiene que ser un motivo de la lista. El motivo que pide detalle (por ejemplo «Otro Motivo») necesita el '
                'texto en la columna «Detalle del motivo». Un motivo que no está en la lista se carga como ese motivo que pide '
                'detalle, con el texto como detalle (o se crea, si activás esa opción).'),
    Campo('date', 'Desde', ('fecha', 'fechanovedad', 'dia', 'fechadelanovedad', 'fechadia', 'desde', 'fechadesde', 'fechainicio'),
          requerido=True, ejemplo='30/10/2026', ayuda='Día de la novedad (o primer día del período). Formato día/mes/año.'),
    Campo('date_to', 'Hasta', ('hasta', 'fechahasta', 'fechafin', 'hastafecha'), ejemplo='',
          ayuda='Opcional. Si es posterior a «Desde», se carga una novedad por cada día hábil del período (sin fines de semana '
                'ni feriados). Vacío: un solo día.'),
    Campo('time', 'Tiempo a justificar', ('tiempo', 'tiempoajustificar', 'tiempohhmm', 'hhmm', 'hora', 'horas', 'horario',
                                          'entradasalida', 'minutos', 'minutosajustificar', 'demora'), ejemplo='0:04',
          ayuda='Es un texto que se guarda en el comentario de la novedad (por ejemplo 0:04 o 8:00). Solo en «Entrada» y «Salida» '
                'es la hora de la marca (hh:mm).'),
    Campo('reason_detail', 'Detalle del motivo', ('detallemotivo', 'detalledelmotivo', 'motivodetalle', 'otromotivo', 'otrosmotivo',
                                                 'motivootro'), ejemplo='',
          ayuda='Obligatorio si el motivo pide detalle (por ejemplo «Otro Motivo»); en los demás es una aclaración opcional.'),
    Campo('observations', 'Comentario', ('observaciones', 'observacion', 'detalle', 'comentarios', 'nota', 'notas', 'obs'),
          ejemplo='', ayuda='Si hay «Tiempo a justificar», el comentario queda «tiempo · comentario».'),
    Campo('nombre_completo', 'Empleado / Persona', ('empleado', 'persona', 'empleadopersona', 'apellidoynombre', 'apellidonombre',
                                                     'nombrecompleto', 'apynom', 'colaborador', 'personal'),
          ejemplo='Pérez, Ana',
          ayuda='Solo se usa para reconocer a la persona si la fila no trae legajo, DNI ni correo (tiene que ser única).'),
    Campo('dni', 'DNI', CAMPOS_LEGAJO[1].alias, ejemplo=''),
    Campo('email', 'Correo electrónico', CAMPOS_LEGAJO[6].alias, ejemplo=''),
]
# las columnas de la planilla y de la plantilla (sin DNI ni correo): la exportación a Excel usa exactamente estas
COLUMNAS_NOVEDADES = [c for c in CAMPOS_NOVEDAD if c.clave not in ('dni', 'email')]

# Tipo de importación (el `kind` del ImportJob) -> sus campos.
TIPOS = {'employees': CAMPOS_LEGAJO, 'absences': CAMPOS_AUSENCIA, 'novelties': CAMPOS_NOVEDAD}

# largos máximos de los campos de texto del legajo (los del modelo)
_LARGOS = {'employee_leg': 50, 'phone': 50, 'street': 150, 'street_number': 20, 'floor': 10, 'apartment': 10,
           'postal_code': 20, 'city': 100, 'state': 100, 'first_name': 100, 'last_name': 100}
_CATALOGOS = {  # clave del CSV -> (modelo, atributo del legajo, etiqueta)
    'area': (Area, 'area_rel', 'Área'),
    'sector': (Sector, 'sector_rel', 'Sector'),
    'social_work': (SocialWork, 'social_work_rel', 'Obra social'),
    'agreement': (CollectiveAgreement, 'agreement_rel', 'Convenio'),
    'termination_reason': (TerminationReasonCatalog, 'termination_reason_rel', 'Motivo de baja'),
}


def sugerir_mapeo(campos, headers):
    """Empareja cada campo con la columna del CSV que más se le parece. Devuelve {clave: nombre de columna}.
    Compara los nombres normalizados (sin tildes, mayúsculas ni símbolos) con la etiqueta, la clave y los alias del campo.
    Cada columna se usa una sola vez. Si el archivo trae nombre y apellido por separado, se descarta «Apellido y nombre»."""
    variantes = {i: {norm(h), norm_col(h)} for i, h in enumerate(headers)}
    usadas, mapeo = set(), {}
    for c in campos:
        claves = {norm(c.etiqueta), norm_col(c.etiqueta), norm(c.clave)} | {norm(a) for a in c.alias}
        for i, n in variantes.items():
            if i not in usadas and n & claves:
                mapeo[c.clave] = headers[i]
                usadas.add(i)
                break
    if 'nombre_completo' in mapeo and ('first_name' in mapeo or 'last_name' in mapeo):
        del mapeo['nombre_completo']
    return mapeo


def validar_mapeo(kind, mapeo, headers):
    """Lista de problemas de la asignación de columnas (vacía si está bien).
    `mapeo` es {clave de campo: nombre de columna}. Pide lo mínimo para reconocer a la persona y los datos obligatorios de cada tipo."""
    problemas = []
    if any(h not in headers for h in mapeo.values()):
        problemas.append('Alguna columna elegida no está en el archivo.')
    usadas = Counter(mapeo.values())
    repetidas = [h for h, n in usadas.items() if n > 1]
    if repetidas:
        problemas.append('La columna «%s» está asignada a más de un campo.' % '», «'.join(repetidas))
    if kind == 'employees':
        # El nombre no se pide: solo hace falta para dar de alta, y eso lo revisa `planear_legajos` fila por fila.
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'cuil', 'email')):
            problemas.append('Asigná al menos el legajo, el DNI o el CUIL: sirven para reconocer a cada persona y no duplicarla.')
    elif kind == 'novelties':
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'email', 'nombre_completo')):
            problemas.append('Asigná el legajo (o el DNI, el correo o el nombre) para saber de quién es cada novedad.')
        if 'date' not in mapeo:
            problemas.append('Falta la fecha de la novedad («Desde»).')
        if 'novelty' not in mapeo:
            problemas.append('Falta la columna «Tipo de novedad».')
    else:
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'email')):
            problemas.append('Asigná el legajo, el DNI o el correo para saber de quién es cada ausencia.')
        if 'start_date' not in mapeo:
            problemas.append('Falta la fecha de inicio de la ausencia.')
    return problemas


def trae_nombres(mapeo, headers, filas):
    """True si alguna fila trae nombre o apellido en las columnas asignadas. Sin eso el archivo no puede dar altas:
    solo sirve para completar legajos que ya existen."""
    columnas = [headers.index(mapeo[k]) for k in ('first_name', 'last_name', 'nombre_completo') if mapeo.get(k) in headers]
    return any(i < len(celdas) and celdas[i].strip() for _nro, celdas in filas for i in columnas)


# =====================================================================================
# Conversión de valores
# =====================================================================================
_FORMATOS_FECHA = ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d', '%d/%m/%y', '%d-%m-%y', '%d.%m.%Y', '%Y/%m/%d', '%d.%m.%y')


def parsear_fecha(texto):
    """Devuelve la fecha o lanza ValueError. Se entiende día/mes/año como se usa en Argentina.
    Se ignora la hora si viene («2025-03-10 08:00»). Un año fuera de 1930-2100 se rechaza (casi seguro es un error de tipeo),
    y un número de cinco cifras se toma como fecha de serie de Excel."""
    t = re.split(r'[ T]', texto.strip())[0]
    for formato in _FORMATOS_FECHA:
        try:
            f = datetime.datetime.strptime(t, formato).date()
        except ValueError:
            continue
        if 1930 <= f.year <= 2100:
            return f
    if re.fullmatch(r'\d{5}', t) and 20000 <= int(t) <= 80000:   # número de serie de Excel
        return datetime.date(1899, 12, 30) + datetime.timedelta(days=int(t))
    raise ValueError(texto)


_SI = {'si', 's', 'activo', 'activa', 'alta', 'vigente', '1', 'true', 'verdadero', 'x', 'yes', 'y', 'habilitado', 'en actividad'}
_NO = {'no', 'n', 'inactivo', 'inactiva', 'baja', 'egresado', 'egresada', '0', 'false', 'falso', 'desvinculado', 'desvinculada',
       'deshabilitado'}


def parsear_activo(texto):
    """Interpreta Sí/No, Activo/Baja, 1/0... como True/False. ValueError si no se entiende."""
    t = unicodedata.normalize('NFKD', texto.strip().lower()).encode('ascii', 'ignore').decode()
    if t in _SI:
        return True
    if t in _NO:
        return False
    raise ValueError(texto)


def solo_digitos(texto):
    """Deja solo los números del texto (para comparar DNI y CUIL sin puntos ni guiones)."""
    return re.sub(r'\D', '', texto or '')


def clave_cuil(texto):
    """Forma comparable de un CUIL: solo los dígitos (o el texto en minúsculas si es algo que no parece un CUIL)."""
    d = solo_digitos(texto)
    return d if len(d) >= 10 else (texto or '').strip().lower()


def formatear_cuil(texto):
    """CUIL de 11 dígitos como «20-30111222-4»; si no tiene 11 dígitos se deja como vino."""
    d = solo_digitos(texto)
    return f'{d[:2]}-{d[2:10]}-{d[10]}' if len(d) == 11 else texto.strip()


# Motivos del modelo de certificados que se reconocen por una parte del texto (ya normalizado: sin tildes ni mayúsculas).
_MOTIVOS = (  # (fragmento del texto, motivo del modelo)
    ('enferm', 'ENFERMEDAD'), ('medic', 'ENFERMEDAD'), ('salud', 'ENFERMEDAD'), ('accident', 'ENFERMEDAD'),
    ('famil', 'FAMILIAR'), ('hij', 'FAMILIAR'), ('estud', 'ESTUDIO'), ('examen', 'ESTUDIO'), ('mudanz', 'MUDANZA'),
)


def interpretar_motivo(texto):
    """(motivo del modelo, si se reconoció). Lo que no se reconoce queda como OTRO.
    Sirve para los certificados de ausencia, que tienen una lista fija de motivos."""
    t = norm(texto)
    if t in ('otro', 'otromotivo', 'otros'):
        return 'OTRO', True
    for fragmento, motivo in _MOTIVOS:
        if fragmento in t:
            return motivo, True
    return 'OTRO', False


# =====================================================================================
# Resultado de la revisión
# =====================================================================================
@dataclass
class Fila:
    """Una fila del archivo ya revisada. `datos` tiene los valores convertidos, listos para guardar; `estado` dice qué pasaría
    con ella. Un período con «Hasta» se abre en varias `Fila` (una por día) que comparten el número de fila del archivo."""
    nro: int
    celdas: list
    estado: str = ''          # nuevo | actualiza | igual | omitida | error
    etiqueta: str = ''
    errores: list = field(default_factory=list)
    avisos: list = field(default_factory=list)
    datos: dict = field(default_factory=dict)       # valores ya convertidos, listos para guardar
    cambios: list = field(default_factory=list)     # para 'actualiza': [(campo, antes, después)]
    id: int | None = None                           # legajo existente (si lo hay)


@dataclass
class Plan:
    """Resultado de la revisión de todo el archivo: las filas, y qué catálogos (áreas, tipos, motivos...) se crearían al aplicar."""
    kind: str
    filas: list
    catalogos_nuevos: dict      # etiqueta -> [nombres que se van a crear]

    def conteo(self):
        """Cantidad de filas por estado y el total, para los contadores de la pantalla de revisión."""
        c = Counter(f.estado for f in self.filas)
        return {k: c.get(k, 0) for k in ('nuevo', 'actualiza', 'igual', 'omitida', 'error')} | {'total': len(self.filas)}


class _Catalogos:
    """Busca nombres de áreas, sectores, obras sociales... sin importar mayúsculas ni acentos."""

    def __init__(self):
        # Se traen todos los catálogos de una vez y se indexan por nombre normalizado.
        self.mapas = {k: {norm(o.name): o for o in m.objects.all()} for k, (m, _a, _e) in _CATALOGOS.items()}
        self.por_id = {k: {o.pk: o.name for o in mapa.values()} for k, mapa in self.mapas.items()}
        self.nuevos = {k: {} for k in _CATALOGOS}          # clave -> {norm: nombre}  (los que faltan; solo en la revisión)
        self.creados = {}                                  # etiqueta -> [nombres]    (los que se crearon al aplicar)

    def existe(self, clave, nombre):
        return norm(nombre) in self.mapas[clave]

    def anotar_nuevo(self, clave, nombre):
        self.nuevos[clave].setdefault(norm(nombre), nombre)

    def obtener(self, clave, nombre, area=None):
        """Devuelve el registro del catálogo; si no existe lo crea (solo se usa al aplicar)."""
        n = norm(nombre)
        if n in self.mapas[clave]:
            return self.mapas[clave][n]
        modelo = _CATALOGOS[clave][0]
        extra = {}
        if clave == 'sector' and area:
            extra['area_rel'] = self.obtener('area', area)
        obj = modelo.objects.create(name=nombre[:100], **extra)
        self.mapas[clave][n] = obj
        self.creados.setdefault(_CATALOGOS[clave][2], []).append(obj.name)
        return obj

    def foto(self):
        """Copia de lo conocido hasta ahora, para `volver_a` si la fila que se está guardando falla."""
        return {k: dict(m) for k, m in self.mapas.items()}, {k: list(n) for k, n in self.creados.items()}

    def volver_a(self, foto):
        """Olvida lo creado desde `foto`: la base ya lo deshizo junto con la fila, y la próxima que lo use lo tiene que crear."""
        self.mapas, self.creados = foto

    def resumen_nuevos(self):
        return {_CATALOGOS[k][2]: sorted(v.values()) for k, v in self.nuevos.items() if v}


def _mensaje_validacion(e):
    """Los errores de un ValidationError de Django como una sola línea de texto."""
    if hasattr(e, 'message_dict'):
        return '; '.join(f'{campo}: {" ".join(msgs)}' for campo, msgs in e.message_dict.items())
    return ' '.join(e.messages)


def _col(headers, mapeo):
    """{clave de campo: posición de su columna en el archivo}, a partir de la asignación elegida."""
    idx = {h: i for i, h in enumerate(headers)}
    return {clave: idx[h] for clave, h in mapeo.items() if h in idx}


def _lector(col, celdas):
    """Devuelve `v(clave)`: el texto de ese campo en la fila (vacío si no se asignó columna o la fila es más corta)."""
    def v(clave):
        i = col.get(clave)
        return celdas[i].strip() if i is not None and i < len(celdas) else ''
    return v


# =====================================================================================
# Legajos
# =====================================================================================
# Campos simples del legajo que se copian tal cual al guardar y que se comparan para detectar cambios.
_CAMPOS_EMPLEADO = ['employee_leg', 'dni', 'cuil', 'first_name', 'last_name', 'email', 'phone', 'street', 'street_number',
                    'floor', 'apartment', 'postal_code', 'city', 'state', 'hire_date', 'is_active',
                    'termination_date']
_ROTULOS = {c.clave: c.etiqueta for c in CAMPOS_LEGAJO}


def _mostrar(valor):
    """Un valor como texto para mostrar en la lista de cambios («—» si está vacío)."""
    if valor is None or valor == '':
        return '—'
    if isinstance(valor, bool):
        return 'Sí' if valor else 'No'
    if isinstance(valor, datetime.date):
        return valor.strftime('%d/%m/%Y')
    if isinstance(valor, datetime.time):
        return valor.strftime('%H:%M')
    return str(valor)


def _indices(empleados, cuil=False):
    """Índices para reconocer a la persona (legajo, DNI, CUIL y correo son únicos).

    `leg_viejo` son los números de legajo de ingresos anteriores (historial de ingresos): apuntan a la persona, que hoy tiene otro.
    """
    por = {'leg': {}, 'dni': {}, 'email': {}, 'leg_viejo': {}}
    if cuil:
        por['cuil'] = {}
    for e in empleados:
        if e['employee_leg']:
            por['leg'][e['employee_leg'].strip().lower()] = e['id']
        if e['dni']:
            por['dni'][solo_digitos(e['dni'])] = e['id']
        if cuil and e['cuil']:
            por['cuil'][clave_cuil(e['cuil'])] = e['id']
        if e['email']:
            por['email'][e['email'].strip().lower()] = e['id']
    for leg, emp_id in EmploymentPeriod.objects.exclude(employee_leg='').values_list('employee_leg', 'employee_id'):
        por['leg_viejo'].setdefault(leg.strip().lower(), emp_id)
    return por


def planear_legajos(headers, filas, mapeo, opciones):
    """Revisa cada fila contra la base de datos sin guardar nada.
    Para cada fila: convierte y valida los datos, reconoce si la persona ya existe (por legajo, DNI, CUIL o correo,
    incluso por un legajo de un ingreso anterior), detecta repetidos dentro del archivo y calcula el estado y los cambios.
    Opciones: `actualizar` (completar los existentes), `crear_catalogos` (áreas, sectores, etc. que falten) y
    `correo_provisorio` (el modelo exige un correo único por legajo)."""
    col = _col(headers, mapeo)
    actualizar = bool(opciones.get('actualizar'))
    crear_catalogos = opciones.get('crear_catalogos', True)
    correo_provisorio = bool(opciones.get('correo_provisorio'))
    cat = _Catalogos()

    existentes = {e['id']: e for e in Employee.objects.values()}
    por = _indices(existentes.values(), cuil=True)
    puestos = {sin_tildes(p.nombre): p for p in Puesto.objects.order_by('-pk')}
    nombres_puestos = dict(Puesto.objects.values_list('pk', 'nombre'))
    asignados = {a.employee_id: a for a in PuestoAsignado.objects.select_related('puesto')}
    vistos = {}      # (campo, valor) -> nro de fila donde ya apareció dentro del archivo
    resultado = []

    for nro, celdas in filas:
        fila = Fila(nro=nro, celdas=celdas)
        resultado.append(fila)
        v = _lector(col, celdas)
        err, avisos, d = fila.errores, fila.avisos, fila.datos

        # --- texto simple ---
        for clave, maximo in _LARGOS.items():
            valor = v(clave)
            if not valor:
                continue
            if len(valor) > maximo:
                err.append(f'«{_ROTULOS[clave]}» supera los {maximo} caracteres.')
            else:
                d[clave] = valor
        nc, nombre_ilegible = v('nombre_completo'), ''
        if nc and not (d.get('first_name') and d.get('last_name')):
            if ',' in nc:
                ap, no = [p.strip() for p in nc.split(',', 1)]
                if ap and no:
                    d.setdefault('last_name', ap[:100])
                    d.setdefault('first_name', no[:100])
            if not (d.get('first_name') and d.get('last_name')):
                nombre_ilegible = f'No pude separar el apellido y el nombre de «{nc}». Usá el formato «Apellido, Nombre».'
        fila.etiqueta = ', '.join(x for x in (d.get('last_name'), d.get('first_name')) if x) or f'Fila {nro}'
        if d.get('employee_leg'):
            fila.etiqueta += f' · legajo {d["employee_leg"]}'

        # --- documentos ---
        if v('dni'):
            dni = solo_digitos(v('dni'))
            if not dni:
                err.append(f'El DNI «{v("dni")}» no tiene números.')
            elif len(dni) > 20:
                err.append('El DNI es demasiado largo.')
            else:
                d['dni'] = dni
                if not 6 <= len(dni) <= 9:
                    avisos.append(f'El DNI {dni} tiene un largo poco común.')
        if v('cuil'):
            d['cuil'] = formatear_cuil(v('cuil'))[:20]
        if v('email'):
            mail = v('email').lower()
            try:
                validate_email(mail)
                if len(mail) > 254:
                    raise ValidationError('largo')
                d['email'] = mail
            except ValidationError:
                err.append(f'El correo «{v("email")}» no es válido.')

        # --- fechas y estado ---
        for clave in ('hire_date', 'termination_date', 'position_since'):
            if v(clave):
                try:
                    d[clave] = parsear_fecha(v(clave))
                except ValueError:
                    err.append(f'«{_ROTULOS[clave]}» no es una fecha válida: «{v(clave)}». Usá día/mes/año.')
        if v('is_active'):
            try:
                d['is_active'] = parsear_activo(v('is_active'))
            except ValueError:
                err.append(f'«Activo» no se entiende: «{v("is_active")}». Usá Sí/No o Activo/Baja.')
        if 'is_active' not in d and d.get('termination_date'):
            d['is_active'] = False
        if d.get('is_active') is False and not d.get('termination_date') and 'termination_date' in col:
            avisos.append('Figura inactivo y no tiene fecha de egreso.')

        # --- puesto: solo los del módulo Puestos (no se crean desde acá) ---
        if v('position'):
            puesto = puestos.get(sin_tildes(v('position')))
            if puesto:
                d['puesto_id'] = puesto.pk
            else:
                avisos.append(f'El puesto «{v("position")[:100]}» no está cargado en Puestos: no se asignó.')
                d.pop('position_since', None)

        # --- catálogos (área, sector, obra social, convenio, motivo de baja) ---
        for clave, (modelo, _attr, etiqueta) in _CATALOGOS.items():
            nombre = v(clave)
            if not nombre:
                continue
            if len(nombre) > 100:
                err.append(f'«{etiqueta}» supera los 100 caracteres.')
            elif cat.existe(clave, nombre):
                d[clave] = nombre
            elif crear_catalogos:
                d[clave] = nombre
                cat.anotar_nuevo(clave, nombre)
            else:
                err.append(f'{etiqueta} «{nombre}» no existe. Creala antes o activá «Crear áreas, sectores y obras sociales que falten».')

        # --- ¿ya existe esa persona? ---
        claves = {
            'leg': d['employee_leg'].lower() if d.get('employee_leg') else '',
            'dni': d.get('dni', ''),
            'cuil': clave_cuil(d['cuil']) if d.get('cuil') else '',
            'email': d.get('email', ''),
        }
        # Un número de legajo de un ingreso anterior también identifica a la persona (que hoy tiene otro número).
        viejo = None
        if claves['leg'] and claves['leg'] not in por['leg'] and claves['leg'] in por['leg_viejo']:
            viejo = por['leg_viejo'][claves['leg']]
        coincide = {por[c][valor] for c, valor in claves.items() if valor and valor in por[c]}
        if viejo:
            coincide.add(viejo)
        if len(coincide) > 1:
            err.append('El legajo, el DNI, el CUIL o el correo coinciden con personas distintas que ya están cargadas.')
        elif coincide:
            fila.id = next(iter(coincide))
            existente = existentes[fila.id]
            fila.etiqueta = f'{existente["last_name"]}, {existente["first_name"]}' + (
                f' · legajo {existente["employee_leg"]}' if existente['employee_leg'] else '')
            if viejo:
                d.pop('employee_leg', None)          # no se le cambia el número actual por el de un ingreso anterior
                avisos.append(f'El legajo {claves["leg"]} es de un ingreso anterior: hoy esa persona tiene el legajo '
                              f'{existente["employee_leg"] or "sin número"}.')
            elif claves['leg'] and claves['leg'] not in por['leg']:
                # legajo nuevo con el DNI/CUIL/correo de alguien que ya está: puede ser un reingreso, pero eso se registra desde la ficha
                err.append(f'Esa persona ya está cargada con el legajo {existente["employee_leg"] or "sin número"}. Si volvió a '
                           'ingresar, registrá el reingreso desde su ficha (queda el historial de ingresos).')

        if nombre_ilegible:
            # A quien ya está cargado se lo reconoce por el legajo, el DNI o el CUIL: el nombre no hace falta y queda como estaba.
            if fila.id:
                d.pop('first_name', None)
                d.pop('last_name', None)
                avisos.append(nombre_ilegible + ' El nombre quedó como estaba.')
            else:
                err.append(nombre_ilegible)

        # --- repetidos dentro del mismo archivo ---
        for c, valor in claves.items():
            if not valor:
                continue
            previa = vistos.get((c, valor))
            if previa:
                nombre_campo = {'leg': 'legajo', 'dni': 'DNI', 'cuil': 'CUIL', 'email': 'correo'}[c]
                err.append(f'El {nombre_campo} se repite: ya aparece en la fila {previa}.')
            else:
                vistos[(c, valor)] = nro

        if err:
            fila.estado = 'error'
            continue
        if fila.id and not actualizar:
            fila.estado = 'omitida'
            avisos.append('Ya está cargada; no se modificó (para actualizarla activá «Actualizar los legajos que ya existen»).')
            continue

        # --- datos obligatorios de un legajo nuevo ---
        if not fila.id and not any(claves.values()) and not (d.get('first_name') or d.get('last_name')):
            err.append('La fila no trae legajo, DNI ni CUIL: no se puede saber de quién es.')
        elif not fila.id and not (d.get('first_name') or d.get('last_name')):
            datos = [f'{rotulo} {d[k]}' for k, rotulo in (('employee_leg', 'legajo'), ('dni', 'DNI'), ('cuil', 'CUIL'), ('email', 'correo')) if d.get(k)]
            err.append(f'No hay nadie cargado con {", ".join(datos)}. Revisá el dato; para dar de alta a alguien nuevo completá '
                       'nombre, apellido y fecha de ingreso.')
        elif not fila.id:
            for clave, texto in (('first_name', 'el nombre'), ('last_name', 'el apellido'), ('hire_date', 'la fecha de ingreso')):
                if not d.get(clave):
                    err.append(f'Falta {texto}.')
            # El correo es opcional; si se pide, se carga uno provisorio para completar después.
            if not d.get('email') and correo_provisorio:
                base = re.sub(r'[^a-z0-9]+', '', (d.get('employee_leg') or d.get('dni') or f'fila{nro}').lower()) or f'fila{nro}'
                d['email'] = f'sin-correo-{base}@cronon.invalid'
                avisos.append('No tiene correo: se cargó uno provisorio para completar después.')

        # --- coherencia de fechas ---
        base = existentes[fila.id] if fila.id else {}
        ingreso = d.get('hire_date') or base.get('hire_date')
        egreso = d.get('termination_date') or base.get('termination_date')
        if ingreso and egreso and egreso < ingreso:
            err.append('La fecha de egreso es anterior a la de ingreso.')
        # Puesto que queda: el del archivo o el que ya tenía. Sin fecha en el archivo se conserva la que tenía ese mismo puesto.
        asignado = asignados.get(fila.id) if fila.id else None
        if 'puesto_id' not in d and asignado and d.get('position_since'):
            d['puesto_id'] = asignado.puesto_id
        if 'puesto_id' in d:
            if asignado and asignado.puesto_id == d['puesto_id']:
                d.setdefault('position_since', asignado.desde)
            elif asignado and not d.get('position_since'):
                err.append('Cambia de puesto: completá «Ocupa el puesto desde».')
            problema = error_de_fecha(d.get('position_since'), ingreso)
            if problema:
                err.append(f'«Ocupa el puesto desde»: {problema[0].lower()}{problema[1:]}')
        elif d.pop('position_since', None) and not v('position'):
            avisos.append('Trae la fecha del puesto pero no el puesto: no se cargó.')
        if err:
            fila.estado = 'error'
            continue

        # --- ¿qué cambia? ---
        if not fila.id:
            fila.estado = 'nuevo'
            continue
        cambios = []
        for clave in _CAMPOS_EMPLEADO:
            if clave in d and d[clave] != '' and d[clave] != base.get(clave):
                cambios.append((_ROTULOS.get(clave, clave), _mostrar(base.get(clave)), _mostrar(d[clave])))
        for clave, (_modelo, attr, etiqueta) in _CATALOGOS.items():
            if clave in d:
                actual = cat.por_id[clave].get(base.get(attr + '_id'))
                if norm(actual or '') != norm(d[clave]):
                    cambios.append((etiqueta, _mostrar(actual), d[clave]))
        if 'puesto_id' in d:
            nuevo = nombres_puestos[d['puesto_id']]
            actual = asignado.puesto.nombre if asignado else base.get('position')
            if not asignado or asignado.puesto_id != d['puesto_id']:
                cambios.append((_ROTULOS['position'], _mostrar(actual), nuevo))
            if d.get('position_since') != (asignado.desde if asignado else None):
                cambios.append((_ROTULOS['position_since'], _mostrar(asignado.desde if asignado else None), _mostrar(d.get('position_since'))))
        fila.cambios = cambios
        fila.estado = 'actualiza' if cambios else 'igual'

    return Plan('employees', resultado, cat.resumen_nuevos())


def _guardar_legajo(fila, cat, usuario=None):
    """Crea o actualiza el legajo de la fila. Los datos vacíos no pisan lo que ya estaba; los catálogos que faltan se crean
    ahora (`cat`). `full_clean` vuelve a validar con las reglas del modelo y puede lanzar ValidationError."""
    d = fila.datos
    emp = Employee.objects.get(pk=fila.id) if fila.id else Employee()
    for clave in _CAMPOS_EMPLEADO:
        if clave in d and d[clave] != '':
            setattr(emp, clave, d[clave])
    for clave, (_m, attr, _e) in _CATALOGOS.items():
        if clave in d:
            setattr(emp, attr, cat.obtener(clave, d[clave], area=d.get('area')))
    emp.full_clean()
    emp.save()
    if d.get('puesto_id'):
        asignar(emp, Puesto.objects.get(pk=d['puesto_id']), d.get('position_since'), usuario, 'Importación')


# =====================================================================================
# Certificados de ausencia
# =====================================================================================
def planear_ausencias(headers, filas, mapeo, opciones):
    """Revisa los certificados de ausencia del archivo sin guardar nada. La persona se reconoce por legajo, DNI o correo.
    Sin fecha de fin se toma un solo día; un motivo que no se reconoce queda como «Otro motivo» (y se copia a las observaciones).
    Un certificado igual a uno ya cargado (persona, fechas y motivo) queda «igual»: así se puede reimportar sin duplicar."""
    col = _col(headers, mapeo)
    existentes = list(Employee.objects.values('id', 'employee_leg', 'dni', 'email', 'last_name', 'first_name'))
    por = _indices(existentes)
    nombres = {e['id']: f'{e["last_name"]}, {e["first_name"]}' for e in existentes}
    ya = set(AbsenceCertificate.objects.values_list('employee_id', 'start_date', 'end_date', 'reason'))
    resultado = []

    for nro, celdas in filas:
        fila = Fila(nro=nro, celdas=celdas)
        resultado.append(fila)
        v = _lector(col, celdas)
        err, avisos, d = fila.errores, fila.avisos, fila.datos

        buscado = {'leg': v('employee_leg').lower(), 'dni': solo_digitos(v('dni')), 'email': v('email').lower()}
        encontrados = {por[c][valor] for c, valor in buscado.items() if valor and valor in por[c]}
        if buscado['leg'] and buscado['leg'] not in por['leg'] and buscado['leg'] in por['leg_viejo']:
            encontrados.add(por['leg_viejo'][buscado['leg']])      # legajo de un ingreso anterior de la persona
        if len(encontrados) > 1:
            err.append('El legajo, el DNI y el correo de la fila son de personas distintas.')
        elif not encontrados:
            dato = v('employee_leg') or v('dni') or v('email')
            err.append(f'No encontré a ningún empleado con «{dato}». Importá primero los legajos.' if dato else
                       'La fila no trae legajo, DNI ni correo.')
        else:
            d['employee_id'] = next(iter(encontrados))
            fila.etiqueta = nombres[d['employee_id']]
        if not fila.etiqueta:
            fila.etiqueta = f'Fila {nro}'

        for clave, rotulo in (('start_date', 'Fecha de inicio'), ('end_date', 'Fecha de fin')):
            if v(clave):
                try:
                    d[clave] = parsear_fecha(v(clave))
                except ValueError:
                    err.append(f'«{rotulo}» no es una fecha válida: «{v(clave)}». Usá día/mes/año.')
        if not v('start_date'):
            err.append('Falta la fecha de inicio.')
        elif 'start_date' in d and 'end_date' not in d and not v('end_date'):
            d['end_date'] = d['start_date']
            avisos.append('No tiene fecha de fin: se tomó como un solo día.')
        if d.get('start_date') and d.get('end_date') and d['end_date'] < d['start_date']:
            err.append('La fecha de fin es anterior a la de inicio.')

        obs = v('observations')
        if v('reason'):
            motivo, reconocido = interpretar_motivo(v('reason'))
            if not reconocido:
                avisos.append(f'No reconocí el motivo «{v("reason")}»: quedó como «Otro motivo» y se copió en las observaciones.')
                obs = f'Motivo original: {v("reason")}' + (f'. {obs}' if obs else '')
        else:
            motivo = 'OTRO'
            avisos.append('No tiene motivo: quedó como «Otro motivo».')
        d['reason'], d['observations'] = motivo, obs

        if err:
            fila.estado = 'error'
            continue
        clave = (d['employee_id'], d['start_date'], d['end_date'], d['reason'])
        if clave in ya:
            fila.estado = 'igual'
            avisos.append('Ya estaba cargada.')
        else:
            ya.add(clave)
            fila.estado = 'nuevo'

    return Plan('absences', resultado, {})


def _guardar_ausencia(fila, _cat):
    """Crea el certificado (sin archivos adjuntos) y, si su tipo de novedad es conocido, genera las novedades del legajo."""
    d = fila.datos
    cert = AbsenceCertificate(employee_id=d['employee_id'], reason=d['reason'], start_date=d['start_date'],
                              end_date=d['end_date'], observations=d['observations'] or None,
                              leave_type=certificados.tipo_por_defecto(d['reason']))
    cert.full_clean()
    cert.save()
    if cert.leave_type_id:        # igual que desde la pantalla: el certificado deja sus novedades en el legajo
        try:
            with transaction.atomic():
                certificados.sincronizar(cert)
        except ValueError:        # esos días ya tienen otras novedades: el certificado se guarda sin generarlas
            pass


# =====================================================================================
# Novedades de asistencia (marcas)
# =====================================================================================
# Textos de «Tipo de novedad» que no son un tipo sino una marca de reloj: solo cargan la hora de entrada o de salida.
_MARCA_ENTRADA = {'entrada', 'ingreso', 'marcaentrada', 'marcadeentrada', 'marcaingreso'}
_MARCA_SALIDA = {'salida', 'egreso', 'marcasalida', 'marcadesalida', 'marcaegreso'}


def parsear_hora(texto):
    """'9:05', '09:05:30', '09.05', '9h05' -> (horas, minutos). ValueError si no es una hora."""
    m = re.fullmatch(r'(\d{1,3})\s*[:.hH]\s*(\d{2})(?:\s*[:.]\s*\d{2})?\s*(?:hs?\.?)?', (texto or '').strip())
    if not m or int(m.group(2)) > 59:
        raise ValueError(texto)
    return int(m.group(1)), int(m.group(2))


def _n(texto):
    """Un texto sin espacios de más ni saltos de línea, para comparar («a  b » = «a b»)."""
    return ' '.join((texto or '').split())


def _fusionar(actual, nuevo, reemplazar, origen=''):
    """Combina la novedad del archivo con la que ya hay ese día. Devuelve (resultado, error, avisos).
    Es la regla central de la importación de novedades: se usa tanto al revisar como al guardar, para que ambas den lo mismo.

    `actual` y `nuevo` son dict {tipo, tipo_nombre, reason, reason_nombre, reason_detail, time_in, time_out, hours, comments};
    actual es None si no hay nada. Una marca sola (entrada/salida) completa las horas sin tocar el tipo. Un tipo distinto del que
    ya hay se pisa solo si se pidió (y con él se va el motivo viejo). Un motivo o un comentario distinto del que ya hay, también;
    pero una marca nunca da error por el comentario: se conserva el del día y se avisa. Los textos se comparan sin espacios de
    más ni saltos de línea y, si son iguales, queda lo que ya estaba guardado. `origen` es un texto para los mensajes cuando
    el día lo cargó una fila anterior del mismo archivo."""
    avisos = []
    if actual is None:
        return dict(nuevo), None, avisos
    res = dict(actual)
    if nuevo['tipo'] is not None and actual['tipo'] not in (None, nuevo['tipo']):
        # un tipo heredado con equivalente (o el comodín «Ausencia Parcial») se reemplaza sin pedirlo: criterio de RRHH,
        # el archivo trae el Tipo + Motivo real de ese día
        if actual.get('reemplazable'):
            res = dict(nuevo, reemplazable=False)
            for k in ('time_in', 'time_out', 'hours', 'comments', 'reason', 'reason_nombre', 'reason_detail'):
                if not res[k] and actual[k]:
                    res[k] = actual[k]
            return res, None, avisos + [f'Reemplaza la novedad heredada «{actual["tipo_nombre"]}».']
        if not reemplazar:
            return None, 'Ese día ya tiene otra novedad ({}){}. Activá «Reemplazar» para pisarla.'.format(
                actual['tipo_nombre'], origen), avisos
        return dict(nuevo), None, avisos
    es_marca = nuevo['tipo'] is None and (nuevo['time_in'] is not None or nuevo['time_out'] is not None)
    if nuevo['tipo'] is not None:
        res['tipo'], res['tipo_nombre'] = nuevo['tipo'], nuevo['tipo_nombre']
    for k in ('time_in', 'time_out'):
        if nuevo[k] is not None:
            res[k] = nuevo[k]
    if nuevo['hours']:
        res['hours'] = nuevo['hours']
    if _n(nuevo['comments']):
        if not _n(actual['comments']):
            res['comments'] = nuevo['comments']
        elif _n(nuevo['comments']) != _n(actual['comments']):
            if es_marca:      # la hora se carga igual: el comentario del día manda
                avisos.append(f'El día ya tiene comentario («{actual["comments"]}»): se conserva; el de esta fila no se cargó.')
            elif actual['tipo'] is None and _n(nuevo['comments']).endswith(' · ' + _n(actual['comments'])):
                res['comments'] = nuevo['comments']      # el día tenía solo marcas con ese comentario y ahora llega el tipo (con su tiempo)
            elif not reemplazar:
                # p. ej. se corrigió el tiempo en el Excel exportado: no se pisa sin pedirlo (igual que el tipo y el motivo)
                return None, f'Ese día ya tiene otro comentario («{actual["comments"]}»){origen}. Activá «Reemplazar» para cambiarlo.', avisos
            else:
                res['comments'] = nuevo['comments']
    if nuevo['reason'] is not None:
        detalle_viejo, detalle_nuevo = _n(actual['reason_detail']), _n(nuevo['reason_detail'])
        otro_detalle = bool(detalle_viejo and detalle_nuevo and detalle_viejo != detalle_nuevo)
        if actual['reason'] not in (None, nuevo['reason']) or otro_detalle:
            if not reemplazar:
                viejo = actual['reason_nombre'] + (f' — {actual["reason_detail"]}' if actual['reason_detail'] else '')
                return None, f'Ese día ya tiene otro motivo ({viejo}){origen}. Activá «Reemplazar» para pisarlo.', avisos
            res['reason'], res['reason_nombre'], res['reason_detail'] = nuevo['reason'], nuevo['reason_nombre'], nuevo['reason_detail']
        else:
            res['reason'], res['reason_nombre'] = nuevo['reason'], nuevo['reason_nombre']
            res['reason_detail'] = actual['reason_detail'] if (not detalle_nuevo or detalle_nuevo == detalle_viejo) \
                else nuevo['reason_detail']
    return res, None, avisos


def _estado_actual(r):
    """El AttendanceRecord como el dict que entiende `_fusionar`."""
    from .ausentismo import reemplazable
    return {'tipo': r.leave_type_id, 'tipo_nombre': r.leave_type.name if r.leave_type_id else 'Sin tipo',
            'reemplazable': reemplazable(r.leave_type),
            'reason': r.reason_id, 'reason_nombre': r.reason.name if r.reason_id else '', 'reason_detail': r.reason_detail,
            'time_in': r.time_in, 'time_out': r.time_out, 'hours': r.hours, 'comments': r.comments}


# Rótulos de los campos de una novedad para mostrar qué cambia (lista de cambios de la revisión).
_ROTULOS_NOVEDAD = {'tipo_nombre': 'Tipo de novedad', 'reason_nombre': 'Motivo', 'reason_detail': 'Detalle del motivo',
                    'time_in': 'Entrada', 'time_out': 'Salida', 'hours': 'Horas', 'comments': 'Comentario'}


def _motivo_otros(motivos):
    """El motivo que pide detalle («Otro Motivo», «Otros»...): prefiere el llamado así y que esté en uso. None si no hay ninguno."""
    pide = [m for m in motivos.values() if m.requires_detail]
    return min(pide, key=lambda m: (norm(m.name) not in ('otros', 'otromotivo', 'otro'), not m.active, m.name), default=None)


def _tiempo_texto(texto):
    """El «tiempo a justificar» como texto del comentario: una hora se normaliza a H:MM (00:04 -> 0:04); lo demás queda como vino."""
    try:
        h, m = parsear_hora(texto)
    except ValueError:
        return texto.strip()
    return f'{h}:{m:02d}'


class _Dias:
    """Lo que habría cada día: la base (se trae de una sola vez) más lo que ya anotó el archivo.
    Hace falta porque dos filas del mismo archivo pueden tocar el mismo día de la misma persona (p. ej. entrada y salida):
    la segunda tiene que ver lo que dejó la primera, no solo lo que hay guardado."""

    def __init__(self):
        self.base = {}              # (empleado, día) -> estado guardado
        self.actual = {}            # (empleado, día) -> estado con lo que el archivo fue anotando
        self.del_archivo = set()    # los días que ya cambió una fila del archivo

    def cargar(self, empleados, desde, hasta, trozo=500):
        """Trae de la base las novedades de esas personas entre esas fechas, de a `trozo` personas por consulta
        (evita pasar listas enormes en un `IN`)."""
        empleados = sorted(empleados)
        for i in range(0, len(empleados), trozo):
            consulta = (AttendanceRecord.objects.select_related('leave_type', 'reason')
                        .filter(employee_id__in=empleados[i:i + trozo], date__gte=desde, date__lte=hasta))
            for r in consulta:
                self.base[(r.employee_id, r.date)] = _estado_actual(r)

    def estado(self, clave):
        """El estado actual de (persona, día): lo que anotó el archivo si ya tocó ese día, si no lo guardado (None si no hay nada)."""
        if clave not in self.actual:
            self.actual[clave] = self.base.get(clave)
        return self.actual[clave]


def _revisar_dia(fila, dias, texto, texto_motivo, crear_tipo, crear_motivo, reemplazar, motivos_por_id, varios, problemas_fila=()):
    """Revisa una novedad de un día: la combina con lo que ya hay (y con lo que el archivo anotó antes para ese día).
    `problemas_fila` son los defectos de la fila entera (motivo sin detalle, detalle sin motivo): son errores solo si la fila
    cambia algo; si el día ya está tal cual, quedan como avisos."""
    d, err = fila.datos, fila.errores
    clave = (d['employee_id'], d['date'])
    antes = dias.estado(clave)
    nuevo = {'tipo': d['tipo_id'] if not crear_tipo else ('nuevo', norm(texto)), 'tipo_nombre': d['tipo_nombre'],
             'reason': d['reason_id'] if not crear_motivo else ('nuevo', norm(texto_motivo)),
             'reason_nombre': d['reason_nombre'], 'reason_detail': d['reason_detail'],
             'time_in': d['time_in'], 'time_out': d['time_out'], 'hours': d['hours'], 'comments': d['comments']}
    origen = ' (lo cargó una fila anterior de este archivo)' if clave in dias.del_archivo else ''
    res, problema, avisos = _fusionar(antes, nuevo, reemplazar, origen)
    sin_cambios = not problema and antes is not None and res == antes          # «igual» no se guarda: no hace falta pedirle nada
    errores = [f'{d["date"]:%d/%m/%Y}: {problema}' if varios else problema] if problema else []
    if not problema and not sin_cambios:
        errores = list(problemas_fila)
        pide = motivos_por_id.get(res['reason']) if isinstance(res['reason'], int) else None
        if not errores and pide is not None and pide.requires_detail and not (res['reason_detail'] or '').strip():
            # p. ej. el día ya tenía «Mudanza» sin detalle y después a «Mudanza» se le marcó «Pide detalle»
            errores = [f'Ese día tiene el motivo «{pide.name}», que pide detalle: completá «Detalle del motivo».']
            if varios:
                errores = [f'{d["date"]:%d/%m/%Y}: {errores[0]}']
    if errores:
        fila.estado = 'error'
        err.extend(errores)
    elif sin_cambios:
        fila.estado = 'igual'
        fila.avisos.append('Ya estaba cargada.')
        fila.avisos.extend(f'{m} (el día ya está así: no se cambia nada)' for m in problemas_fila)
        fila.avisos.extend(avisos)
    else:
        fila.estado = 'nuevo' if antes is None else 'actualiza'
        fila.avisos.extend(avisos)
        dias.actual[clave] = res
        dias.del_archivo.add(clave)
        if antes is not None:
            fila.cambios = [(_ROTULOS_NOVEDAD[k], _mostrar(antes[k]), _mostrar(res[k]))
                            for k in ('tipo_nombre', 'reason_nombre', 'reason_detail', 'time_in', 'time_out', 'hours', 'comments')
                            if antes[k] != res[k]]


# Tope de seguridad para que un archivo con períodos largos no genere millones de novedades.
MAX_NOVEDADES = 50000          # novedades (días) que puede abrir un archivo entre todas sus filas


def planear_novedades(headers, filas, mapeo, opciones):
    """Revisa las novedades de asistencia del archivo sin guardar nada. Trabaja en dos pasadas:

    1. Por fila: reconoce a la persona (legajo, DNI, correo o, si no hay nada de eso, el nombre completo), la fecha, el tipo de
       novedad (o una marca de «Entrada»/«Salida»), el tiempo y el motivo. Una fila con «Hasta» se abre en una novedad por
       día hábil (sin fines de semana ni feriados).
    2. Por día: se consulta la base de una sola vez y cada día se combina con lo que ya hay (`_revisar_dia`).

    Opciones: `crear_tipos`, `crear_motivos` (crear los que no existan) y `reemplazar` (pisar tipo, motivo o comentario distintos)."""
    col = _col(headers, mapeo)
    existentes = list(Employee.objects.values('id', 'employee_leg', 'dni', 'email', 'last_name', 'first_name'))
    por = _indices(existentes)
    nombres = {e['id']: f'{e["last_name"]}, {e["first_name"]}' for e in existentes}
    por_nombre = {}
    for e in existentes:
        for variante in (f'{e["last_name"]} {e["first_name"]}', f'{e["first_name"]} {e["last_name"]}'):
            por_nombre.setdefault(norm(variante), set()).add(e['id'])
    # Los tipos se buscan por nombre y por código. Si hay dos que solo difieren en tildes o mayúsculas, el nombre exacto tiene prioridad.
    tipos, tipos_exactos = {}, {}          # por nombre sin mayúsculas ni acentos / por nombre tal cual (el exacto gana), y por código
    catalogo_tipos = list(LeaveType.objects.order_by('pk'))
    for t in catalogo_tipos:
        tipos.setdefault(norm(t.name), t)
        tipos_exactos.setdefault(t.name, t)
    for t in catalogo_tipos:
        if t.code is not None:
            tipos.setdefault(str(t.code), t)
    tipos_por_pk = {t.pk: t for t in catalogo_tipos}
    feriados = set(Holiday.objects.filter(active=True).values_list('date', flat=True))      # una sola consulta para todo el archivo
    motivos = {norm(m.name): m for m in NoveltyReason.objects.all()}
    motivos_por_id = {m.pk: m for m in motivos.values()}
    otros = _motivo_otros(motivos)
    crear = bool(opciones.get('crear_tipos', True))
    crear_motivos = bool(opciones.get('crear_motivos', False))
    nuevos_motivos = {}
    reemplazar = bool(opciones.get('reemplazar'))
    nuevos_tipos = {}
    pendientes = []      # lo que se revisa día por día cuando ya se leyó todo el archivo (así la base se consulta de una vez)
    total_dias = 0
    resultado = []

    for nro, celdas in filas:
        fila = Fila(nro=nro, celdas=celdas)
        resultado.append(fila)
        v = _lector(col, celdas)
        err, avisos, d = fila.errores, fila.avisos, fila.datos
        problemas_fila = []      # defectos de la fila que solo importan si la fila cambia algo (ver _revisar_dia)
        d['reemplazar'] = reemplazar

        # --- quién es la persona (si legajo, DNI y correo apuntan a personas distintas, es un error)
        buscado = {'leg': v('employee_leg').lower(), 'dni': solo_digitos(v('dni')), 'email': v('email').lower()}
        encontrados = {por[c][valor] for c, valor in buscado.items() if valor and valor in por[c]}
        if buscado['leg'] and buscado['leg'] not in por['leg'] and buscado['leg'] in por['leg_viejo']:
            encontrados.add(por['leg_viejo'][buscado['leg']])
        dato = v('employee_leg') or v('dni') or v('email')
        if len(encontrados) > 1:
            err.append('El legajo, el DNI y el correo de la fila son de personas distintas.')
        elif encontrados:
            d['employee_id'] = next(iter(encontrados))
        elif not dato and v('nombre_completo'):
            candidatos = por_nombre.get(norm(v('nombre_completo')), set())
            if len(candidatos) == 1:
                d['employee_id'] = next(iter(candidatos))
            else:
                err.append(f'No pude reconocer a «{v("nombre_completo")}» por el nombre ' +
                           ('(hay más de una persona así): usá el legajo.' if candidatos else '(no hay nadie con ese nombre).'))
        else:
            err.append(f'No encontré a ningún empleado con «{dato}». Importá primero los legajos.' if dato else
                       'La fila no trae legajo, DNI, correo ni nombre.')
        fila.etiqueta = nombres.get(d.get('employee_id')) or f'Fila {nro}'

        # --- fechas
        if not v('date'):
            err.append('Falta la fecha («Desde»).')
        else:
            try:
                d['date'] = parsear_fecha(v('date'))
            except ValueError:
                err.append(f'«Desde» no es una fecha válida: «{v("date")}». Usá día/mes/año.')
        hasta = None
        if v('date_to'):
            try:
                hasta = parsear_fecha(v('date_to'))
            except ValueError:
                err.append(f'«Hasta» no es una fecha válida: «{v("date_to")}». Usá día/mes/año.')
            else:
                if d.get('date') and hasta < d['date']:
                    err.append('«Hasta» es anterior a «Desde».')

        # --- qué novedad es y qué significa el tiempo
        texto = v('novelty')
        tipo, marca, motivo_equivalente = None, None, None
        if not texto:
            err.append('Falta la novedad a informar.')
        else:
            tipo = tipos_exactos.get(texto) or tipos.get(norm(texto))        # el catálogo gana a las palabras «Entrada» y «Salida»
            if tipo is not None and tipo.replaced_by_id in tipos_por_pk:
                # tipo unificado: se carga como el vigente (y con su motivo si la fila no trae uno)
                motivo_equivalente = tipo.replaced_reason_id
                avisos.append(f'«{texto}» se carga como «{tipos_por_pk[tipo.replaced_by_id].name}»' +
                              (f' con el motivo «{tipo.replaced_reason.name}»' if motivo_equivalente and not v('reason') else '') + '.')
                tipo = tipos_por_pk[tipo.replaced_by_id]
            if tipo is not None:
                pass
            elif norm(texto) in _MARCA_ENTRADA:
                marca = 'in'
            elif norm(texto) in _MARCA_SALIDA:
                marca = 'out'
            elif crear:
                nuevos_tipos.setdefault(norm(texto), texto[:100])
            else:
                err.append(f'No existe el tipo de novedad «{texto}».')
        crear_tipo = bool(texto) and marca is None and tipo is None and crear
        d['tipo_id'] = tipo.pk if tipo else None
        d['tipo_nombre'] = tipo.name if tipo else (texto[:100] if marca is None else '')
        d['crear_tipo'] = crear_tipo

        d['time_in'] = d['time_out'] = None
        d['hours'] = ''
        comentario = v('observations')
        if marca:         # en las marcas el tiempo es la hora de la entrada o de la salida
            try:
                h, m = parsear_hora(v('time')) if v('time') else (None, None)
            except ValueError:
                err.append(f'«Tiempo a justificar» no es una hora válida: «{v("time")}». Usá hh:mm.')
            else:
                if h is None:
                    err.append(f'La marca de {"entrada" if marca == "in" else "salida"} necesita la hora en «Tiempo a justificar».')
                elif h > 23:
                    err.append(f'La hora «{v("time")}» no puede ser de 24 horas o más.')
                else:
                    d['time_out' if marca == 'out' else 'time_in'] = datetime.time(h, m)
        elif v('time'):   # en el resto es el tiempo a justificar: va al comentario (0:04, 8:00, «46 min»...)
            comentario = _tiempo_texto(v('time')) + (f' · {comentario}' if comentario else '')
        d['comments'] = comentario[:200]

        # --- motivo (y su detalle)
        texto_motivo, detalle = v('reason'), v('reason_detail')
        motivo, crear_motivo, aviso_motivo = None, False, ''
        if not texto_motivo and motivo_equivalente in motivos_por_id:
            motivo = motivos_por_id[motivo_equivalente]
        elif not texto_motivo:
            if detalle:
                problemas_fila.append('Hay detalle del motivo pero falta el motivo.')
        else:
            motivo = motivos.get(norm(texto_motivo))
            if motivo is None and crear_motivos:
                crear_motivo = True
                nuevos_motivos.setdefault(norm(texto_motivo), texto_motivo[:100])
                aviso_motivo = f'El motivo «{texto_motivo}» no existe: se va a crear.'
            elif motivo is None and otros is not None:
                motivo = otros
                detalle = f'{texto_motivo} — {detalle}'[:200] if detalle else texto_motivo[:200]
                aviso_motivo = f'«{texto_motivo}» no está en la lista de motivos: se carga como «{otros.name}» con ese texto como detalle.'
            elif motivo is None:
                err.append(f'No existe el motivo «{texto_motivo}» y no hay un motivo que pida detalle (por ejemplo «Otro Motivo») para cargarlo como detalle.')
            if motivo is not None and not motivo.active:
                avisos.append(f'El motivo «{motivo.name}» figura como fuera de uso.')
            if motivo is not None and motivo.requires_detail and not detalle:
                problemas_fila.append(f'El motivo «{motivo.name}» necesita el detalle (columna «Detalle del motivo»).')
        d['reason_id'] = motivo.pk if motivo else None
        d['reason_nombre'] = motivo.name if motivo else (texto_motivo[:100] if crear_motivo else '')
        d['reason_detail'] = detalle[:200]
        d['crear_motivo'] = crear_motivo

        # --- período: los días hábiles que abarca (o el día único)
        if not err and hasta is not None and hasta > d['date']:
            if marca:
                err.append('Las marcas de entrada y salida van de a un día.')
            elif (hasta - d['date']).days > certificados.MAX_DIAS:
                err.append('El período es demasiado largo: revisá el año.')
            else:
                dias = certificados.dias_del_periodo(d['date'], hasta, feriados)
                if not dias:
                    err.append('Todos los días del período son feriados o fin de semana: no hay días hábiles para cargar la novedad. '
                               'Si corresponde, cargala día por día.')
        else:
            dias = [d.get('date')]
        if err:
            err.extend(problemas_fila)
            fila.estado = 'error'
            continue
        if total_dias + len(dias) > MAX_NOVEDADES:
            err.append(f'El archivo genera demasiadas novedades (más de {MAX_NOVEDADES:,}): dividilo por fechas.'.replace(',', ' '))
            fila.estado = 'error'
            continue
        total_dias += len(dias)

        # una fila con período se abre en una novedad por día (mismo número de fila): cada una se revisa y se aplica sola
        varios = len(dias) > 1
        if varios:
            fila.etiqueta = f'{fila.etiqueta} · {dias[0]:%d/%m/%Y}'
        grupo = [fila] + [Fila(nro=nro, celdas=celdas, etiqueta=f'{nombres[d["employee_id"]]} · {dia:%d/%m/%Y}',
                               datos=dict(d, date=dia)) for dia in dias[1:]]
        resultado.extend(grupo[1:])
        pendientes.append((grupo, dias, texto, texto_motivo, crear_tipo, crear_motivo, tipo, aviso_motivo, problemas_fila))

    # --- segunda pasada: cada día, contra lo que ya hay (una consulta por cada 500 personas) y lo que anotó el archivo
    dias_estado = _Dias()
    if pendientes:
        fechas = [dia for _g, dias, *_resto in pendientes for dia in dias]
        dias_estado.cargar({g[0].datos['employee_id'] for g, *_resto in pendientes}, min(fechas), max(fechas))
    for grupo, dias, texto, texto_motivo, crear_tipo, crear_motivo, tipo, aviso_motivo, problemas_fila in pendientes:
        varios = len(dias) > 1
        for f_dia, dia in zip(grupo, dias):
            f_dia.datos['date'] = dia
            _revisar_dia(f_dia, dias_estado, texto, texto_motivo, crear_tipo, crear_motivo, reemplazar, motivos_por_id, varios,
                         problemas_fila)
        if varios:
            grupo[0].avisos.insert(0, f'Período de {len(dias)} días hábiles ({dias[0]:%d/%m/%Y} al {dias[-1]:%d/%m/%Y}): '
                                      'se carga una novedad por día.')
        if crear_tipo and grupo[0].estado != 'error':
            grupo[0].avisos.append(f'El tipo de novedad «{texto}» no existe: se va a crear.')
        if tipo is not None and not tipo.active:
            grupo[0].avisos.append(f'El tipo «{tipo.name}» figura como fuera de uso.')
        if aviso_motivo and grupo[0].estado != 'error':
            grupo[0].avisos.append(aviso_motivo)
    nuevos = {}
    if nuevos_tipos:
        nuevos['Tipo de novedad'] = sorted(nuevos_tipos.values())
    if nuevos_motivos:
        nuevos['Motivo de novedad'] = sorted(nuevos_motivos.values())
    return Plan('novelties', resultado, nuevos)


def _guardar_novedad(fila, cat):
    """Guarda la novedad de UN día de la fila. Crea el tipo o el motivo si hacía falta (y estaba permitido) y combina con la
    novedad existente con `_fusionar` (la misma regla que en la revisión; si ahora hay un conflicto lanza ValidationError)."""
    d = fila.datos
    tipo = None
    if d['tipo_id']:
        tipo = LeaveType.objects.get(pk=d['tipo_id'])
    elif d['crear_tipo']:
        # como en la revisión: sin mayúsculas ni acentos («TRÁMITE» = «Tramite»); SQLite no ignora los acentos en iexact
        tipo = next((t for t in LeaveType.objects.all() if norm(t.name) == norm(d['tipo_nombre'])), None)
        if tipo is None:
            tipo = LeaveType.objects.create(name=d['tipo_nombre'])
            cat.creados.setdefault('Tipo de novedad', []).append(tipo.name)
    motivo = None
    if d['reason_id']:
        motivo = NoveltyReason.objects.get(pk=d['reason_id'])
    elif d['crear_motivo']:
        motivo = next((m for m in NoveltyReason.objects.all() if norm(m.name) == norm(d['reason_nombre'])), None)
        if motivo is None:
            motivo = NoveltyReason.objects.create(name=d['reason_nombre'])
            cat.creados.setdefault('Motivo de novedad', []).append(motivo.name)
    r = AttendanceRecord.objects.select_related('leave_type', 'reason').filter(employee_id=d['employee_id'], date=d['date']).first()
    actual = _estado_actual(r) if r else None
    nuevo = {'tipo': tipo.pk if tipo else None, 'tipo_nombre': tipo.name if tipo else '',
             'reason': motivo.pk if motivo else None, 'reason_nombre': motivo.name if motivo else '',
             'reason_detail': d['reason_detail'], 'time_in': d['time_in'],
             'time_out': d['time_out'], 'hours': d['hours'], 'comments': d['comments']}
    res, problema, _avisos = _fusionar(actual, nuevo, d.get('reemplazar'))
    if problema:
        raise ValidationError(problema)
    if r is None:
        r = AttendanceRecord(employee_id=d['employee_id'], date=d['date'], working_day=True)
    if tipo is not None and (actual is None or actual['tipo'] != tipo.pk):
        for k, val in certificados._campos_del_tipo(tipo).items():
            setattr(r, k, val)
        if actual is not None and actual.get('reemplazable'):
            r.auto_generated = False      # tipo heredado: sigue en su certificado (la consolidación lo corrige o lo mueve)
        else:
            r.certificate, r.auto_generated = None, False
        if actual is not None and not actual.get('reemplazable'):        # pisó otro tipo: las horas anteriores ya no corresponden
            r.time_in = r.time_out = None
            r.hours = ''
    r.time_in, r.time_out, r.hours, r.comments = res['time_in'], res['time_out'], res['hours'], res['comments']
    r.reason_id, r.reason_detail = res['reason'], res['reason_detail']
    r.full_clean(exclude=['employee'])
    r.save()


# =====================================================================================
# Punto de entrada para las vistas
# =====================================================================================
def planear(job):
    """Revisa un `ImportJob` (lee el texto guardado y llama al `planear_*` de su tipo). Devuelve un `Plan`."""
    headers, filas = leer_csv(job.content, job.delimiter, 10 ** 9)
    funcion = {'employees': planear_legajos, 'absences': planear_ausencias, 'novelties': planear_novedades}[job.kind]
    return funcion(headers, filas, job.mapping, job.options)


def aplicar(job):
    """Guarda lo revisado. Devuelve (plan, abortado, catálogos creados). Cada fila se guarda en su propia
    transacción: una fila con problemas no frena a las demás, salvo que se haya pedido detener todo si hay errores."""
    # Se vuelve a planear en este momento (no se reusa la revisión de la pantalla): la base pudo cambiar desde entonces.
    plan = planear(job)
    guardar = {'employees': partial(_guardar_legajo, usuario=job.created_by), 'absences': _guardar_ausencia, 'novelties': _guardar_novedad}[job.kind]
    detener = bool(job.options.get('detener_si_error'))
    abortado = False
    with transaction.atomic():
        cat = _Catalogos()
        for fila in plan.filas:
            if fila.estado not in ('nuevo', 'actualiza'):
                continue
            foto = cat.foto()
            try:
                with transaction.atomic():
                    guardar(fila, cat)
            except ValidationError as e:
                cat.volver_a(foto)
                fila.estado, fila.errores = 'error', [_mensaje_validacion(e)]
            except IntegrityError:
                cat.volver_a(foto)
                fila.estado, fila.errores = 'error', ['Ya existe otro registro con esos datos (legajo, DNI, CUIL o correo repetido).']
        # Con «no importar nada si hay errores» se deshace todo, incluso lo que ya se había guardado.
        if detener and any(f.estado == 'error' for f in plan.filas):
            abortado = True
            transaction.set_rollback(True)
        elif job.kind == 'novelties':
            plan.certificados = _consolidar_importadas(plan)
    return plan, abortado, ({} if abortado else cat.creados)


def _consolidar_importadas(plan):
    """Después de importar novedades: cada ausencia (total o parcial, desde 07/2025) queda en su certificado y los días
    completos seguidos se agrupan en uno solo (el archivo trae un registro por día). Devuelve el resumen (dict)."""
    from .ausentismo import consolidar
    hechas = [f.datos for f in plan.filas if f.estado in ('nuevo', 'actualiza') and f.datos.get('employee_id') and f.datos.get('date')]
    if not hechas:
        return {}
    margen = datetime.timedelta(days=10)       # para unir con lo que ya estaba cargado justo antes o después
    fechas = [d['date'] for d in hechas]
    return dict(consolidar(min(fechas) - margen, max(fechas) + margen, empleados={d['employee_id'] for d in hechas}))


# =====================================================================================
# Archivos para descargar
# =====================================================================================
def plantilla_csv(kind):
    """CSV de ejemplo con los encabezados que el importador reconoce solos (con BOM para que Excel lo abra bien)."""
    if kind == 'novelties':      # las columnas de la planilla de RRHH (sin DNI ni correo)
        campos = COLUMNAS_NOVEDADES
    else:
        campos = [c for c in TIPOS[kind] if c.clave != 'nombre_completo']
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=';', lineterminator='\r\n')
    escritor.writerow([c.etiqueta for c in campos])
    escritor.writerow([c.ejemplo for c in campos])
    return '\ufeff' + salida.getvalue()


def _anti_formula(valor):
    """Evita que Excel interprete como fórmula un texto que empieza con = + - @ (inyección de fórmulas)."""
    valor = '' if valor is None else str(valor)
    return "'" + valor if valor[:1] in ('=', '+', '-', '@', '\t', '\r') else valor


def errores_csv(headers, filas_error, delimitador=';'):
    """CSV con las filas que fallaron (columnas originales + el motivo) para corregirlas y volver a subirlas."""
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=delimitador, lineterminator='\r\n')
    escritor.writerow(['Fila en el archivo', 'Qué hay que corregir'] + list(headers))
    for f in filas_error:
        escritor.writerow([f['nro'], ' | '.join(f['mensajes'])] + [_anti_formula(c) for c in f['celdas']])
    return '﻿' + salida.getvalue()


def filas_con_error(plan):
    """Las filas del archivo con problemas, una vez cada una aunque se haya abierto en varios días (período con «Hasta»):
    [{'nro', 'etiqueta', 'mensajes', 'celdas'}]."""
    por_nro = {}
    for f in plan.filas:
        if f.estado != 'error':
            continue
        item = por_nro.setdefault(f.nro, {'nro': f.nro, 'etiqueta': f.etiqueta, 'mensajes': [], 'celdas': f.celdas})
        item['mensajes'].extend(m for m in f.errores if m not in item['mensajes'])
    return list(por_nro.values())
