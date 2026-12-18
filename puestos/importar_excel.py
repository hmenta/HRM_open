"""Lectura de los Excel de puestos (SIN tocar la base de datos): modelo de valuación, descripciones, matriz y ranking.

Cada función `leer_*` recibe la ruta (o un archivo abierto, para la pantalla de subida) y devuelve una estructura de datos más una
lista de ADVERTENCIAS (textos en español) para mostrar al usuario. Solo se lanza `ImportacionError` cuando el archivo no se puede
interpretar de ninguna manera (le falta una hoja, no es un Excel).

Quién las usa: el comando `manage.py importar_puestos` (que las guarda con puestos/importacion.py) y, más adelante, la pantalla de
«Importar xlsx».

Datos de los archivos = datos NO confiables: solo se leen valores de celdas (con `data_only=True`, es decir los valores calculados que
dejó guardados Excel); jamás se evalúa ni se ejecuta nada de adentro.

Los dos diseños de la hoja «Valuación»:
  * normal:  títulos de sección y números de nivel en la columna B, marca «x» en C, descripción en E, especificación en H;
  * corrido: lo mismo una columna a la izquierda (A / B / D / G).
Se detecta buscando «1) ESTUDIOS» en la columna A o B.
"""
import os
import re
import unicodedata
import warnings
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import openpyxl

# Estructura del modelo (identificadores internos, no datos de la empresa): sección de la hoja «Valuación» -> código del factor.
CODIGOS_SECCION = {1: 'educacion', 2: 'idioma', 3: 'tecnologias', 4: 'experiencia', 5: 'blandas', 7: 'impacto', 8: 'confidencial',
                   9: 'decisiones', 10: 'contactos', 11: 'complejidad'}
GRUPO_LIDERAZGO = 'Liderazgo de personal'
# Orden de los 13 factores tal como aparecen en las planillas (la sección 6 tiene tres sub-bloques: directa, indirecta y niveles a cargo).
ORDEN_FACTORES = ('educacion', 'idioma', 'tecnologias', 'experiencia', 'blandas', 'directa', 'indirecta', 'niveles_cargo', 'impacto',
                  'confidencial', 'decisiones', 'contactos', 'complejidad')
# Los factores cuyo nivel 1 suma puntos (si la matriz no lo contradice).
NIVEL_1_PUNTUA = {'educacion', 'complejidad'}
CODIGO_BLANDAS = 'blandas'
TIPOS_EXCEL = ('.xlsx', '.xlsm')


class ImportacionError(ValueError):
    """El archivo no se puede interpretar (falta una hoja, no es un Excel, etc.)."""


# ---------------------------------------------------------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------------------------------------------------------
def normalizar(texto):
    """Para COMPARAR nombres: sin tildes, en minúsculas, sin puntuación y con los espacios simplificados.
    «Honestidad » == «honestidad»; «Operario de Ensayo (Zona Norte)» == «operario de ensayo zona norte»."""
    if texto is None:
        return ''
    t = unicodedata.normalize('NFKD', str(texto))
    t = ''.join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', t)).strip()


def limpiar(texto):
    """Texto de una celda: sin espacios sobrantes (también los dobles). Vacío si no hay nada."""
    if texto is None:
        return ''
    return re.sub(r'[ \t]+', ' ', str(texto)).strip()


# Palabras que van en minúscula dentro de un nombre (salvo al principio o al final) y siglas que se respetan en mayúscula.
_PALABRAS_CHICAS = {'de', 'del', 'la', 'las', 'los', 'el', 'y', 'e', 'o', 'al', 'en', 'con', 'para', 'por'}
_SIGLAS = {'rrhh', 'it', 'bo', 'hys', 'erp', 'crm'}


def titulo(texto):
    """«JEFE DE ÁREA DE TALLER» -> «Jefe de Área de Taller». Solo transforma lo que viene todo en mayúsculas (si ya tiene
    minúsculas se respeta tal cual). Respeta las siglas (RRHH, ERP...) y deja en minúscula artículos y preposiciones."""
    t = re.sub(r'\s+', ' ', str(texto or '')).strip()
    t = re.sub(r'(?i)\brr\.?\s?hh\.?', 'RRHH', t)
    if not t or t != t.upper():
        return t
    bajo = t.lower()
    palabras = list(re.finditer(r'[^\W\d_]+', bajo))
    ultimo = len(palabras) - 1
    salida, pos = [], 0
    for i, m in enumerate(palabras):
        w = m.group()
        if w in _SIGLAS:
            nuevo = w.upper()
        elif w in _PALABRAS_CHICAS and 0 < i < ultimo:
            nuevo = w
        else:
            nuevo = w.capitalize()
        salida.append(bajo[pos:m.start()] + nuevo)       # lo que no es palabra (números, paréntesis, barras) se conserva
        pos = m.end()
    salida.append(bajo[pos:])
    return ''.join(salida)


