"""Importación de datos desde archivos CSV: leer, asignar columnas, revisar (simulación) y aplicar.

Sirve para migrar el sistema anterior de RRHH. Hay tres tipos de datos:
  · legajos (empleados)               -> modelo Employee
  · certificados de ausencia          -> modelo AbsenceCertificate (sin archivos adjuntos)
  · novedades de asistencia (marcas)  -> modelo AttendanceRecord (una por persona y día)

Principios:
  · Primero se REVISA (planear_*) sin escribir nada; recién después se aplica (aplicar).
  · Se puede volver a importar el mismo archivo sin duplicar: los legajos se reconocen por
    número de legajo, DNI, CUIL o correo; las ausencias por empleado + fechas + motivo.
  · Un dato vacío en el CSV nunca borra un dato que ya está cargado.
"""
import codecs
import csv
import datetime
import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from . import certificados
from .models import (AbsenceCertificate, AttendanceRecord, LeaveType, Area, CollectiveAgreement, Employee, EmploymentPeriod, Sector,
                     SocialWork, TerminationReasonCatalog)


# =====================================================================================
# Lectura del archivo
# =====================================================================================
class ErrorArchivo(Exception):
    """El archivo no se puede usar; el mensaje está pensado para mostrárselo a la persona."""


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
    """Convierte los bytes del archivo en texto. Devuelve (texto, codificación)."""
    if crudo.startswith(b'PK\x03\x04') or crudo.startswith(b'\xd0\xcf\x11\xe0'):
        raise ErrorArchivo('Ese archivo es de Excel (.xlsx o .xls), no un CSV. En Excel usá «Guardar como» y elegí '
                           '«CSV (delimitado por comas)» o «CSV UTF-8».')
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
    encoding: str
    delimiter: str
    headers: list
    filas: list          # [(nro de línea, [celdas]), ...] sin el encabezado ni las filas vacías


def leer_csv(texto, delimitador, max_filas):
    """Separa el texto en encabezados y filas. Los números de fila son los del archivo (el encabezado es la 1)."""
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
    headers, usados = [], Counter()
    for i, h in enumerate(encabezado, 1):
        h = h.replace('﻿', '').strip() or f'Columna {i}'
        usados[h] += 1
        headers.append(h if usados[h] == 1 else f'{h} ({usados[h]})')
    return headers, filas


def leer_archivo(crudo, max_filas):
    texto, codificacion = decodificar(crudo)
    delimitador = detectar_delimitador(texto)
    headers, filas = leer_csv(texto, delimitador, max_filas)
    return texto, Lectura(codificacion, delimitador, headers, filas)


# =====================================================================================
# Campos que se pueden importar
# =====================================================================================
@dataclass(frozen=True)
class Campo:
    clave: str
    etiqueta: str
    alias: tuple = ()
    requerido: bool = False
    ayuda: str = ''
    ejemplo: str = ''


CAMPOS_LEGAJO = [
    Campo('employee_leg', 'Nº de legajo', ('legajo', 'nrolegajo', 'numerolegajo', 'nlegajo', 'nolegajo', 'leg', 'nrodelegajo',
                                           'numerodelegajo', 'nodelegajo', 'ndelegajo', 'codigo', 'nroempleado',
                                           'codigoempleado'), ejemplo='1025',
          ayuda='Sirve para reconocer a la persona si el legajo ya existe.'),
    Campo('dni', 'DNI', ('documento', 'nrodocumento', 'numerodocumento', 'nrodni', 'nrodedocumento', 'documentodeidentidad'),
          ejemplo='30111222', ayuda='Se guardan solo los números (sin puntos).'),
    Campo('cuil', 'CUIL / NIF', ('cuit', 'cuilcuit', 'nif', 'cuilnif'), ejemplo='20-30111222-4'),
    Campo('first_name', 'Nombre', ('nombres', 'primernombre', 'name', 'firstname'), ejemplo='Ana',
          ayuda='Obligatorio (junto con el apellido), salvo que uses «Apellido y nombre» en una sola columna.'),
    Campo('last_name', 'Apellido', ('apellidos', 'lastname', 'surname'), ejemplo='Pérez',
          ayuda='Obligatorio (junto con el nombre), salvo que uses «Apellido y nombre» en una sola columna.'),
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
          ejemplo='Técnica de laboratorio'),
    Campo('area', 'Área', ('departamento', 'gerencia'), ejemplo='Laboratorio',
          ayuda='Si no existe, se puede crear automáticamente.'),
    Campo('sector', 'Sector', ('seccion', 'subarea'), ejemplo='Reparaciones'),
    Campo('social_work', 'Obra social', ('os', 'prepaga', 'cobertura', 'obrasocialprepaga'), ejemplo='OSDE'),
    Campo('agreement', 'Convenio colectivo', ('convenio', 'convenios', 'cct', 'convenioncolectivo'), ejemplo='Comercio 130/75'),
    Campo('hire_date', 'Fecha de ingreso', ('ingreso', 'fechadeingreso', 'fechaingreso', 'fechaalta', 'fechadealta', 'fingreso',
                                            'fecingreso', 'fechainicio'), requerido=True, ejemplo='01/03/2022',
          ayuda='Formato día/mes/año (también se entiende año-mes-día).'),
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

