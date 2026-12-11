"""Carga masiva de recibos de sueldo: subir PDF (sueltos o en un ZIP), revisar a quién se asigna cada uno y aplicar.

Flujo (las pantallas están en `recibos_views.py`):
  1. SUBIR. Se eligen período, etiqueta («Sueldo», «Aguinaldo...») y archivos. `crear_tanda` valida todo y crea un
     `PayslipBatch` («tanda») en estado `uploaded`; cada PDF queda en una carpeta temporal y se anota como un «item» en
     `tanda.items` (nombre, persona propuesta, error si lo hay). Todavía no se creó ningún recibo.
  2. REVISAR. `evaluar` calcula qué pasaría con cada archivo y `corregir` aplica lo que la persona cambia a mano
     (excluir un archivo, asignarlo a otra persona). Se repite las veces que haga falta.
  3. APLICAR. `aplicar` crea o reemplaza los `PaySlip` de una sola vez y limpia los archivos temporales.
  4. Una tanda que nadie termina se cancela sola a las 24 horas (`limpiar_vencidas`); también se puede `cancelar`.

Qué hace cada parte:
  * `crear_tanda`   lee lo subido (con límites), valida cada PDF, lo guarda en una carpeta temporal fuera de media y propone
                    a qué legajo va, SOLO con coincidencias exactas del nombre del archivo.
  * `evaluar`       calcula el estado de cada archivo (listo, reemplaza, ya existe, sin asignar, duplicado, error, excluido).
                    No guarda nada: es la simulación que se muestra en la pantalla de revisión.
  * `aplicar`       guarda los recibos dentro de una sola transacción; el archivo viejo de un recibo reemplazado se borra
                    recién cuando la transacción se confirmó.

Emparejamiento (nada de subcadenas ni de números sueltos):
  * 11 dígitos, con o sin guiones (20-30111222-4)      -> CUIL
  * 7 u 8 dígitos aislados (30111222 o 30.111.222)     -> DNI
  * número precedido de «leg» o «legajo» (leg123)      -> nº de legajo, también el de ingresos anteriores
  * si un identificador coincide con varias personas, o dos identificadores con personas distintas -> a mano
  * un número de 8 dígitos que además parece una fecha (20261130) solo se sugiere, nunca se asigna solo.
"""
import datetime
import logging
import os
import re
import shutil
import uuid
import zipfile
import zlib
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone
from django.utils.text import get_valid_filename

from .busqueda import sin_tildes
from .models import Employee, EmploymentPeriod, PaySlip, PayslipBatch
from .validators import validar_adjunto

log = logging.getLogger(__name__)

MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre',
         'noviembre', 'diciembre']


# ------------------------------------------------------------------ límites (se pueden cambiar en settings)
def _limite(nombre, por_defecto):
    """Valor de un límite: el de settings si está definido, si no el por defecto."""
    return getattr(settings, nombre, por_defecto)


def max_archivos():
    return _limite('RECIBOS_MAX_ARCHIVOS', 1000)             # por tanda, sumando sueltos y los de dentro del ZIP


def max_entradas_zip():
    return _limite('RECIBOS_ZIP_MAX_ENTRADAS', 1500)          # entradas del ZIP (incluye carpetas y basura)


def max_total_bytes():
    return _limite('RECIBOS_MAX_TOTAL_MB', 400) * 1024 * 1024  # suma de lo descomprimido de toda la tanda


def max_zip_bytes():
    return _limite('RECIBOS_ZIP_MAX_MB', 40) * 1024 * 1024     # el ZIP en sí (nginx: client_max_body_size del bloque de recibos)


def max_mb_por_archivo():
    # Cada recibo suele pesar ~200 KB; tope propio (aparte del de documentos y fotos) por si alguno viene escaneado.
    return _limite('RECIBOS_MAX_MB', 10)


def max_por_archivo():
    """Tope por PDF, en bytes."""
    return max_mb_por_archivo() * 1024 * 1024


class ErrorCarga(Exception):
    """La subida no se puede procesar (el mensaje es para quien carga). No queda nada guardado."""


# ------------------------------------------------------------------ carpeta temporal
def carpeta_base():
    """Carpeta (fuera de `media`) donde viven los PDF de las tandas en revisión; así nadie los puede pedir por la web."""
    return Path(settings.DATA_DIR) / 'subidas' / 'recibos'