def _recortar_titulo(texto, largo=150):
    """Título corto de un factor a partir del encabezado de sección (sin el «N)», sin el paréntesis aclaratorio ni lo que sigue
    al primer punto)."""
    t = re.sub(r'^\s*\d+\s*\)\s*', '', str(texto))
    t = re.sub(r'\s*\(.*', '', t)
    t = t.split('. ')[0].strip(' .')
    return titulo(t)[:largo]


# ---------------------------------------------------------------------------------------------------------------------------
# Libros y celdas
# ---------------------------------------------------------------------------------------------------------------------------
# Un .xlsx es un zip: el límite de 5 MB de la subida es del archivo COMPRIMIDO. Una planilla real descomprimida pesa ~250 KB, así
# que más de 30 MB es una planilla rara o un «zip bomb» que dejaría al servidor sin memoria: se rechaza antes de abrirla.
MAX_DESCOMPRIMIDO = 30 * 1024 * 1024


def _controlar_tamano(ruta):
    """Lanza ImportacionError si el .xlsx descomprimido pesaría más de MAX_DESCOMPRIMIDO (no descomprime nada para saberlo)."""
    try:
        with zipfile.ZipFile(ruta) as z:
            total = sum(i.file_size for i in z.infolist())
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ImportacionError(f'No se pudo leer el archivo como Excel ({type(exc).__name__}).') from exc
    finally:
        if hasattr(ruta, 'seek'):
            ruta.seek(0)
    if total > MAX_DESCOMPRIMIDO:
        raise ImportacionError('La planilla es demasiado grande una vez descomprimida (¿tiene hojas o formatos de más?).')


def abrir(ruta):
    """Abre un Excel solo para leer valores (los calculados que dejó guardados). `ruta` puede ser un archivo abierto."""
    if isinstance(ruta, (str, os.PathLike)) and os.path.splitext(str(ruta))[1].lower() not in TIPOS_EXCEL:
        raise ImportacionError(f'«{os.path.basename(str(ruta))}» no es un archivo .xlsx.')
    _controlar_tamano(ruta)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            return openpyxl.load_workbook(ruta, data_only=True)
    except Exception as exc:        # zip dañado, no es un Excel, etc.
        raise ImportacionError(f'No se pudo leer el archivo como Excel ({type(exc).__name__}).') from exc


def hoja(libro, nombre):
    """La hoja cuyo nombre (normalizado) coincide con `nombre`. Lanza ImportacionError si no existe."""
    buscado = normalizar(nombre)
    for ws in libro.worksheets:
        if normalizar(ws.title) == buscado:
            return ws
    raise ImportacionError(f'Falta la hoja «{nombre}».')


def _v(ws, fila, col):
    """Valor de una celda (None si está vacía)."""
    return ws.cell(row=fila, column=col).value


def _txt(ws, fila, col):
    """Texto limpio de una celda. Las fórmulas sin calcular («=...») y las fechas/booleanos se descartan."""
    v = _v(ws, fila, col)
    if v is None or isinstance(v, (bool, datetime, date)):
        return ''
    t = limpiar(v)
    return '' if t.startswith('=') else t


def _num(valor):
    """Decimal o None. Acepta int, float y texto numérico; ignora lo demás."""
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return Decimal(str(valor))
    try:
        return Decimal(str(valor).strip().replace(',', '.'))
    except Exception:
        return None


def _entero(valor):
    """int si la celda es un número entero (1, 2.0), si no None. El texto «3» no cuenta (los números de nivel son números)."""
    if isinstance(valor, str):
        return None
    n = _num(valor)
    if n is None or n != n.to_integral_value():
        return None
    return int(n)


def _fecha(valor):
    if isinstance(valor, datetime):
        return valor.date()
    return valor if isinstance(valor, date) else None


# ---------------------------------------------------------------------------------------------------------------------------
# Hoja «Valuación»: factores, niveles, marcas, competencias, organigrama
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class NivelLeido:
    numero: int
    descripcion: str = ''
    ejemplo: str = ''
    marcado: bool = False


