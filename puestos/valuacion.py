"""Valuación de puestos: puntos de cada nivel, puntos del puesto y grado que le corresponde. Replica el Excel del modelo.

Casi todo son funciones PURAS (reciben números o diccionarios y devuelven Decimal), así se prueban sin base de datos. Al final hay
unos pocos envoltorios que leen del ORM (`valuar_puesto`, `puntos_y_grado`).

Todo lo que sale de acá es CONFIDENCIAL (puntos, grados): las pantallas solo lo muestran con `puede_ver_compensaciones`
(ver compensaciones/permisos.py).
"""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

CODIGO_BLANDAS = 'blandas'      # código del factor «Habilidades y competencias blandas» (se valúa por competencias, sin nivel marcado)
CERO = Decimal('0')
TRES = Decimal('0.001')


def a_decimal(valor):
    """Convierte a Decimal sin arrastrar el error binario de los float (3.3 -> Decimal('3.3'))."""
    if isinstance(valor, Decimal):
        return valor
    return Decimal(str(valor))


def redondear(valor, decimales='0.001'):
    """Redondea a la cantidad de decimales pedida, mitades hacia arriba (como el Excel)."""
    return a_decimal(valor).quantize(Decimal(decimales), rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------------------------------------------------------------------
# Puntos de cada nivel (así se arma la matriz de factores)
# ---------------------------------------------------------------------------------------------------------------------------
def puntos_de_nivel(puntos_totales, ponderacion, cantidad_niveles, numero, nivel_1_puntua):
    """Puntos de un nivel, igual que la hoja «Factores y Puntos»:  J = puntos_totales * ponderación;
    puntos(L) = J / cantidad_niveles * L para L >= 2; el nivel 1 vale J / cantidad_niveles solo si `nivel_1_puntua`, si no 0.
    (Niveles a cargo tiene 6 niveles, así que divide por 6.)"""
    if not cantidad_niveles:
        return CERO
    j = a_decimal(puntos_totales) * a_decimal(ponderacion)
    if numero == 1 and not nivel_1_puntua:
        return CERO
    return redondear(j / cantidad_niveles * numero)


def puntos_por_nivel(puntos_totales, ponderacion, cantidad_niveles, nivel_1_puntua):
    """{número de nivel: puntos} para los niveles 1..cantidad_niveles de un factor."""
    return {n: puntos_de_nivel(puntos_totales, ponderacion, cantidad_niveles, n, nivel_1_puntua)
            for n in range(1, cantidad_niveles + 1)}


BLANDAS_LUGARES = 5     # la planilla tiene 5 lugares para competencias blandas (a-e)


def puntos_blandas(puntos_de_niveles, niveles_competencias):
    """Puntos del factor de habilidades y competencias blandas: el PROMEDIO de los puntos de nivel de sus competencias.

    Criterio de RRHH (18/12/2026): el factor tiene que pesar su ponderación (8 %) igual que el resto. Cada competencia tiene un nivel
    requerido de 1 a 5 y vale los puntos de ese nivel en la matriz de factores (la misma tabla que los demás factores, editable en
    Compensaciones); el factor suma el promedio de las competencias. Con todas en el nivel 5 suma el máximo del factor (80 de 1000
    con la matriz actual). La planilla original sumaba siempre J/5 sin importar los niveles: era un error y ya no se replica.

    puntos_de_niveles: {número de nivel: puntos} del factor blandas. niveles_competencias: los niveles (1..5) de las competencias
    blandas del puesto (sin las de Calidad / Medio ambiente); se toman hasta 5. Sin competencias con nivel, 0."""
    niveles = [int(n) for n in niveles_competencias if n][:BLANDAS_LUGARES]
    if not niveles:
        return CERO
    total = sum((a_decimal(puntos_de_niveles.get(n, 0)) for n in niveles), CERO)
    return redondear(total / len(niveles))


# ---------------------------------------------------------------------------------------------------------------------------
# Puntos del puesto
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class Valuacion:
    """Resultado de valuar un puesto.

    puntos: suma de los niveles marcados + blandas (si falta algún factor es una suma PARCIAL: no usarla para el grado).
    por_factor: {código de factor: puntos aportados} (incluye 'blandas').
    faltantes: códigos de los factores (sin blandas) que no tienen nivel marcado.
    """
    puntos: Decimal = CERO
    por_factor: dict = field(default_factory=dict)
    faltantes: list = field(default_factory=list)

    @property
    def incompleta(self):
        """True si algún factor (sin blandas) no tiene nivel: el puesto muestra «valuación incompleta» y no recibe grado."""
        return bool(self.faltantes)

    @property
    def puntos_validos(self):
        """Los puntos solo si la valuación está completa; si no, None."""
        return None if self.incompleta else self.puntos


def valuar(puntos_marcados, codigos_requeridos, puntos_de_blandas=CERO):
    """Arma la Valuacion a partir de los puntos de cada factor marcado.

    puntos_marcados: {código: puntos del nivel marcado, o None si no hay nivel marcado}.
    codigos_requeridos: todos los códigos que tienen que estar marcados (los factores salvo blandas).
    puntos_de_blandas: lo que devuelve `puntos_blandas`."""
    por_factor, faltantes = {}, []
    total = CERO
    for codigo in codigos_requeridos:
        pts = puntos_marcados.get(codigo)
        if pts is None:
            faltantes.append(codigo)
            continue
        por_factor[codigo] = a_decimal(pts)
        total += a_decimal(pts)
    por_factor[CODIGO_BLANDAS] = a_decimal(puntos_de_blandas)
    total += a_decimal(puntos_de_blandas)
    return Valuacion(puntos=redondear(total), por_factor=por_factor, faltantes=faltantes)


# ---------------------------------------------------------------------------------------------------------------------------
# Grado según los puntos
# ---------------------------------------------------------------------------------------------------------------------------
def grado_para_puntos(puntos, grados):
    """El grado con mayor `puntos_min` que sea <= puntos (como el XLOOKUP con -1 del Excel). Sin grados, sin puntos o con puntos por
    debajo del primer grado devuelve None. `grados` son objetos con `.puntos_min` (GradoSalarial o lo que se parezca)."""
    if puntos is None:
        return None
    puntos = a_decimal(puntos)
    elegido = None
    for g in grados:
        if a_decimal(g.puntos_min) <= puntos and (elegido is None or a_decimal(g.puntos_min) > a_decimal(elegido.puntos_min)):
            elegido = g
    return elegido


# ---------------------------------------------------------------------------------------------------------------------------
# Envoltorios con base de datos
# ---------------------------------------------------------------------------------------------------------------------------
def _puntos_de_niveles(factor):
    """{número: puntos} de los niveles de un factor. Se guarda en el objeto para no consultar de nuevo al valuar muchos puestos
    con la misma lista de factores."""
    if not hasattr(factor, '_puntos_de_niveles'):
        factor._puntos_de_niveles = {n.numero: n.puntos for n in factor.niveles.all()}
    return factor._puntos_de_niveles


def valuar_puesto(puesto, parametros=None, factores=None):
    """Valúa un Puesto leyendo sus niveles marcados y sus competencias. Devuelve una Valuacion.

    parametros: ParametrosCompensacion (si no se pasa, se lee). factores: lista de Factor con ponderación (opcional, para no
    consultar en cada puesto cuando se valúan muchos)."""
    from compensaciones.models import ParametrosCompensacion
    from .models import Factor
    parametros = parametros or ParametrosCompensacion.actual()
    factores = list(factores) if factores is not None else list(Factor.objects.all())
    precargado = getattr(puesto, '_prefetched_objects_cache', {})     # ver `prefetch_valuacion`: listas sin N+1
    pfs = puesto.factores.all() if 'factores' in precargado else puesto.factores.select_related('nivel')
    marcados = {pf.factor_id: (pf.nivel.puntos if pf.nivel_id else None) for pf in pfs}
    requeridos = [f for f in factores if not f.es_competencias]
    puntos_marcados = {f.codigo: marcados.get(f.id) for f in requeridos}
    blandas = next((f for f in factores if f.es_competencias), None)
    pts_blandas = CERO
    if blandas is not None:
        pcs = puesto.competencias.all() if 'competencias' in precargado else puesto.competencias.select_related('competencia')
        niveles = [pc.nivel_requerido for pc in pcs if pc.competencia.grupo != 'calidad']
        pts_blandas = puntos_blandas(_puntos_de_niveles(blandas), niveles)
    return valuar(puntos_marcados, [f.codigo for f in requeridos], pts_blandas)


def prefetch_valuacion(queryset):
    """Precarga lo que necesita `valuar_puesto` (niveles marcados y competencias) para valuar muchos puestos con 2 consultas."""
    from django.db.models import Prefetch
    from .models import PuestoCompetencia, PuestoFactor
    return queryset.prefetch_related(
        Prefetch('factores', queryset=PuestoFactor.objects.select_related('nivel')),
        Prefetch('competencias', queryset=PuestoCompetencia.objects.select_related('competencia')))


def puntos_y_grado(puesto, grados=None, parametros=None, factores=None):
    """Puntos, grado y condición de un puesto, listo para mostrar (SOLO con ver_compensaciones).

    Devuelve un diccionario: puntos (Decimal o None), es_referencia (True si son los puntos del ranking de un puesto pendiente),
    incompleta (valuación incompleta), grado (GradoSalarial o None), valuacion (la Valuacion, para el detalle por factor).
    Un puesto con valuación incompleta no recibe grado propio; si tiene puntos de referencia usa esos."""
    from compensaciones.models import GradoSalarial
    grados = list(grados) if grados is not None else list(GradoSalarial.objects.all())
    val = valuar_puesto(puesto, parametros, factores)
    es_referencia = False
    puntos = val.puntos_validos
    if val.incompleta and puesto.puntos_referencia is not None:
        puntos, es_referencia = puesto.puntos_referencia, True
    return {'puntos': puntos, 'es_referencia': es_referencia, 'incompleta': val.incompleta,
            'grado': grado_para_puntos(puntos, grados), 'valuacion': val}