CAMPOS_NOVEDAD = [
    Campo('nombre_completo', 'Empleado / Persona', ('empleado', 'persona', 'empleadopersona', 'apellidoynombre', 'apellidonombre',
                                                     'nombrecompleto', 'apynom', 'colaborador', 'personal'),
          ejemplo='Pérez, Ana',
          ayuda='Solo se usa para reconocer a la persona si la fila no trae legajo, DNI ni correo (tiene que ser única).'),
    Campo('employee_leg', 'Legajo', CAMPOS_LEGAJO[0].alias + ('legajo',), ejemplo='1025',
          ayuda='Es lo que mejor reconoce a la persona. También se entiende el DNI o el correo.'),
    Campo('dni', 'DNI', CAMPOS_LEGAJO[1].alias, ejemplo=''),
    Campo('email', 'Correo electrónico', CAMPOS_LEGAJO[6].alias, ejemplo=''),
    Campo('date', 'Fecha', ('fechanovedad', 'dia', 'fechadelanovedad', 'fechadia'), requerido=True, ejemplo='10/03/2025'),
    Campo('novelty', 'Novedad a Informar (Marcas)', ('novedad', 'novedadainformar', 'novedadainformarmarcas', 'marcas', 'marca',
                                                     'tipodenovedad', 'tipo', 'motivo', 'concepto'),
          requerido=True, ejemplo='Llegada Tarde',
          ayuda='Nombre del tipo de novedad (o su código). «Entrada» y «Salida» cargan solo la hora de la marca.'),
    Campo('time', 'Tiempo (hh:mm)', ('tiempo', 'hora', 'horas', 'tiempohhmm', 'hhmm', 'horario', 'entradasalida'), ejemplo='09:25',
          ayuda='Equivale a la entrada o a la salida: en «Entrada» y «Llegada tarde» es la hora de entrada, en «Salida» y '
                '«Retiro antes de hora» la de salida; en otras novedades son las horas (hh:mm).'),
    Campo('observations', 'Comentario', ('observaciones', 'observacion', 'detalle', 'comentarios', 'nota', 'notas', 'obs'),
          ejemplo=''),
]

TIPOS = {'employees': CAMPOS_LEGAJO, 'absences': CAMPOS_AUSENCIA, 'novelties': CAMPOS_NOVEDAD}

# largos máximos de los campos de texto del legajo (los del modelo)
_LARGOS = {'employee_leg': 50, 'phone': 50, 'street': 150, 'street_number': 20, 'floor': 10, 'apartment': 10,
           'postal_code': 20, 'city': 100, 'state': 100, 'position': 100, 'first_name': 100, 'last_name': 100}
_CATALOGOS = {  # clave del CSV -> (modelo, atributo del legajo, etiqueta)
    'area': (Area, 'area_rel', 'Área'),
    'sector': (Sector, 'sector_rel', 'Sector'),
    'social_work': (SocialWork, 'social_work_rel', 'Obra social'),
    'agreement': (CollectiveAgreement, 'agreement_rel', 'Convenio'),
    'termination_reason': (TerminationReasonCatalog, 'termination_reason_rel', 'Motivo de baja'),
}