@dataclass
class FactorLeido:
    """Un factor leído de la hoja «Valuación»: sus niveles (con texto), cuáles están marcados y la especificación."""
    codigo: str
    nombre: str
    grupo: str = ''
    orden: int = 0
    niveles: list = field(default_factory=list)
    especificacion: str = ''

    @property
    def cantidad_niveles(self):
        return len(self.niveles)

    @property
    def marcas(self):
        """Números de los niveles marcados con «x»."""
        return [n.numero for n in self.niveles if n.marcado]


@dataclass
class ValuacionLeida:
    diseno: str                         # 'normal' o 'corrido'
    factores: list                      # [FactorLeido] en el orden de la planilla
    blandas: list                       # [(nombre, nivel)] hasta 5, por orden de importancia
    calidad: list                       # [(nombre, nivel)] Calidad / Medio ambiente
    supervisor_inmediato: str = ''
    asistente: str = ''
    subordinados: str = ''
    puntos_excel: Decimal = None        # el total que dejó calculado el Excel (para controlar)


_RE_SECCION = re.compile(r'^\s*(\d{1,2})\s*\)\s*(.*)$')
# La hoja «Valuación» real tiene ~180 filas. Se lee hasta acá aunque `max_row` diga más: una celda con formato en la fila 1.048.576
# (común en planillas copiadas) haría recorrer, y CREAR en memoria, millones de celdas (segundos y cientos de MB por archivo).
_MAX_FILAS_VALUACION = 400
_RE_LETRA = re.compile(r'^\s*[a-e]\s*\)\s*$', re.I)
_RE_ESPEC = re.compile(r'^\s*especi(?:alidad|ficaci[oó]n)\s*:\s*', re.I)


def _detectar_corrimiento(ws):
    """Corrimiento de columnas: 0 (diseño normal) o -1 (corrido una columna a la izquierda), buscando «1) ESTUDIOS» en B o en A."""
    for fila in range(1, 30):
        for col, corr in ((2, 0), (1, -1)):
            t = _v(ws, fila, col)
            if isinstance(t, str):
                m = _RE_SECCION.match(t)
                if m and int(m.group(1)) == 1 and 'estudio' in normalizar(t):
                    return corr
    raise ImportacionError('La hoja «Valuación» no tiene la sección «1) ESTUDIOS» (¿es una planilla del modelo?).')


