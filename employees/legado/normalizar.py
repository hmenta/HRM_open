"""Funciones puras para pasar los valores del sistema anterior a los del RRHH nuevo (sin acceso a la base).

Los datos viejos vienen sucios (textos con espacios, fechas «vacías» de SQL Server en 1900, horas con fracciones, motivos de
baja escritos a mano, períodos de recibos como «Septiempre 2020»). Estas funciones los llevan a valores limpios o a None/'' y
nunca fallan por un dato raro: lo que no se entiende se devuelve vacío para que el importador lo cuente como aviso.
"""
import datetime as dt
import difflib
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from django.utils.text import slugify


# ---------------------------------------------------------------- textos y números
def texto(valor):
    """Texto recortado; None si viene vacío."""
    if valor is None:
        return None
    t = str(valor).strip()
    return t or None


def texto_o_vacio(valor, largo=None):
    """Como `texto`, pero devuelve '' en vez de None y, si se pasa `largo`, corta a ese largo (para campos con max_length)."""
    t = texto(valor) or ''
    return t[:largo] if largo else t


def sin_acentos(t):
    """Saca los acentos y diacríticos (descomposición NFKD)."""
    return ''.join(c for c in unicodedata.normalize('NFKD', t) if not unicodedata.combining(c))


def clave_texto(t):
    """Para comparar textos: minúsculas, sin acentos y sin espacios de más."""
    return re.sub(r'\s+', ' ', sin_acentos(str(t or '')).lower()).strip()


def entero(valor):
    """Convierte a int tolerando '12', '12.0' y números; None si está vacío o no se entiende."""
    if valor is None or valor == '':
        return None
    try:
        return int(float(str(valor).strip()))
    except (TypeError, ValueError):
        return None


def decimal(valor, cero_es_vacio=False):
    """Convierte a Decimal con 2 decimales (acepta coma decimal). None si no se entiende; con `cero_es_vacio`, el 0 también da None."""
    if valor is None or str(valor).strip() == '':
        return None
    try:
        d = Decimal(str(valor).strip().replace(',', '.'))
    except InvalidOperation:
        return None
    if cero_es_vacio and d == 0:
        return None
    return d.quantize(Decimal('0.01'))


def booleano(valor):
    """0/1, 'True'/'False', bit → bool; vacío → None."""
    if valor is None or str(valor).strip() == '':
        return None
    t = str(valor).strip().lower()
    if t in ('1', 'true', 't', 's', 'si', 'sí', 'y', 'yes', '-1'):
        return True
    if t in ('0', 'false', 'f', 'n', 'no'):
        return False
    return None


def solo_digitos(valor):
    """Deja solo los dígitos del texto."""
    return re.sub(r'\D', '', str(valor or ''))


def formatear_cuil(valor):
    """'20301112224' → '20-30111222-4'; lo que no tenga 11 dígitos queda tal cual (recortado)."""
    d = solo_digitos(valor)
    if len(d) == 11:
        return f'{d[:2]}-{d[2:10]}-{d[10]}'
    return texto(valor)


# ---------------------------------------------------------------- fechas y horas
def fecha(valor):
    """'2004-06-07' o '2015-07-10T00:00:00' → date. Fechas «vacías» de SQL Server (1900-01-01) → None."""
    t = texto(valor)
    if not t:
        return None
    try:
        d = dt.date.fromisoformat(t[:10])
    except ValueError:
        return None
    if d.year <= 1900:
        return None
    return d


def fecha_hora(valor):
    """Texto ISO → datetime ingenuo (sin zona); None si no se puede."""
    t = texto(valor)
    if not t:
        return None
    try:
        d = dt.datetime.fromisoformat(t.replace(' ', 'T')[:26])
    except ValueError:
        f = fecha(t)
        return dt.datetime.combine(f, dt.time()) if f else None
    if d.year <= 1900:
        return None
    return d


def hora(valor):
    """'08:15:00', '08:15:00.0000000', '8:15' → time; None si no se puede."""
    t = texto(valor)
    if not t:
        return None
    if 'T' in t:
        t = t.split('T', 1)[1]
    m = re.match(r'^(\d{1,2}):(\d{2})(?::(\d{2}))?', t)
    if not m:
        return None
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    if h > 23 or mi > 59 or s > 59:
        return None
    return dt.time(h, mi, s)