def carpeta_tanda(tanda_id):
    """Carpeta temporal de una tanda."""
    return carpeta_base() / str(tanda_id)


def borrar_carpeta(tanda_id):
    """Borra la carpeta temporal de una tanda (si no existe no pasa nada)."""
    shutil.rmtree(carpeta_tanda(tanda_id), ignore_errors=True)


def limpiar_vencidas(horas=24):
    """Tandas que quedaron en revisión y nadie terminó: se cancelan y se borran sus archivos."""
    limite = timezone.now() - datetime.timedelta(hours=horas)
    for t in PayslipBatch.objects.filter(status='uploaded', created_at__lt=limite):
        PayslipBatch.objects.filter(pk=t.pk, status='uploaded').update(status='cancelled', items=[])
        borrar_carpeta(t.pk)


# ------------------------------------------------------------------ personas
def etiqueta_persona(apellido, nombre, legajo, pk):
    """Texto único con el que se elige a una persona en la revisión (mismo texto en la lista y al volver)."""
    ref = f'leg. {legajo}' if legajo else f'id {pk}'
    return f'{apellido}, {nombre} · {ref}'


def _solo_digitos(texto):
    """Deja solo los números del texto."""
    return re.sub(r'\D+', '', texto or '')


def _clave_legajo(texto):
    """Forma comparable de un legajo: si es numérico se le sacan los ceros de la izquierda («0123» = «123»); si no, en minúsculas."""
    t = (texto or '').strip().lower()
    return (t.lstrip('0') or '0') if t.isdigit() else t


class Padron:
    """Todas las personas en memoria, para comparar cada nombre de archivo sin consultar la base cada vez."""

    def __init__(self):
        # Cada índice va de identificador a un CONJUNTO de personas: si un DNI o un legajo está repetido, se detecta
        # (más de una persona) y no se asigna solo.
        self.por_dni, self.por_cuil, self.por_leg = defaultdict(set), defaultdict(set), defaultdict(set)
        self.etiquetas, self.por_etiqueta = {}, {}
        for pk, dni, cuil, leg, ape, nom in Employee.objects.values_list(
                'pk', 'dni', 'cuil', 'employee_leg', 'last_name', 'first_name'):
            if _solo_digitos(dni):
                self.por_dni[_solo_digitos(dni)].add(pk)
            if len(_solo_digitos(cuil)) == 11:
                self.por_cuil[_solo_digitos(cuil)].add(pk)
            if (leg or '').strip():
                self.por_leg[_clave_legajo(leg)].add(pk)
            etiqueta = etiqueta_persona(ape, nom, leg, pk)
            self.etiquetas[pk], self.por_etiqueta[etiqueta] = etiqueta, pk
        # los números de legajo de ingresos anteriores también encuentran a la persona
        for pk, leg in EmploymentPeriod.objects.exclude(employee_leg='').values_list('employee_id', 'employee_leg'):
            self.por_leg[_clave_legajo(leg)].add(pk)

    def nombres(self, ids):
        """Las etiquetas de varias personas, separadas por comas (para los mensajes)."""
        return ', '.join(self.etiquetas.get(i, f'id {i}') for i in sorted(ids))

    def resolver_texto(self, texto):
        """Lo que se escribió o eligió en la revisión -> id de persona (o None). Solo coincidencias exactas."""
        texto = (texto or '').strip()
        if texto in self.por_etiqueta:
            return self.por_etiqueta[texto]
        solo = _solo_digitos(texto)
        for opciones in (self.por_leg.get(_clave_legajo(texto)), self.por_dni.get(solo), self.por_cuil.get(solo)):
            if opciones and len(opciones) == 1:
                return next(iter(opciones))
        return None


# ------------------------------------------------------------------ emparejamiento por el nombre del archivo
_LEGAJO = re.compile(r'(?<![a-z])(?:legajo|leg)[\s._#-]*(\d{1,10})(?!\d)')
_CUIL = re.compile(r'(?<!\d)(\d{2})-?(\d{8})-?(\d)(?!\d)')
_DNI_PUNTOS = re.compile(r'(?<![\d.])(\d{1,2})\.(\d{3})\.(\d{3})(?![\d])')
_DNI = re.compile(r'(?<!\d)(\d{7,8})(?!\d)')