def _leer_valuacion(ws, advertencias):
    corr = _detectar_corrimiento(ws)
    # Columnas del diseño normal + corrimiento (B/C/D/E/F/H/I/J).
    c_sec = c_num = 2 + corr
    c_marca, c_letra, c_desc, c_nivcomp = 3 + corr, 4 + corr, 5 + corr, 6 + corr
    c_espec, c_cal, c_nivcal = 8 + corr, 9 + corr, 10 + corr
    factores, actual, modo = [], None, None
    blandas, calidad, org = [], [], {}
    ultimo_nivel = None
    espec_lineas = {}

    def abrir_factor(codigo, nombre, grupo=''):
        f = FactorLeido(codigo=codigo, nombre=nombre, grupo=grupo, orden=ORDEN_FACTORES.index(codigo) + 1)
        factores.append(f)
        espec_lineas[codigo] = []
        return f

    for fila in range(1, min(ws.max_row, _MAX_FILAS_VALUACION) + 1):
        t = _v(ws, fila, c_sec)
        if isinstance(t, str) and t.strip():
            m = _RE_SECCION.match(t)
            nt = normalizar(t)
            if m:                                   # encabezado de sección: «N) TÍTULO»
                n = int(m.group(1))
                ultimo_nivel = None
                if n == 6:
                    actual, modo = None, 'liderazgo'
                elif n == 5:
                    actual, modo = abrir_factor('blandas', _recortar_titulo(t)), 'competencias'
                elif n in CODIGOS_SECCION:
                    actual, modo = abrir_factor(CODIGOS_SECCION[n], _recortar_titulo(t)), 'niveles'
                else:
                    advertencias.append(f'Fila {fila}: sección «{n})» desconocida; se ignora.')
                    actual, modo = None, None
                continue
            if modo == 'liderazgo' and (nt.startswith('en forma directa') or nt.startswith('en forma indirecta')
                                        or nt.startswith('tipo de niveles')):
                codigo = ('directa' if nt.startswith('en forma directa') else 'indirecta' if nt.startswith('en forma indirecta')
                          else 'niveles_cargo')
                actual = abrir_factor(codigo, _recortar_titulo(t), GRUPO_LIDERAZGO)
                ultimo_nivel = None
                continue
            if nt.startswith('organigrama'):
                actual, modo, ultimo_nivel = None, 'organigrama', None
                continue
        if modo in ('niveles', 'liderazgo') and actual is not None:
            num = _entero(_v(ws, fila, c_num))
            desc = _txt(ws, fila, c_desc)
            if num is not None and 1 <= num <= 6:
                ultimo_nivel = NivelLeido(numero=num, descripcion=desc, marcado=_txt(ws, fila, c_marca).lower() == 'x')
                actual.niveles.append(ultimo_nivel)
            elif desc and ultimo_nivel is not None:
                if normalizar(desc).startswith('ej'):
                    ultimo_nivel.ejemplo = (ultimo_nivel.ejemplo + '\n' + desc).strip()
                else:                               # el texto del nivel sigue en la fila de abajo
                    ultimo_nivel.descripcion = (ultimo_nivel.descripcion + ' ' + desc).strip()
            esp = _RE_ESPEC.sub('', _txt(ws, fila, c_espec)).strip()
            if esp:
                espec_lineas[actual.codigo].append(esp)
        elif modo == 'competencias':
            if _RE_LETRA.match(str(_v(ws, fila, c_letra) or '')):
                nombre, nivel = _txt(ws, fila, c_desc), _entero(_v(ws, fila, c_nivcomp))
                if nombre:
                    if nivel is None or not 1 <= nivel <= 5:
                        advertencias.append(f'Fila {fila}: la competencia «{nombre}» no tiene un nivel válido (1 a 5); se ignora.')
                    else:
                        blandas.append((nombre, nivel))
                ncal, vcal = _txt(ws, fila, c_cal), _entero(_v(ws, fila, c_nivcal))
                if ncal:
                    if vcal is None or not 1 <= vcal <= 5:
                        advertencias.append(f'Fila {fila}: «{ncal}» (Calidad) no tiene un nivel válido (1 a 5); se ignora.')
                    else:
                        calidad.append((ncal, vcal))
        elif modo == 'organigrama':
            nt = normalizar(_txt(ws, fila, c_desc))
            clave = ('supervisor_inmediato' if nt.startswith('supervisor inmediato') else 'asistente' if nt.startswith('asistente')
                     else 'subordinados' if nt.startswith('subordinados') else None)
            if clave and clave not in org:
                for col in range(c_desc + 1, c_desc + 12):      # el primer valor no vacío a la derecha del rótulo
                    valor = _txt(ws, fila, col)
                    if valor:
                        org[clave] = titulo(valor)
                        break

    for f in factores:
        f.especificacion = '\n'.join(espec_lineas.get(f.codigo, []))
    # Controles de estructura y de marcas.
    codigos = [f.codigo for f in factores]
    faltan = [c for c in ORDEN_FACTORES if c not in codigos]
    if faltan:
        advertencias.append('No se encontraron estos factores en la hoja «Valuación»: ' + ', '.join(faltan) + '.')
    for f in factores:
        if f.codigo == CODIGO_BLANDAS:
            continue
        if not f.niveles:
            advertencias.append(f'El factor «{f.nombre}» no tiene niveles.')
        elif len(f.marcas) == 0:
            advertencias.append(f'El factor «{f.nombre}» no tiene ningún nivel marcado.')
        elif len(f.marcas) > 1:
            advertencias.append(f'El factor «{f.nombre}» tiene más de un nivel marcado ({", ".join(map(str, f.marcas))}).')
    if not blandas:
        advertencias.append('No hay competencias blandas cargadas.')
    puntos = None
    for fila in range(140, 165):                  # el total de puntos que calculó Excel está al final, 4 columnas a la derecha de «Puntos»
        if normalizar(_v(ws, fila, 12 + corr)) == 'puntos':
            puntos = _num(_v(ws, fila + 0, 16 + corr))
            break
    return ValuacionLeida(diseno='normal' if corr == 0 else 'corrido', factores=factores, blandas=blandas, calidad=calidad,
                          supervisor_inmediato=org.get('supervisor_inmediato', ''), asistente=org.get('asistente', ''),
                          subordinados=org.get('subordinados', ''), puntos_excel=puntos)


def leer_factores_modelo(ruta):
    """Factores y niveles (con sus textos y ejemplos) de la hoja «Valuación» del modelo. Devuelve ([FactorLeido], advertencias).
    Las marcas «x» del modelo (que es un ejemplo) se ignoran al guardar."""
    libro = abrir(ruta)
    adv = []
    val = _leer_valuacion(hoja(libro, 'Valuación'), adv)
    return val.factores, adv