def horas_hhmm(valor):
    """Duración guardada como hora del día ('07:45:00') → '07:45'."""
    h = hora(valor)
    return f'{h.hour:02d}:{h.minute:02d}' if h else ''


# ---------------------------------------------------------------- colores
def color_windows(valor):
    """Color de Windows (entero 0x00BBGGRR) → '#rrggbb'. Negativos o colores de sistema → ''."""
    n = entero(valor)
    if n is None or n < 0 or n > 0xFFFFFF:
        return ''
    r, g, b = n & 0xFF, (n >> 8) & 0xFF, (n >> 16) & 0xFF
    return f'#{r:02x}{g:02x}{b:02x}'


# ---------------------------------------------------------------- motivo de baja
MOTIVOS_BAJA = (
    'Renuncia', 'Despido', 'Desvinculación', 'Fin de práctica profesional', 'Fin del período de prueba',
    'Reestructuración', 'Fin de contrato', 'Fallecimiento', 'Otro',
)


def motivo_baja(valor):
    """(motivo normalizado, reconocido). Texto vacío → (None, True). Lo dudoso → ('Otro', False)."""
    t = clave_texto(valor)
    if not t:
        return None, True
    t = t.rstrip('.?! ')
    # Orden: lo más específico primero («Despido FPP?» es una práctica, no un despido).
    if 'fpp' in t or 'practica' in t or 'pasant' in t:
        return 'Fin de práctica profesional', True
    if 'prueba' in t:
        return 'Fin del período de prueba', True
    if 'reestructura' in t or 'restructura' in t:
        return 'Reestructuración', True
    if 'contrato' in t:
        return 'Fin de contrato', True
    if 'fallec' in t:
        return 'Fallecimiento', True
    if t.startswith('renuncia'):
        return 'Renuncia', True
    if t in ('d', 'despido', 'despido sin causa', 'despido con causa') or t.startswith('despido'):
        return 'Despido', True
    if t.startswith('desvincula'):
        return 'Desvinculación', True
    if t in ('otro', 'otros', 'xx', 'x', '-', 'otro motivo') or t.startswith('no se present'):
        return 'Otro', True
    return 'Otro', False


# ---------------------------------------------------------------- período de los recibos
MESES = {
    'enero': 1, 'febrero': 2, 'marzo': 3, 'abril': 4, 'mayo': 5, 'junio': 6, 'julio': 7, 'agosto': 8,
    'septiembre': 9, 'setiembre': 9, 'octubre': 10, 'noviembre': 11, 'diciembre': 12,
}
_ABREV = {
    'ene': 1, 'feb': 2, 'mar': 3, 'abr': 4, 'may': 5, 'jun': 6, 'jul': 7, 'ago': 8, 'sep': 9, 'sept': 9, 'set': 9,
    'oct': 10, 'nov': 11, 'dic': 12,
}
# Palabras de los recibos que se parecen a un mes pero no lo son.
_NO_MES = {'aguinaldo', 'sueldo', 'sueldos', 'recibo', 'final', 'liquidacion', 'vacaciones', 'semestre', 'primer',
           'segundo', 'ajuste', 'retroactivo', 'premio', 'bono', 'complementaria', 'quincena', 'adelanto', 'anticipo',
           'sac', 'mensual', 'marzos', 'junta', 'mayor', 'julian'}


def mes_de_palabra(palabra):
    """Nombre de mes en castellano, también abreviado o mal escrito («Septiempre», «Septimbre», «Agsoto») → 1..12."""
    p = sin_acentos(palabra).lower().strip('.')
    if p in MESES:
        return MESES[p]
    if p in _ABREV:
        return _ABREV[p]
    if len(p) < 5 or p in _NO_MES:
        return None
    # Último recurso: errores de tipeo («Septimbre», «Agsoto»). El corte 0.78 es estricto para no confundir otras palabras con un mes.
    parecido = difflib.get_close_matches(p, MESES.keys(), n=1, cutoff=0.78)
    return MESES[parecido[0]] if parecido else None