def _parece_fecha(digitos):
    """20261130 o 30112026: 8 dígitos que se leen como una fecha."""
    if len(digitos) != 8:
        return False
    for anio, mes, dia in ((digitos[:4], digitos[4:6], digitos[6:]), (digitos[4:], digitos[2:4], digitos[:2])):
        if 1990 <= int(anio) <= 2100 and 1 <= int(mes) <= 12 and 1 <= int(dia) <= 31:
            return True
    return False


def identificadores(nombre):
    """Lo que el nombre del archivo dice de la persona: lista de (tipo, valor) con tipo LEGAJO, CUIL, DNI o FECHA."""
    # Orden de búsqueda: primero lo que trae marca clara (legajo, CUIL, DNI con puntos) y cada hallazgo se borra del
    # texto, para que sus dígitos no se vuelvan a leer como un DNI suelto.
    resto = sin_tildes(os.path.splitext(os.path.basename(nombre or ''))[0])
    encontrados = []

    def tomar(tipo, formar):
        def reemplazo(m):
            encontrados.append((tipo, formar(m)))
            return ' '
        return reemplazo

    resto = _LEGAJO.sub(tomar('LEGAJO', lambda m: m.group(1)), resto)
    resto = _CUIL.sub(tomar('CUIL', lambda m: ''.join(m.groups())), resto)
    resto = _DNI_PUNTOS.sub(tomar('DNI', lambda m: ''.join(m.groups())), resto)
    for m in _DNI.finditer(resto):
        valor = m.group(1)
        encontrados.append(('FECHA' if _parece_fecha(valor) else 'DNI', valor))
    return encontrados


_MES_ANIO = re.compile(r'(?<![a-z])(' + '|'.join(MESES + ['setiembre']) + r')[\s._-]*((?:19|20)\d{2})(?!\d)')


def periodo_del_nombre(nombre):
    """(año, mes) si el nombre del archivo dice el mes y el año, como «Noviembre_2026_1_Legajo_23_...pdf»; si no, None."""
    m = _MES_ANIO.search(sin_tildes(os.path.basename(nombre or '')))
    if not m:
        return None
    mes = 9 if m.group(1) == 'setiembre' else MESES.index(m.group(1)) + 1
    return int(m.group(2)), mes


_AGUINALDO = re.compile(r'(?<![a-z])(aguinaldo|sac)(?![a-z])')


def es_aguinaldo(texto):
    """El nombre del archivo (o la etiqueta) habla de un aguinaldo: «Diciembre_2025_Aguinaldo_1_Legajo_23_...», «SAC 1er semestre».
    Sin basename: los nombres ya llegan sin carpeta, y una etiqueta como «Aguinaldo 2/2025» no es una ruta."""
    return bool(_AGUINALDO.search(sin_tildes(texto or '').lower()))


def etiqueta_aguinaldo(periodo):
    """Etiqueta normal de un aguinaldo según el mes del período (hasta junio es el 1.er semestre)."""
    return f"Aguinaldo {'1er' if periodo.month <= 6 else '2do'} semestre {periodo.year}"


class Resultado:
    """Resultado de `emparejar`: la persona hallada (o None), cómo se halló (`metodo`), un mensaje para mostrar y,
    si hay dudas, las personas candidatas."""
    def __init__(self, persona=None, metodo='', mensaje='', candidatos=()):
        self.persona, self.metodo, self.mensaje, self.candidatos = persona, metodo, mensaje, list(candidatos)