# ---------------------------------------------------------------------------------------------------------------------------
# Hoja «Factores y Puntos»: ponderaciones y puntos de los niveles
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class PonderacionLeida:
    codigo: str
    nombre: str
    ponderacion: Decimal
    puntos: dict            # {número de nivel: puntos}


def leer_ponderaciones(ruta):
    """Ponderación y puntos de cada nivel (hoja «Factores y Puntos»: de la matriz o del modelo). CONFIDENCIAL.

    Devuelve (puntos_totales, [PonderacionLeida] en el orden de ORDEN_FACTORES, advertencias). Los valores salen de las celdas
    calculadas; si falta alguno se calcula con la misma fórmula del Excel (J = total * ponderación; puntos = J / niveles * nivel)."""
    from .valuacion import puntos_por_nivel
    libro = abrir(ruta)
    ws = hoja(libro, 'Factores y Puntos')
    adv = []
    # La matriz tiene UNA tabla; el modelo (y cada descripción) tiene DOS: la de arriba es de trabajo y la de abajo (filas 33-46) es
    # la de valores fijos, que es la que usan las fórmulas de la hoja «Valuación». Por eso se toma la ÚLTIMA fila «Factores».
    cabeceras = [f for f in range(1, 80) if normalizar(_v(ws, f, 2)) == 'factores']
    if not cabeceras:
        raise ImportacionError('En «Factores y Puntos» no se encontró la tabla de factores (fila «Factores»).')
    cabecera = cabeceras[-1]
    filas, total_fila = [], None
    for f in range(cabecera + 1, cabecera + 40):
        etiqueta = normalizar(_v(ws, f, 2))
        if etiqueta == 'total':
            total_fila = f
            break
        if etiqueta and _num(_v(ws, f, 3)) is not None:
            filas.append(f)
    # La fila de «Liderazgo de personal» es solo un título: su ponderación es la suma de las tres siguientes.
    datos = [f for f in filas if not normalizar(_v(ws, f, 2)).startswith('liderazgo')]
    if len(datos) != len(ORDEN_FACTORES):
        raise ImportacionError(f'En «Factores y Puntos» hay {len(datos)} factores y se esperaban {len(ORDEN_FACTORES)}.')
    puntos_totales = _num(_v(ws, total_fila, 10)) if total_fila else None
    if puntos_totales is None:
        puntos_totales = sum((_num(_v(ws, f, 10)) or 0 for f in datos), Decimal('0')) or None
        adv.append('No se encontró el total de puntos de la matriz; se tomó la suma de los factores.')
    resultado = []
    for codigo, f in zip(ORDEN_FACTORES, datos):
        cantidad = 6 if codigo == 'niveles_cargo' else 5
        pond = _num(_v(ws, f, 3))
        puntos = {n: _num(_v(ws, f, 3 + n)) for n in range(1, cantidad + 1)}
        if any(v is None for v in puntos.values()):
            n1 = puntos[1] is not None and puntos[1] > 0
            calc = puntos_por_nivel(puntos_totales or 0, pond, cantidad, n1 or codigo in NIVEL_1_PUNTUA)
            puntos = {n: (v if v is not None else calc[n]) for n, v in puntos.items()}
            adv.append(f'Algunos puntos de «{limpiar(_v(ws, f, 2))}» no estaban calculados en el Excel; se calcularon con la fórmula.')
        resultado.append(PonderacionLeida(codigo, limpiar(_v(ws, f, 2)), pond, puntos))
    if abs(sum(r.ponderacion for r in resultado) - 1) > Decimal('0.0001'):
        adv.append('Las ponderaciones no suman 100 %.')
    return puntos_totales, resultado, adv


# ---------------------------------------------------------------------------------------------------------------------------
# Diccionario de competencias
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class CompetenciaLeida:
    nombre: str
    definicion: str
    grupo: str          # 'todos' | 'liderazgo' | 'calidad'
    orden: int


def leer_diccionario(ruta):
    """Diccionario (hoja «Diccionario Competencias»): columna A marca el grupo, B el nombre, C la definición.
    Devuelve ([CompetenciaLeida], advertencias). Los nombres quedan limpios (sin espacios de más)."""
    libro = abrir(ruta)
    ws = hoja(libro, 'Diccionario Competencias')
    adv, salida, grupo, vistos = [], [], 'todos', set()
    for fila in range(1, ws.max_row + 1):
        marca = normalizar(_v(ws, fila, 1))
        if marca.startswith('aplican'):
            grupo = 'liderazgo' if 'liderazgo' in marca else 'calidad' if 'calidad' in marca else 'todos'
        nombre = limpiar(_v(ws, fila, 2))
        if not nombre:
            continue
        clave = normalizar(nombre)
        if clave in vistos:
            adv.append(f'La competencia «{nombre}» está repetida en el diccionario; se toma la primera.')
            continue
        vistos.add(clave)
        salida.append(CompetenciaLeida(nombre, limpiar(_v(ws, fila, 3)), grupo, len(salida) + 1))
    if not salida:
        adv.append('El diccionario de competencias está vacío.')
    return salida, adv