def _anio(texto_anio):
    """Año de 2 o 4 dígitos → año completo (los de 2 dígitos son 20xx). None si queda fuera de 1990-2099 (descarta números que no son años)."""
    a = int(texto_anio)
    if a < 100:
        a += 2000
    return a if 1990 <= a <= 2099 else None


def periodo_recibo(etiqueta):
    """Deduce el período liquidado del texto del recibo.

    Devuelve (fecha del primer día del mes o None, año o None). Ejemplos:
      'Septiempre 2020' → (2020-09-01, 2020)   'Sueldo Mayo 2021' → (2021-05-01, 2021)
      '03/2019' → (2019-03-01, 2019)            '2019-03' → (2019-03-01, 2019)
      '1er SAC 2020' → (2020-06-01, 2020)       'SAC 2020' → (None, 2020)        'Vacaciones' → (None, None)
    """
    t = sin_acentos(str(etiqueta or '')).lower()
    if not t.strip():
        return None, None
    # mm/aaaa, mm-aaaa, mm.aaaa
    m = re.search(r'(?<!\d)(0?[1-9]|1[0-2])\s*[/\-.]\s*((?:19|20)\d{2})(?!\d)', t)
    if m:
        a = _anio(m.group(2))
        if a:
            return dt.date(a, int(m.group(1)), 1), a
    # aaaa-mm, aaaa/mm
    m = re.search(r'(?<!\d)((?:19|20)\d{2})\s*[/\-.]\s*(0?[1-9]|1[0-2])(?!\d)', t)
    if m:
        a = _anio(m.group(1))
        if a:
            return dt.date(a, int(m.group(2)), 1), a
    # aaaamm pegado (202003)
    m = re.search(r'(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])(?!\d)', t)
    if m:
        a = _anio(m.group(1))
        if a:
            return dt.date(a, int(m.group(2)), 1), a
    # mmaaaa pegado (092017)
    m = re.search(r'(?<!\d)(0[1-9]|1[0-2])((?:19|20)\d{2})(?!\d)', t)
    if m:
        a = _anio(m.group(2))
        if a:
            return dt.date(a, int(m.group(1)), 1), a
    # Ningún formato numérico cerró: se busca un año suelto y un nombre de mes por separado.
    anios = [a for a in (_anio(x) for x in re.findall(r'(?<!\d)((?:19|20)\d{2})(?!\d)', t)) if a]
    palabras = re.findall(r'[a-z]+', t)
    mes = None
    for p in palabras:
        mes = mes_de_palabra(p)
        if mes:
            break
    anio = anios[0] if anios else None
    if mes is None:
        # Aguinaldo: 1er SAC (junio) y 2do SAC (diciembre)
        if 'sac' in palabras or 'aguinaldo' in palabras:
            if re.search(r'(1|primer|1er|1ro|1º|1°)\s*(sac|aguinaldo|semestre)|(sac|aguinaldo)\s*(1|primer|1er|1ro)\b', t) or \
                    'primer semestre' in t or '1er semestre' in t:
                mes = 6
            elif re.search(r'(2|segundo|2do|2º|2°)\s*(sac|aguinaldo|semestre)|(sac|aguinaldo)\s*(2|segundo|2do)\b', t) or \
                    'segundo semestre' in t or '2do semestre' in t:
                mes = 12
    if mes and anio is None:
        # Mes con año de dos dígitos: «Mayo 21», «Mayo-21»
        m = re.search(r'[a-z]\s*[\-/ ]\s*(\d{2})(?!\d)', t)
        if m:
            anio = _anio(m.group(1))
    if mes and anio:
        return dt.date(anio, mes, 1), anio
    return None, anio


# ---------------------------------------------------------------- nombres de archivo
def slug(texto_libre, largo=60, defecto='archivo'):
    """Texto libre → fragmento apto para nombre de archivo (minúsculas, sin acentos ni símbolos); `defecto` si queda vacío."""
    s = slugify(re.sub(r'[^\w\s-]', ' ', sin_acentos(str(texto_libre or ''))))[:largo].strip('-')
    return s or defecto


def extension(tipo):
    """Tipo detectado en la exportación ('pdf', 'jpg', 'tif', 'ole'...) → extensión con punto."""
    t = (tipo or 'bin').lower()
    return {'jpeg': '.jpg', 'tiff': '.tif'}.get(t, f'.{t}')