def emparejar(nombre, padron):
    """A quién corresponde el archivo según su nombre. Devuelve Resultado: con `persona` si hay una sola coincidencia exacta;
    si no, `persona` es None y `mensaje` explica por qué (ninguna coincidencia, varias personas, parece una fecha...)."""
    ids = identificadores(nombre)
    if not ids:
        return Resultado(mensaje='El nombre del archivo no trae un DNI, CUIL ni «leg» + número de legajo.')
    tablas = {'DNI': padron.por_dni, 'FECHA': padron.por_dni, 'CUIL': padron.por_cuil,
              'LEGAJO': None}
    hallados = []             # (tipo, valor, personas)
    for tipo, valor in ids:
        personas = padron.por_leg.get(_clave_legajo(valor), set()) if tipo == 'LEGAJO' else tablas[tipo].get(valor, set())
        hallados.append((tipo, valor, set(personas)))
    firmes = [h for h in hallados if h[0] != 'FECHA']
    personas = set().union(*(h[2] for h in firmes)) if firmes else set()
    if not personas:
        fecha = set().union(*(h[2] for h in hallados if h[0] == 'FECHA'))
        if fecha:
            valor = next(h[1] for h in hallados if h[0] == 'FECHA' and h[2])
            return Resultado(candidatos=fecha, mensaje=f'El número {valor} es el DNI de {padron.nombres(fecha)}, pero también '
                                                      'parece una fecha: confirmalo a mano.')
        vistos = ', '.join(f'{"legajo" if t == "LEGAJO" else t} {v}' for t, v, _p in hallados if t != 'FECHA')
        return Resultado(mensaje=f'Nadie tiene {vistos}.' if vistos else
                         'El nombre del archivo no trae un DNI, CUIL ni «leg» + número de legajo.')
    if len(personas) > 1:
        return Resultado(candidatos=personas, mensaje='Coinciden varias personas: ' + padron.nombres(personas) + '.')
    persona = next(iter(personas))
    tipo, valor, _p = next(h for h in firmes if persona in h[2])
    return Resultado(persona=persona, metodo={'LEGAJO': 'legajo'}.get(tipo, tipo),
                     mensaje=f'{"Legajo" if tipo == "LEGAJO" else tipo} {valor} en el nombre del archivo.')


# ------------------------------------------------------------------ lectura de lo subido
def _leer_limitado(f, limite):
    """Lee el archivo en bloques; devuelve los bytes o None si pasa del límite (sin cargar más de lo necesario)."""
    partes, total = [], 0
    while True:
        bloque = f.read(1024 * 256)
        if not bloque:
            return b''.join(partes)
        total += len(bloque)
        if total > limite:
            return None
        partes.append(bloque)


def _ruta_rara(nombre):
    """True si el nombre de una entrada del ZIP intenta salir de su carpeta (absoluta, con «..», con unidad de disco o con NUL)."""
    n = nombre.replace('\\', '/')
    partes = [p for p in n.split('/') if p]
    return ('\x00' in n or n.startswith('/') or re.match(r'^[A-Za-z]:', n) is not None
            or any(p == '..' for p in partes) or not partes)


def _es_enlace(info):
    """True si la entrada del ZIP es un enlace simbólico (no se siguen)."""
    return (info.external_attr >> 16) & 0o170000 == 0o120000