def sugerir_mapeo(campos, headers):
    """Empareja cada campo con la columna del CSV que más se le parece. Devuelve {clave: nombre de columna}."""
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
    """Lista de problemas de la asignación de columnas (vacía si está bien)."""
    problemas = []
    if any(h not in headers for h in mapeo.values()):
        problemas.append('Alguna columna elegida no está en el archivo.')
    usadas = Counter(mapeo.values())
    repetidas = [h for h, n in usadas.items() if n > 1]
    if repetidas:
        problemas.append('La columna «%s» está asignada a más de un campo.' % '», «'.join(repetidas))
    if kind == 'employees':
        if 'nombre_completo' not in mapeo and not ('first_name' in mapeo and 'last_name' in mapeo):
            problemas.append('Falta el nombre y el apellido (o la columna «Apellido y nombre»).')
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'email')):
            problemas.append('Asigná al menos el legajo, el DNI o el correo: sirven para reconocer a cada persona y no duplicarla.')
    elif kind == 'novelties':
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'email', 'nombre_completo')):
            problemas.append('Asigná el legajo (o el DNI, el correo o el nombre) para saber de quién es cada novedad.')
        if 'date' not in mapeo:
            problemas.append('Falta la fecha de la novedad.')
        if 'novelty' not in mapeo:
            problemas.append('Falta la columna «Novedad a Informar (Marcas)».')
    else:
        if not any(k in mapeo for k in ('employee_leg', 'dni', 'email')):
            problemas.append('Asigná el legajo, el DNI o el correo para saber de quién es cada ausencia.')
        if 'start_date' not in mapeo:
            problemas.append('Falta la fecha de inicio de la ausencia.')
    return problemas


# =====================================================================================
# Conversión de valores
# =====================================================================================
_FORMATOS_FECHA = ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d', '%d/%m/%y', '%d-%m-%y', '%d.%m.%Y', '%Y/%m/%d', '%d.%m.%y')


def parsear_fecha(texto):
    """Devuelve la fecha o lanza ValueError. Se entiende día/mes/año como se usa en Argentina."""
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
    t = unicodedata.normalize('NFKD', texto.strip().lower()).encode('ascii', 'ignore').decode()
    if t in _SI:
        return True
    if t in _NO:
        return False
    raise ValueError(texto)


def solo_digitos(texto):
    return re.sub(r'\D', '', texto or '')


def clave_cuil(texto):
    d = solo_digitos(texto)
    return d if len(d) >= 10 else (texto or '').strip().lower()


def formatear_cuil(texto):
    d = solo_digitos(texto)
    return f'{d[:2]}-{d[2:10]}-{d[10]}' if len(d) == 11 else texto.strip()


_MOTIVOS = (  # (fragmento del texto, motivo del modelo)
    ('enferm', 'ENFERMEDAD'), ('medic', 'ENFERMEDAD'), ('salud', 'ENFERMEDAD'), ('accident', 'ENFERMEDAD'),
    ('famil', 'FAMILIAR'), ('hij', 'FAMILIAR'), ('estud', 'ESTUDIO'), ('examen', 'ESTUDIO'), ('mudanz', 'MUDANZA'),
)


def interpretar_motivo(texto):
    """(motivo del modelo, si se reconoció). Lo que no se reconoce queda como OTRO."""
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
    kind: str
    filas: list
    catalogos_nuevos: dict      # etiqueta -> [nombres que se van a crear]

    def conteo(self):
        c = Counter(f.estado for f in self.filas)
        return {k: c.get(k, 0) for k in ('nuevo', 'actualiza', 'igual', 'omitida', 'error')} | {'total': len(self.filas)}


class _Catalogos:
    """Busca nombres de áreas, sectores, obras sociales... sin importar mayúsculas ni acentos."""

    def __init__(self):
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

    def resumen_nuevos(self):
        return {_CATALOGOS[k][2]: sorted(v.values()) for k, v in self.nuevos.items() if v}


def _mensaje_validacion(e):
    if hasattr(e, 'message_dict'):
        return '; '.join(f'{campo}: {" ".join(msgs)}' for campo, msgs in e.message_dict.items())
    return ' '.join(e.messages)


def _col(headers, mapeo):
    idx = {h: i for i, h in enumerate(headers)}
    return {clave: idx[h] for clave, h in mapeo.items() if h in idx}


def _lector(col, celdas):
    def v(clave):
        i = col.get(clave)
        return celdas[i].strip() if i is not None and i < len(celdas) else ''
    return v


# =====================================================================================
# Legajos
# =====================================================================================
_CAMPOS_EMPLEADO = ['employee_leg', 'dni', 'cuil', 'first_name', 'last_name', 'email', 'phone', 'street', 'street_number',
                    'floor', 'apartment', 'postal_code', 'city', 'state', 'position', 'hire_date', 'is_active',
                    'termination_date']