# ---------------------------------------------------------------------------------------------------------------------------
# Grados salariales
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class GradoLeido:
    numero: int
    puntos_min: Decimal
    puntos_max: Decimal
    categorias: str
    flujo_carrera: str
    minimo: Decimal
    p25: Decimal
    p50: Decimal
    p75: Decimal
    maximo: Decimal


@dataclass
class ParametrosLeidos:
    amplitud: Decimal
    progresion: Decimal
    vigencia: date


def leer_grados(ruta):
    """Parámetros y grados de la hoja «Grados Salariales» (matriz confidencial). Devuelve (ParametrosLeidos, [GradoLeido], advertencias).
    C3 amplitud, C4 progresión, M6 vigencia; los grados son las filas con número en la columna C. Las hojas ocultas (ensayos) no se leen.
    Si a un grado le falta algún valor calculado se completa con las fórmulas de la matriz."""
    from compensaciones.calculos import valores_de_grado
    libro = abrir(ruta)
    ws = hoja(libro, 'Grados Salariales')
    adv = []
    amplitud, progresion = _num(_v(ws, 3, 3)), _num(_v(ws, 4, 3))
    if amplitud is None or progresion is None:
        raise ImportacionError('En «Grados Salariales» faltan la amplitud (C3) o la progresión (C4).')
    parametros = ParametrosLeidos(amplitud, progresion, _fecha(_v(ws, 6, 13)))
    grados = []
    for fila in range(1, ws.max_row + 1):
        numero = _entero(_v(ws, fila, 3))
        if numero is None or _num(_v(ws, fila, 4)) is None:
            continue
        grados.append({'numero': numero, 'puntos_min': _num(_v(ws, fila, 4)), 'puntos_max': _num(_v(ws, fila, 6)),
                       'categorias': limpiar(_v(ws, fila, 8)), 'flujo_carrera': limpiar(_v(ws, fila, 9)),
                       'minimo': _num(_v(ws, fila, 11)), 'p25': _num(_v(ws, fila, 12)), 'p50': _num(_v(ws, fila, 13)),
                       'p75': _num(_v(ws, fila, 14)), 'maximo': _num(_v(ws, fila, 15))})
    if not grados:
        raise ImportacionError('En «Grados Salariales» no se encontraron grados.')
    grados.sort(key=lambda g: g['numero'])
    # Máximos faltantes: se derivan del grado siguiente con la progresión (de arriba hacia abajo).
    for g, siguiente in reversed(list(zip(grados, grados[1:]))):
        if g['maximo'] is None and siguiente['maximo'] is not None:
            g['maximo'] = siguiente['maximo'] / (1 + progresion)
            adv.append(f'Al grado {g["numero"]} le faltaba el máximo; se calculó con la progresión.')
    salida = []
    for g in grados:
        if g['maximo'] is None:
            adv.append(f'Al grado {g["numero"]} no se le pudo calcular el máximo; se omite.')
            continue
        calc = valores_de_grado(g['maximo'], amplitud)
        for campo in ('minimo', 'p25', 'p50', 'p75'):
            if g[campo] is None:
                g[campo] = calc[campo]
                adv.append(f'Al grado {g["numero"]} le faltaba el valor «{campo}»; se calculó con la amplitud.')
        if g['puntos_max'] is None:
            g['puntos_max'] = g['puntos_min']
        salida.append(GradoLeido(**g))
    return parametros, salida, adv


# ---------------------------------------------------------------------------------------------------------------------------
# Descripción de un puesto
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class PuestoLeido:
    nombre: str
    area: str = ''
    departamento: str = ''
    codigo: str = ''
    categoria_convenio: str = ''
    fecha_relevamiento: date = None
    realizada_por: str = ''
    resumen: str = ''
    objetivo: str = ''
    funciones: list = field(default_factory=list)
    supervisor_inmediato: str = ''
    asistente: str = ''
    subordinados: str = ''
    valuacion: ValuacionLeida = None
    archivo: str = ''