class _Lector:
    """Va juntando los archivos de la subida: valida, guarda en la carpeta temporal y arma los items."""

    def __init__(self, tanda_id, padron, periodo=None):
        self.carpeta = carpeta_tanda(tanda_id)
        self.padron = padron
        self.periodo = periodo
        self.items, self.ignorados, self.total = [], defaultdict(int), 0

    def agregar(self, nombre_original, datos, origen):
        """Suma un archivo a la tanda. `datos` son sus bytes, o None si ya se sabe que pesa de más. Un archivo con problemas
        no corta la carga: queda como item con `error` (se ve en la revisión y no se carga). Lo único que corta es pasar
        el máximo de archivos o de bytes totales (`ErrorCarga`)."""
        if len(self.items) >= max_archivos():
            raise ErrorCarga(f'Hay demasiados archivos: el máximo es {max_archivos()} por tanda. Dividilos en dos.')
        base = os.path.basename(nombre_original.replace('\\', '/'))[:150]
        item = {'n': len(self.items) + 1, 'nombre': base, 'origen': origen, 'archivo': '', 'tam': len(datos or b''),
                'employee_id': None, 'metodo': '', 'mensaje': '', 'candidatos': [], 'excluido': False, 'error': ''}
        self.items.append(item)
        if datos is None:
            item['error'] = f'Pesa más de {max_mb_por_archivo()} MB.'
            return
        try:
            validar_adjunto(SimpleUploadedFile(base, datos), max_mb=max_mb_por_archivo())
        except ValidationError as e:
            item['error'] = ' '.join(e.messages)
            return
        dice = periodo_del_nombre(base)
        if dice and self.periodo and dice != (self.periodo.year, self.periodo.month):
            # Ej.: el archivo es de octubre y la carga se hizo como noviembre. No se guarda: se corrige el período y se vuelve a subir.
            item['error'] = (f'El nombre dice {MESES[dice[1] - 1]} {dice[0]}, pero la carga es de '
                             f'{MESES[self.periodo.month - 1]} {self.periodo.year}.')
            return
        self.total += len(datos)
        if self.total > max_total_bytes():
            raise ErrorCarga('Los archivos pesan demasiado en total (ya descomprimidos). Subilos en tandas más chicas.')
        self.carpeta.mkdir(parents=True, exist_ok=True)
        item['archivo'] = f'{uuid.uuid4().hex}.pdf'          # nombre al azar: el del usuario nunca se usa como ruta
        (self.carpeta / item['archivo']).write_bytes(datos)
        r = emparejar(base, self.padron)
        item.update(employee_id=r.persona, metodo=r.metodo, mensaje=r.mensaje, candidatos=sorted(r.candidatos))

    def pdf_suelto(self, f):
        """Un PDF subido directamente."""
        self.agregar(f.name or 'recibo.pdf', _leer_limitado(f, max_por_archivo()), 'PDF')

    def zip(self, f):
        """Un ZIP subido: se revisa por dentro (cantidad de entradas, tamaño descomprimido) y se agrega cada PDF.
        Se ignoran las carpetas, los archivos ocultos, los enlaces, las rutas raras y lo que no sea PDF (se cuentan en `ignorados`)."""
        if f.size > max_zip_bytes():
            raise ErrorCarga(f'El ZIP «{os.path.basename(f.name)[:80]}» pesa más de {max_zip_bytes() // 1048576} MB.')
        try:
            zf = zipfile.ZipFile(f)
        except zipfile.BadZipFile:
            raise ErrorCarga(f'«{os.path.basename(f.name)[:80]}» no es un ZIP válido.')
        with zf:
            infos = zf.infolist()
            if len(infos) > max_entradas_zip():
                raise ErrorCarga(f'El ZIP trae demasiadas entradas ({len(infos)}): el máximo es {max_entradas_zip()}.')
            # Vigila lo realmente descomprimido (no lo que dice el encabezado, que puede mentir).
            if sum(i.file_size for i in infos) > max_total_bytes() * 20:
                raise ErrorCarga('El contenido del ZIP es desproporcionado: no se procesa.')
            origen = 'ZIP ' + os.path.basename(f.name)[:60]
            for info in infos:
                if info.is_dir():
                    continue
                nombre = info.filename
                partes = [p for p in nombre.replace('\\', '/').split('/') if p]
                if (_ruta_rara(nombre) or _es_enlace(info) or '__MACOSX' in partes or partes[-1].startswith('.')):
                    self.ignorados['rutas raras, ocultos o enlaces'] += 1
                    continue
                if not partes[-1].lower().endswith('.pdf'):
                    self.ignorados['que no son PDF'] += 1
                    continue
                # Con contraseña no se puede leer: se agrega igual, como item con error, para que se vea en la revisión.
                if info.flag_bits & 0x1:
                    self.agregar(nombre, b'', origen)
                    self.items[-1]['error'] = 'Está protegido con contraseña.'
                    self.items[-1]['archivo'] = ''
                    continue
                # Se descarta por el tamaño declarado sin descomprimir; `_leer_limitado` vuelve a controlarlo al leer.
                if info.file_size > max_por_archivo():
                    self.agregar(nombre, None, origen)
                    continue
                try:
                    with zf.open(info) as entrada:
                        datos = _leer_limitado(entrada, max_por_archivo())
                except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, OSError):
                    self.agregar(nombre, b'', origen)
                    self.items[-1]['error'] = 'Está dañado dentro del ZIP o usa una compresión que no se puede leer.'
                    continue
                self.agregar(nombre, datos, origen)


def _ajustar_etiqueta(items, periodo, etiqueta, etiqueta_auto):
    """Sueldo y aguinaldo del mismo mes no pueden compartir etiqueta (una persona = un recibo por etiqueta).
    Con la etiqueta automática, si todos los archivos dicen «Aguinaldo» se usa la de aguinaldo. Después, todo archivo cuyo nombre
    no coincide con la etiqueta (un aguinaldo en una carga de sueldo, o al revés) queda con error y no se carga."""
    validos = [i for i in items if not i['error']]
    if etiqueta_auto and validos and all(es_aguinaldo(i['nombre']) for i in validos):
        etiqueta = etiqueta_aguinaldo(periodo)
    de_aguinaldo = es_aguinaldo(etiqueta)
    for i in validos:
        if es_aguinaldo(i['nombre']) and not de_aguinaldo:
            i['error'] = f'El archivo es de aguinaldo y la carga es «{etiqueta}»: subilo en una carga de aguinaldo.'
        elif de_aguinaldo and not es_aguinaldo(i['nombre']) and periodo_del_nombre(i['nombre']):
            # Solo si el nombre es de los «Mes_Año_..._Legajo_N» del estudio: ahí la falta de «Aguinaldo» significa sueldo.
            i['error'] = f'El archivo no dice «Aguinaldo» y la carga es «{etiqueta}»: subilo en una carga de sueldo.'
    return etiqueta