_ROTULOS = {c.clave: c.etiqueta for c in CAMPOS_LEGAJO}


def _mostrar(valor):
    if valor is None or valor == '':
        return '—'
    if isinstance(valor, bool):
        return 'Sí' if valor else 'No'
    if isinstance(valor, datetime.date):
        return valor.strftime('%d/%m/%Y')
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
    """Revisa cada fila contra la base de datos sin guardar nada."""
    col = _col(headers, mapeo)
    actualizar = bool(opciones.get('actualizar'))
    crear_catalogos = opciones.get('crear_catalogos', True)
    correo_provisorio = bool(opciones.get('correo_provisorio'))
    cat = _Catalogos()

    existentes = {e['id']: e for e in Employee.objects.values()}
    por = _indices(existentes.values(), cuil=True)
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
        nc = v('nombre_completo')
        if nc and not (d.get('first_name') and d.get('last_name')):
            if ',' in nc:
                ap, no = [p.strip() for p in nc.split(',', 1)]
                if ap and no:
                    d.setdefault('last_name', ap[:100])
                    d.setdefault('first_name', no[:100])
            if not (d.get('first_name') and d.get('last_name')):
                err.append(f'No pude separar el apellido y el nombre de «{nc}». Usá el formato «Apellido, Nombre».')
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
        for clave in ('hire_date', 'termination_date'):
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
        if not fila.id:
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
        fila.cambios = cambios
        fila.estado = 'actualiza' if cambios else 'igual'

    return Plan('employees', resultado, cat.resumen_nuevos())


def _guardar_legajo(fila, cat):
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


# =====================================================================================
# Certificados de ausencia
# =====================================================================================
def planear_ausencias(headers, filas, mapeo, opciones):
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
_MARCA_ENTRADA = {'entrada', 'ingreso', 'marcaentrada', 'marcadeentrada', 'marcaingreso'}
_MARCA_SALIDA = {'salida', 'egreso', 'marcasalida', 'marcadesalida', 'marcaegreso'}


def parsear_hora(texto):
    """'9:05', '09:05:30', '09.05', '9h05' -> (horas, minutos). ValueError si no es una hora."""
    m = re.fullmatch(r'(\d{1,3})\s*[:.hH]\s*(\d{2})(?:\s*[:.]\s*\d{2})?\s*(?:hs?\.?)?', (texto or '').strip())
    if not m or int(m.group(2)) > 59:
        raise ValueError(texto)
    return int(m.group(1)), int(m.group(2))


def _fusionar(actual, nuevo, reemplazar):
    """Combina la novedad del archivo con la que ya hay ese día. Devuelve (resultado, error).

    `actual` y `nuevo` son dict {tipo, tipo_nombre, time_in, time_out, hours, comments}; actual es None si no hay nada.
    Una marca sola (entrada/salida) completa las horas sin tocar el tipo. Un tipo distinto del que ya hay se pisa solo si se pidió."""
    if actual is None:
        return dict(nuevo), None
    res = dict(actual)
    if nuevo['tipo'] is not None and actual['tipo'] not in (None, nuevo['tipo']):
        if not reemplazar:
            return None, 'Ese día ya tiene otra novedad ({}). Activá «Reemplazar» para pisarla.'.format(actual['tipo_nombre'])
        return dict(nuevo), None
    if nuevo['tipo'] is not None:
        res['tipo'], res['tipo_nombre'] = nuevo['tipo'], nuevo['tipo_nombre']
    for k in ('time_in', 'time_out'):
        if nuevo[k] is not None:
            res[k] = nuevo[k]
    if nuevo['hours']:
        res['hours'] = nuevo['hours']
    if nuevo['comments'] and not actual['comments']:
        res['comments'] = nuevo['comments']
    return res, None


def _estado_actual(r):
    return {'tipo': r.leave_type_id, 'tipo_nombre': r.leave_type.name if r.leave_type_id else 'Sin tipo', 'time_in': r.time_in,
            'time_out': r.time_out, 'hours': r.hours, 'comments': r.comments}