_RE_NUMERACION = re.compile(r'^\s*\d+\s*[\.\-\)]\s*')
_MAX_FILAS_DESCRIPCION = 150


def _textos(ws, desde, hasta):
    """Textos no vacíos entre dos filas (hasta excluida): el de la columna B y, si ahí no hay texto, el de la columna A
    (algunas planillas escriben las funciones, ya numeradas, en la A)."""
    salida = []
    for f in range(desde, hasta):
        for col in (2, 1):
            t = _v(ws, f, col)
            if isinstance(t, str) and t.strip():
                salida.append(t.strip())
                break
    return salida


def leer_descripcion(ruta, nombre_archivo=''):
    """Un Excel de descripción de puesto -> (PuestoLeido, advertencias). Lee la hoja «Descripción del Puesto» y la «Valuación».

    Datos generales: D7 nombre, D9 área, G9 departamento, F11 categoría de convenio, I11 fecha, D13 realizada por, y el código a la
    derecha de «Código de Puesto:». Resumen y objetivo: las filas (columna B) entre los títulos «1-», «2-» y «3-» (columna A);
    funciones: las filas siguientes hasta «Supervisor directo»."""
    libro = abrir(ruta)
    adv = []
    ws = hoja(libro, 'Descripción del Puesto')
    nombre = limpiar(_v(ws, 7, 4))
    if not nombre:
        raise ImportacionError('La hoja «Descripción del Puesto» no tiene el nombre de la posición (D7).')
    limite = min(ws.max_row, _MAX_FILAS_DESCRIPCION)
    titulos = {}
    for f in range(1, limite + 1):
        t = _v(ws, f, 1)
        if isinstance(t, str):
            m = re.match(r'^\s*([123])\s*-', t)
            if m and int(m.group(1)) not in titulos:
                titulos[int(m.group(1))] = f
    for k in (1, 2, 3):
        if k not in titulos:
            adv.append(f'No se encontró el título «{k}-» en la descripción.')
    fin = limite + 1
    if 3 in titulos:
        for f in range(titulos[3] + 1, limite + 1):
            if any(normalizar(_txt(ws, f, c)).startswith('supervisor directo') for c in (1, 2, 3)):
                fin = f
                break
    fecha = _fecha(_v(ws, 11, 9))
    if fecha is None:
        adv.append('La fecha de relevamiento no está cargada o no es una fecha.')
    puesto = PuestoLeido(
        nombre=titulo(nombre), area=titulo(_txt(ws, 9, 4)), departamento=titulo(_txt(ws, 9, 7)),
        codigo=next((_txt(ws, 11, c) for c in (2, 3, 4) if _txt(ws, 11, c)), ''),
        categoria_convenio=_txt(ws, 11, 6), fecha_relevamiento=fecha, realizada_por=_txt(ws, 13, 4),
        archivo=nombre_archivo or (os.path.basename(str(ruta)) if isinstance(ruta, (str, os.PathLike)) else ''))
    if 1 in titulos and 2 in titulos:
        puesto.resumen = '\n'.join(_textos(ws, titulos[1] + 1, titulos[2]))
    if 2 in titulos and 3 in titulos:
        puesto.objetivo = '\n'.join(_textos(ws, titulos[2] + 1, titulos[3]))
    if 3 in titulos:
        for t in _textos(ws, titulos[3] + 1, fin):
            t = _RE_NUMERACION.sub('', t).strip()       # «1. », «2- », «3) » del principio
            if t:
                puesto.funciones.append(t)
    if not puesto.resumen:
        adv.append('No tiene resumen general.')
    if not puesto.objetivo:
        adv.append('No tiene objetivo del puesto.')
    if not puesto.funciones:
        adv.append('No se encontraron funciones.')
    puesto.valuacion = _leer_valuacion(hoja(libro, 'Valuación'), adv)
    puesto.supervisor_inmediato = puesto.valuacion.supervisor_inmediato
    puesto.asistente = puesto.valuacion.asistente
    puesto.subordinados = puesto.valuacion.subordinados
    return puesto, adv


def listar_descripciones(rutas):
    """Expande carpetas y archivos sueltos en una lista de .xlsx de descripciones: ordenados, sin los temporales de Excel (~$)
    y sin la planilla «Modelo» (que no es un puesto)."""
    salida = []
    for r in rutas:
        r = str(r)
        candidatos = [os.path.join(r, n) for n in sorted(os.listdir(r))] if os.path.isdir(r) else [r]
        for c in candidatos:
            nombre = os.path.basename(c)
            if nombre.startswith('~$') or os.path.splitext(nombre)[1].lower() not in TIPOS_EXCEL:
                continue
            if 'modelo' in normalizar(nombre):
                continue
            salida.append(c)
    return salida