def crear_tanda(usuario, periodo, etiqueta, reemplazar, archivos, etiqueta_auto=False):
    """Lee lo subido y deja una tanda en revisión. No toca ningún recibo. Lanza ErrorCarga si no se pudo.
    `etiqueta_auto`: la etiqueta no la escribió el usuario (se puede cambiar a la de aguinaldo según los archivos)."""
    # El id se genera antes de crear la tanda porque la carpeta temporal lleva ese nombre.
    tanda_id = uuid.uuid4()
    lector = _Lector(tanda_id, Padron(), periodo)
    try:
        for f in archivos:
            nombre = (f.name or '').lower()
            if nombre.endswith('.zip'):
                lector.zip(f)
            elif nombre.endswith('.pdf'):
                lector.pdf_suelto(f)
            else:
                lector.ignorados['que no son PDF ni ZIP'] += 1
        if not lector.items:
            raise ErrorCarga('No se encontró ningún PDF para cargar.')
        etiqueta = _ajustar_etiqueta(lector.items, periodo, etiqueta, etiqueta_auto)
        tanda = PayslipBatch.objects.create(
            id=tanda_id, period=periodo, label=etiqueta, replace=reemplazar, items=lector.items, created_by=usuario,
            summary={'ignorados': dict(lector.ignorados)})
    except BaseException:
        borrar_carpeta(tanda_id)          # si algo falla no tiene que quedar basura en el disco
        raise
    log.info('Carga de recibos %s: %s subió %s archivo(s) para %s', tanda.pk, usuario, len(lector.items), etiqueta)
    return tanda


# ------------------------------------------------------------------ simulación (no guarda nada)
ESTADOS = [  # (clave, texto, clase de color)
    ('listo', 'Se cargan', 'ok'), ('reemplaza', 'Reemplazan uno existente', 'info'), ('existe', 'Ya existen (se saltean)', 'mut'),
    ('sin_asignar', 'Sin asignar', 'err'), ('duplicado', 'Duplicados en la tanda', 'err'),
    ('error', 'Con error', 'err'), ('excluido', 'Excluidos', 'mut'),
]