def planear_novedades(headers, filas, mapeo, opciones):
    col = _col(headers, mapeo)
    existentes = list(Employee.objects.values('id', 'employee_leg', 'dni', 'email', 'last_name', 'first_name'))
    por = _indices(existentes)
    nombres = {e['id']: f'{e["last_name"]}, {e["first_name"]}' for e in existentes}
    por_nombre = {}
    for e in existentes:
        for variante in (f'{e["last_name"]} {e["first_name"]}', f'{e["first_name"]} {e["last_name"]}'):
            por_nombre.setdefault(norm(variante), set()).add(e['id'])
    tipos = {}
    for t in LeaveType.objects.all():
        tipos[norm(t.name)] = t
        if t.code is not None:
            tipos.setdefault(str(t.code), t)
    crear = bool(opciones.get('crear_tipos', True))
    reemplazar = bool(opciones.get('reemplazar'))
    nuevos_tipos = {}
    estado = {}          # (empleado, día) -> lo que habría ese día (la base más lo que ya anotó el archivo)
    resultado = []

    for nro, celdas in filas:
        fila = Fila(nro=nro, celdas=celdas)
        resultado.append(fila)
        v = _lector(col, celdas)
        err, avisos, d = fila.errores, fila.avisos, fila.datos
        d['reemplazar'] = reemplazar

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

        if not v('date'):
            err.append('Falta la fecha.')
        else:
            try:
                d['date'] = parsear_fecha(v('date'))
            except ValueError:
                err.append(f'«Fecha» no es una fecha válida: «{v("date")}». Usá día/mes/año.')

        # --- qué novedad es y qué significa el tiempo
        texto = v('novelty')
        tipo, marca = None, None
        if not texto:
            err.append('Falta la novedad a informar.')
        elif norm(texto) in _MARCA_ENTRADA:
            marca = 'in'
        elif norm(texto) in _MARCA_SALIDA:
            marca = 'out'
        else:
            tipo = tipos.get(norm(texto))
            if tipo is None:
                if crear:
                    nuevos_tipos.setdefault(norm(texto), texto[:100])
                else:
                    err.append(f'No existe el tipo de novedad «{texto}».')
        crear_tipo = bool(texto) and marca is None and tipo is None and crear
        d['tipo_id'] = tipo.pk if tipo else None
        d['tipo_nombre'] = tipo.name if tipo else (texto[:100] if marca is None else '')
        d['crear_tipo'] = crear_tipo

        d['time_in'] = d['time_out'] = None
        d['hours'] = ''
        if v('time'):
            try:
                h, m = parsear_hora(v('time'))
            except ValueError:
                err.append(f'«Tiempo» no es una hora válida: «{v("time")}». Usá hh:mm.')
            else:
                como_salida = marca == 'out' or (tipo is not None and tipo.marks_early and not tipo.marks_late)
                como_entrada = marca == 'in' or (tipo is not None and tipo.marks_late)
                if como_salida or como_entrada:
                    if h > 23:
                        err.append(f'La hora «{v("time")}» no puede ser de 24 horas o más.')
                    else:
                        d['time_out' if como_salida else 'time_in'] = datetime.time(h, m)
                else:
                    d['hours'] = f'{h:02d}:{m:02d}'
        elif marca:
            err.append(f'La marca de {"entrada" if marca == "in" else "salida"} necesita la hora en «Tiempo».')
        d['comments'] = v('observations')[:200]

        if err:
            fila.estado = 'error'
            continue
        clave = (d['employee_id'], d['date'])
        if clave not in estado:
            r = AttendanceRecord.objects.select_related('leave_type').filter(employee_id=clave[0], date=clave[1]).first()
            estado[clave] = _estado_actual(r) if r else None
        antes = estado[clave]
        nuevo = {'tipo': d['tipo_id'] if not crear_tipo else ('nuevo', norm(texto)), 'tipo_nombre': d['tipo_nombre'],
                 'time_in': d['time_in'], 'time_out': d['time_out'], 'hours': d['hours'], 'comments': d['comments']}
        res, motivo = _fusionar(antes, nuevo, reemplazar)
        if motivo:
            fila.estado = 'error'
            err.append(motivo)
        elif antes is not None and res == antes:
            fila.estado = 'igual'
            avisos.append('Ya estaba cargada.')
        else:
            fila.estado = 'nuevo' if antes is None else 'actualiza'
            estado[clave] = res
            if antes is not None:
                fila.cambios = [(k, antes[k], res[k]) for k in ('tipo_nombre', 'time_in', 'time_out', 'hours', 'comments')
                                if antes[k] != res[k]]
        if crear_tipo and fila.estado != 'error':
            avisos.append(f'El tipo de novedad «{texto}» no existe: se va a crear.')
        if tipo is not None and not tipo.active:
            avisos.append(f'El tipo «{tipo.name}» figura como fuera de uso.')
    return Plan('novelties', resultado, {'Tipo de novedad': sorted(nuevos_tipos.values())} if nuevos_tipos else {})