# ---------------------------------------------------------------------------------------------------------------------------
# Ranking de puestos
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class FilaRanking:
    fila: int
    area: str
    departamento: str
    puesto: str
    puntos: Decimal = None


def leer_ranking(ruta):
    """Hoja «Ranking de Puestos» de la matriz: A área, B departamento, C puesto, E puntos. Devuelve ([FilaRanking], advertencias).
    Los puestos sin puntos vienen con puntos=None."""
    libro = abrir(ruta)
    ws = hoja(libro, 'Ranking de Puestos')
    cabecera = next((f for f in range(1, 30) if normalizar(_v(ws, f, 1)) == 'area'), None)
    if cabecera is None:
        raise ImportacionError('En «Ranking de Puestos» no se encontró la fila de títulos (Área).')
    filas = []
    for f in range(cabecera + 1, ws.max_row + 1):
        puesto = limpiar(_v(ws, f, 3))
        if puesto:
            filas.append(FilaRanking(f, titulo(_txt(ws, f, 1)), titulo(_txt(ws, f, 2)), titulo(puesto), _num(_v(ws, f, 5))))
    return filas, []


# ---------------------------------------------------------------------------------------------------------------------------
# Ida y vuelta a JSON (para guardar la vista previa de la importación en la sesión, sin archivos temporales ni pickle)
# ---------------------------------------------------------------------------------------------------------------------------
def puesto_a_dict(p):
    """PuestoLeido -> dict con solo tipos de JSON (fechas en ISO, decimales como texto)."""
    v = p.valuacion
    return {
        'nombre': p.nombre, 'area': p.area, 'departamento': p.departamento, 'codigo': p.codigo,
        'categoria_convenio': p.categoria_convenio,
        'fecha_relevamiento': p.fecha_relevamiento.isoformat() if p.fecha_relevamiento else None,
        'realizada_por': p.realizada_por, 'resumen': p.resumen, 'objetivo': p.objetivo, 'funciones': list(p.funciones),
        'supervisor_inmediato': p.supervisor_inmediato, 'asistente': p.asistente, 'subordinados': p.subordinados,
        'archivo': p.archivo,
        'valuacion': None if v is None else {
            'diseno': v.diseno,
            'factores': [{'codigo': f.codigo, 'nombre': f.nombre, 'grupo': f.grupo, 'orden': f.orden,
                          'especificacion': f.especificacion,
                          'niveles': [{'numero': n.numero, 'descripcion': n.descripcion, 'ejemplo': n.ejemplo,
                                       'marcado': n.marcado} for n in f.niveles]} for f in v.factores],
            'blandas': [[nombre, nivel] for nombre, nivel in v.blandas],
            'calidad': [[nombre, nivel] for nombre, nivel in v.calidad],
            'supervisor_inmediato': v.supervisor_inmediato, 'asistente': v.asistente, 'subordinados': v.subordinados,
            'puntos_excel': None if v.puntos_excel is None else str(v.puntos_excel),
        },
    }


def puesto_desde_dict(d):
    """La vuelta de `puesto_a_dict`: rearma el PuestoLeido con sus dataclasses."""
    v = d.get('valuacion')
    valuacion = None if v is None else ValuacionLeida(
        diseno=v['diseno'],
        factores=[FactorLeido(codigo=f['codigo'], nombre=f['nombre'], grupo=f['grupo'], orden=f['orden'],
                              especificacion=f['especificacion'],
                              niveles=[NivelLeido(**n) for n in f['niveles']]) for f in v['factores']],
        blandas=[(nombre, nivel) for nombre, nivel in v['blandas']],
        calidad=[(nombre, nivel) for nombre, nivel in v['calidad']],
        supervisor_inmediato=v['supervisor_inmediato'], asistente=v['asistente'], subordinados=v['subordinados'],
        puntos_excel=None if v['puntos_excel'] is None else Decimal(v['puntos_excel']))
    campos = {k: d[k] for k in ('nombre', 'area', 'departamento', 'codigo', 'categoria_convenio', 'realizada_por', 'resumen',
                                'objetivo', 'supervisor_inmediato', 'asistente', 'subordinados', 'archivo')}
    return PuestoLeido(**campos, funciones=list(d['funciones']), valuacion=valuacion,
                       fecha_relevamiento=date.fromisoformat(d['fecha_relevamiento']) if d['fecha_relevamiento'] else None)