def evaluar(tanda, padron=None):
    """Estado de cada archivo de la tanda. Devuelve (filas, conteo). Cada fila es el item más: estado, persona, avisos,
    id del recibo que reemplazaría.
    Reglas: un recibo es único por persona y etiqueta. Si la persona ya tiene uno con esa etiqueta y el mismo período,
    se reemplaza (solo si la tanda lo pide) o se saltea; si es de otro período, nunca se toca. Dos archivos de la misma
    persona en la tanda son «duplicado» y ninguno se carga hasta que se excluya uno. No escribe nada."""
    padron = padron or Padron()
    items = tanda.items
    por_persona = defaultdict(list)
    for it in items:
        if not it['excluido'] and not it['error'] and it['employee_id']:
            por_persona[it['employee_id']].append(it['n'])
    ids = [i for i in por_persona]
    # `existentes`: recibos que ya tiene la persona con la misma etiqueta. `otros`: otros recibos del mismo período
    # con otra etiqueta (solo para avisar, p. ej. un sueldo y un aguinaldo del mismo mes).
    existentes = {p.employee_id: p for p in PaySlip.objects.filter(employee_id__in=ids, label=tanda.label)}
    otros = defaultdict(list)
    for emp, etiqueta in (PaySlip.objects.filter(employee_id__in=ids, period=tanda.period).exclude(label=tanda.label)
                          .values_list('employee_id', 'label')):
        otros[emp].append(etiqueta)
    filas, conteo = [], {clave: 0 for clave, _t, _c in ESTADOS}
    for it in items:
        fila = dict(it, persona=padron.etiquetas.get(it['employee_id'], ''), avisos=[], reemplaza_pk=None)
        if it['excluido']:
            estado = 'excluido'
        elif it['error']:
            estado = 'error'
        elif not it['employee_id']:
            estado = 'sin_asignar'
        elif len(por_persona[it['employee_id']]) > 1:
            estado = 'duplicado'
            otros_n = [str(n) for n in por_persona[it['employee_id']] if n != it['n']]
            fila['avisos'].append('Hay otro archivo para esta persona en la tanda (n.º ' + ', '.join(otros_n) +
                                  '). Excluí uno o reasignalo.')
        elif it['employee_id'] in existentes and existentes[it['employee_id']].period != tanda.period:
            # Misma etiqueta pero otro período (p. ej. «SAC» de 12/2025 y de 06/2026): nunca se reemplaza.
            estado = 'existe'
            viejo = existentes[it['employee_id']].period
            fila['avisos'].append('Ya tiene un recibo «%s» de %s: no se toca. Usá una etiqueta distinta (con el mes y el año).'
                                  % (tanda.label, f'{MESES[viejo.month - 1]} {viejo.year}' if viejo else 'otro período'))
        elif it['employee_id'] in existentes:
            estado = 'reemplaza' if tanda.replace else 'existe'
            fila['reemplaza_pk'] = existentes[it['employee_id']].pk
            fila['avisos'].append('Ya tiene un recibo «%s».' % tanda.label +
                                  (' Se reemplaza (el archivo anterior se borra).' if tanda.replace
                                   else ' No se toca: tildá «Reemplazar existentes» si querés cambiarlo.'))
        else:
            estado = 'listo'
        if it['employee_id'] and otros.get(it['employee_id']) and estado in ('listo', 'reemplaza'):
            fila['avisos'].append('Ese mes ya tiene otro recibo: ' + ', '.join(f'«{e}»' for e in otros[it['employee_id']]) + '.')
        fila['estado'] = estado
        conteo[estado] += 1
        filas.append(fila)
    conteo['total'] = len(filas)
    conteo['a_guardar'] = conteo['listo'] + conteo['reemplaza']
    return filas, conteo


def corregir(tanda, padron, cambios):
    """Aplica las correcciones hechas a mano en la revisión. `cambios` = {n: {'excluir': bool, 'persona': texto o None}}
    (persona None = no se tocó). Devuelve la lista de avisos para mostrar. Guarda solo la tanda (nunca recibos)."""
    avisos = []
    for it in tanda.items:
        c = cambios.get(it['n'])
        if c is None:
            continue
        it['excluido'] = bool(c.get('excluir'))
        texto = c.get('persona')
        if texto is None or it['error']:
            continue
        actual = padron.etiquetas.get(it['employee_id'], '')
        if texto.strip() == actual:
            continue
        if not texto.strip():
            it.update(employee_id=None, metodo='', mensaje='Sin asignar (la sacaste a mano).')
            continue
        persona = padron.resolver_texto(texto)
        if persona is None:
            avisos.append(f'Archivo n.º {it["n"]}: «{texto[:60]}» no es una persona exacta de la lista; no se cambió.')
            continue
        it.update(employee_id=persona, metodo='manual', mensaje='Asignado a mano.')
    return avisos


# ------------------------------------------------------------------ aplicar
def _nombre_guardado(nombre_original):
    """Nombre seguro para guardar el PDF (sin carpetas ni caracteres raros, con la extensión conservada)."""
    nombre = get_valid_filename(os.path.basename(nombre_original)) or 'recibo.pdf'
    raiz, ext = os.path.splitext(nombre)
    return raiz[:100] + (ext or '.pdf')


def _borrar_archivo_si_nadie_lo_usa(storage, nombre):
    """Borra el archivo de un recibo reemplazado, salvo que otro recibo lo siga usando. Nunca lanza error."""
    try:
        if nombre and not PaySlip.objects.filter(file=nombre).exists():
            storage.delete(nombre)
    except Exception:       # corre después de confirmar: un fallo acá no puede deshacer ni romper la carga
        log.exception('No se pudo borrar el recibo reemplazado %s', nombre)


def _borrar_carpeta_seguro(tanda_id):
    """`borrar_carpeta` sin dejar subir errores (se usa después de confirmar la transacción)."""
    try:
        borrar_carpeta(tanda_id)
    except Exception:
        log.exception('No se pudo borrar la carpeta temporal de la tanda %s', tanda_id)