def _guardar_novedad(fila, cat):
    d = fila.datos
    tipo = None
    if d['tipo_id']:
        tipo = LeaveType.objects.get(pk=d['tipo_id'])
    elif d['crear_tipo']:
        tipo = LeaveType.objects.filter(name__iexact=d['tipo_nombre']).first()
        if tipo is None:
            tipo = LeaveType.objects.create(name=d['tipo_nombre'])
            cat.creados.setdefault('Tipo de novedad', []).append(tipo.name)
    r = AttendanceRecord.objects.select_related('leave_type').filter(employee_id=d['employee_id'], date=d['date']).first()
    actual = _estado_actual(r) if r else None
    nuevo = {'tipo': tipo.pk if tipo else None, 'tipo_nombre': tipo.name if tipo else '', 'time_in': d['time_in'],
             'time_out': d['time_out'], 'hours': d['hours'], 'comments': d['comments']}
    res, motivo = _fusionar(actual, nuevo, d.get('reemplazar'))
    if motivo:
        raise ValidationError(motivo)
    if r is None:
        r = AttendanceRecord(employee_id=d['employee_id'], date=d['date'], working_day=True)
    if tipo is not None and (actual is None or actual['tipo'] != tipo.pk):
        for k, val in certificados._campos_del_tipo(tipo).items():
            setattr(r, k, val)
        r.certificate, r.auto_generated = None, False
        if actual is not None:        # pisó otro tipo: las horas anteriores ya no corresponden
            r.time_in = r.time_out = None
            r.hours = ''
    r.time_in, r.time_out, r.hours, r.comments = res['time_in'], res['time_out'], res['hours'], res['comments']
    r.full_clean(exclude=['employee'])
    r.save()


# =====================================================================================
# Punto de entrada para las vistas
# =====================================================================================
def planear(job):
    headers, filas = leer_csv(job.content, job.delimiter, 10 ** 9)
    funcion = {'employees': planear_legajos, 'absences': planear_ausencias, 'novelties': planear_novedades}[job.kind]
    return funcion(headers, filas, job.mapping, job.options)


def aplicar(job):
    """Guarda lo revisado. Devuelve (plan, abortado, catálogos creados). Cada fila se guarda en su propia
    transacción: una fila con problemas no frena a las demás, salvo que se haya pedido detener todo si hay errores."""
    plan = planear(job)
    guardar = {'employees': _guardar_legajo, 'absences': _guardar_ausencia, 'novelties': _guardar_novedad}[job.kind]
    detener = bool(job.options.get('detener_si_error'))
    abortado = False
    with transaction.atomic():
        cat = _Catalogos()
        for fila in plan.filas:
            if fila.estado not in ('nuevo', 'actualiza'):
                continue
            try:
                with transaction.atomic():
                    guardar(fila, cat)
            except ValidationError as e:
                fila.estado, fila.errores = 'error', [_mensaje_validacion(e)]
            except IntegrityError:
                fila.estado, fila.errores = 'error', ['Ya existe otro registro con esos datos (legajo, DNI, CUIL o correo repetido).']
        if detener and any(f.estado == 'error' for f in plan.filas):
            abortado = True
            transaction.set_rollback(True)
    return plan, abortado, ({} if abortado else cat.creados)


# =====================================================================================
# Archivos para descargar
# =====================================================================================
def plantilla_csv(kind):
    """CSV de ejemplo con los encabezados que el importador reconoce solo."""
    campos = [c for c in TIPOS[kind] if c.clave != 'nombre_completo' or kind == 'novelties']
    if kind == 'novelties':      # como el formato que usa RRHH: Empleado, Legajo, Fecha, Novedad, Tiempo
        campos = [c for c in campos if c.clave not in ('dni', 'email', 'observations')]
    salida = io.StringIO()
    escritor = csv.writer(salida, delimiter=';', lineterminator='\r\n')
    escritor.writerow([c.etiqueta for c in campos])
    escritor.writerow([c.ejemplo for c in campos])
    return '﻿' + salida.getvalue()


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