def aplicar(tanda, usuario):
    """Guarda los recibos de la tanda. Todo o nada: si algo falla no queda ningún recibo ni archivo nuevo.
    Devuelve el resumen, o None si la tanda ya se había aplicado (doble clic). Los archivos de recibos reemplazados y la
    carpeta temporal se borran solo después de confirmar la transacción."""
    storage = PaySlip._meta.get_field('file').storage
    nuevos = []
    confirmado = []          # se llena en el primer on_commit: después de eso los archivos nuevos ya son de recibos guardados
    try:
        with transaction.atomic():
            # «Reserva» la tanda para que dos clics seguidos no la ejecuten dos veces.
            if not PayslipBatch.objects.filter(pk=tanda.pk, status='uploaded').update(status='applied'):
                return None
            filas, conteo = evaluar(tanda)
            creados = reemplazados = 0
            detalle, viejos = [], []
            # Se guardan los recibos «listos» y los que reemplazan; el resto no se toca.
            for f in filas:
                if f['estado'] not in ('listo', 'reemplaza'):
                    continue
                ruta = carpeta_tanda(tanda.pk) / f['archivo']
                if not ruta.is_file():
                    raise ErrorCarga(f'Falta el archivo temporal de «{f["nombre"]}»: volvé a subir la tanda.')
                if f['estado'] == 'reemplaza':
                    recibo = PaySlip.objects.select_for_update().get(pk=f['reemplaza_pk'])
                    viejos.append(recibo.file.name)
                else:
                    recibo = PaySlip(employee_id=f['employee_id'], label=tanda.label)
                recibo.period, recibo.uploaded_by = tanda.period, usuario
                recibo.original_name, recibo.uploaded_at = f['nombre'][:150], timezone.now()
                with open(ruta, 'rb') as origen:
                    recibo.file.save(_nombre_guardado(f['nombre']), File(origen), save=False)
                nuevos.append(recibo.file.name)
                recibo.save()
                if f['estado'] == 'reemplaza':
                    reemplazados += 1
                else:
                    creados += 1
                detalle.append({'nombre': f['nombre'], 'persona': f['persona'],
                                'resultado': 'Reemplazado' if f['estado'] == 'reemplaza' else 'Cargado'})
            # Los que no se cargaron también figuran en el detalle, con el motivo.
            for f in filas:
                if f['estado'] not in ('listo', 'reemplaza'):
                    detalle.append({'nombre': f['nombre'], 'persona': f['persona'],
                                    'resultado': dict((c, t) for c, t, _x in ESTADOS)[f['estado']]})
            resumen = dict(tanda.summary or {})
            resumen.update(conteo=conteo, creados=creados, reemplazados=reemplazados, detalle=detalle[:2000],
                           detalle_total=len(detalle))
            PayslipBatch.objects.filter(pk=tanda.pk).update(status='applied', applied_at=timezone.now(), summary=resumen,
                                                            items=[])
            # Lo que toca el disco va en `on_commit`: solo se borran el archivo viejo y la carpeta temporal si la base confirmó.
            transaction.on_commit(lambda: confirmado.append(True))
            for viejo in viejos:
                transaction.on_commit(lambda v=viejo: _borrar_archivo_si_nadie_lo_usa(storage, v))
            transaction.on_commit(lambda: _borrar_carpeta_seguro(tanda.pk))
    except BaseException:
        if confirmado:                      # la base ya tiene los recibos: sus archivos no se tocan
            raise
        for nombre in nuevos:               # lo que ya se escribió en el disco no se deshace solo con la transacción
            try:
                storage.delete(nombre)
            except OSError:
                pass
        raise
    log.info('Carga de recibos %s: %s cargó %s recibo(s) nuevos y reemplazó %s («%s», %s)', tanda.pk, usuario, creados,
             reemplazados, tanda.label, tanda.period)
    return resumen


def cancelar(tanda):
    """Cancela una tanda en revisión y borra sus archivos. Devuelve False si ya no estaba en revisión (p. ej. ya se aplicó)."""
    if PayslipBatch.objects.filter(pk=tanda.pk, status='uploaded').update(status='cancelled', items=[]):
        borrar_carpeta(tanda.pk)
        return True
    return False
