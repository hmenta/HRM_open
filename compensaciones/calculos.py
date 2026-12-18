"""Cálculos de la matriz salarial (hoja «Grados Salariales» del Excel). Funciones puras con Decimal + dos que guardan.

Fórmulas (idénticas al Excel):
  mínimo = máximo / (1 + amplitud);   P50 = (máximo + mínimo) / 2;   P25 = (P50 + mínimo) / 2;   P75 = (máximo + P50) / 2
  entre grados:  máximo(g) = máximo(g+1) / (1 + progresión)
  solapamiento (solo informativo):  máximo(g) / mínimo(g+1) - 1

El flujo para el administrador es SIEMPRE «calcular los cambios (no guarda) -> mostrar la vista previa -> aplicar si confirma»:
  cambios = recalcular_matriz(...)  ->  la vista muestra viejo -> nuevo  ->  aplicar_cambios_matriz(cambios, usuario, ...)
Editar una celda a mano NO recalcula nada más (`guardar_grado`).

Todo esto es CONFIDENCIAL: las vistas que lo usan van con los decoradores de compensaciones/permisos.py.
"""
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction

from puestos.valuacion import a_decimal, puntos_por_nivel, redondear

DOS = '0.01'
# Campos de valor de un grado, en el orden en que se muestran.
CAMPOS_VALOR = ('minimo', 'p25', 'p50', 'p75', 'maximo')
ETIQUETAS_CAMPO = {'minimo': 'Mínimo', 'p25': 'Percentil 25', 'p50': 'Percentil 50', 'p75': 'Percentil 75', 'maximo': 'Máximo'}
# Topes (exclusivos) de lo que entra en las columnas de la base: GradoSalarial.minimo..maximo son Decimal(14, 2) y FactorNivel.puntos
# Decimal(8, 3). Un recálculo con una progresión o ponderación muy grande puede pasarse: se rechaza ANTES de guardar (si no, la base
# tira un error y la pantalla da 500).
TOPE_MONTO = Decimal('1E+12')
TOPE_PUNTOS_NIVEL = Decimal('1E+5')


class ValorFueraDeRango(ValueError):
    """El recálculo da algún valor que no entra en la base (demasiado grande)."""


@dataclass
class CambioCelda:
    """Un valor de la matriz salarial que cambia: grado, campo (minimo/p25/p50/p75/maximo), valor viejo y nuevo."""
    grado: int
    campo: str
    viejo: Decimal
    nuevo: Decimal


@dataclass
class CambioNivel:
    """Un puntaje de nivel de la matriz de factores que cambia: código del factor, nivel, puntos viejos y nuevos."""
    factor: str
    nivel: int
    viejo: Decimal
    nuevo: Decimal


def formato_pesos(valor):
    """«$ 1.234.567» (sin decimales, punto de miles). Vacío si no hay valor."""
    if valor is None:
        return ''
    entero = int(redondear(valor, '1'))
    return '$ ' + f'{entero:,}'.replace(',', '.')


# ---------------------------------------------------------------------------------------------------------------------------
# Valores de un grado
# ---------------------------------------------------------------------------------------------------------------------------
def valores_de_grado(maximo, amplitud):
    """Mínimo y percentiles de un grado a partir de su máximo y la amplitud. Devuelve {campo: Decimal} SIN redondear
    (se redondea recién al guardar, para que la cadena de grados no acumule error)."""
    maximo, amplitud = a_decimal(maximo), a_decimal(amplitud)
    minimo = maximo / (1 + amplitud)
    p50 = (maximo + minimo) / 2
    return {'minimo': minimo, 'p25': (p50 + minimo) / 2, 'p50': p50, 'p75': (maximo + p50) / 2, 'maximo': maximo}


def solapamientos(grados):
    """{número de grado: solapamiento con el grado siguiente}  =  máximo(g) / mínimo(g+1) - 1. El último grado no tiene (None).
    Solo informativo. `grados` son objetos con numero, minimo y maximo."""
    ordenados = sorted(grados, key=lambda g: g.numero)
    salida = {}
    for g, siguiente in zip(ordenados, ordenados[1:] + [None]):
        if siguiente is None or not a_decimal(siguiente.minimo):
            salida[g.numero] = None
        else:
            salida[g.numero] = a_decimal(g.maximo) / a_decimal(siguiente.minimo) - 1
    return salida


# ---------------------------------------------------------------------------------------------------------------------------
# Recalcular la matriz desde un máximo
# ---------------------------------------------------------------------------------------------------------------------------
def recalcular_matriz(grados, k, nuevo_maximo, amplitud, progresion):
    """Qué cambiaría en la matriz si el máximo del grado `k` pasa a ser `nuevo_maximo`. NO guarda nada: devuelve la lista de
    CambioCelda (solo las celdas que cambian de verdad, comparadas con 2 decimales) para mostrar la vista previa.

    El grado k recalcula su mínimo y percentiles con la amplitud. Los grados superiores toman  máximo(g) = máximo(g-1) * (1 + progresión);
    los inferiores,  máximo(g) = máximo(g+1) / (1 + progresión); todos recalculan sus percentiles. La cadena se calcula con
    precisión completa y se redondea a 2 decimales recién al comparar y guardar (como el Excel).

    grados: objetos con numero, minimo, p25, p50, p75, maximo (GradoSalarial o lo que se le parezca). Lanza ValueError si el grado
    k no existe o el máximo no es positivo."""
    por_numero = {g.numero: g for g in grados}
    if k not in por_numero:
        raise ValueError(f'No existe el grado {k}.')
    nuevo_maximo, progresion = a_decimal(nuevo_maximo), a_decimal(progresion)
    if nuevo_maximo <= 0:
        raise ValueError('El máximo tiene que ser mayor que cero.')
    numeros = sorted(por_numero)
    maximos = {k: nuevo_maximo}
    for n in (x for x in numeros if x > k):                       # hacia arriba, de a un grado
        anterior = max(m for m in maximos if m < n)
        maximos[n] = maximos[anterior] * (1 + progresion)
    for n in sorted((x for x in numeros if x < k), reverse=True):  # hacia abajo
        siguiente = min(m for m in maximos if m > n)
        maximos[n] = maximos[siguiente] / (1 + progresion)
    if any(redondear(m, DOS) >= TOPE_MONTO for m in maximos.values()):
        raise ValorFueraDeRango('Con esa progresión algún grado supera el máximo admitido (1 billón): revisá el máximo o la progresión.')
    cambios = []
    for n in numeros:
        nuevos = valores_de_grado(maximos[n], amplitud)
        for campo in CAMPOS_VALOR:
            nuevo = redondear(nuevos[campo], DOS)
            viejo = redondear(getattr(por_numero[n], campo), DOS)
            if nuevo != viejo:
                cambios.append(CambioCelda(n, campo, viejo, nuevo))
    return cambios


def recalcular_desde_el_mas_alto(grados, amplitud, progresion):
    """Lo mismo, anclando el grado MÁS ALTO con su máximo actual: es lo que se ofrece al cambiar la amplitud o la progresión."""
    grados = list(grados)
    if not grados:
        return []
    tope = max(grados, key=lambda g: g.numero)
    return recalcular_matriz(grados, tope.numero, tope.maximo, amplitud, progresion)


def descripcion_cambios(cambios):
    """Texto de la bitácora para una lista de CambioCelda, por ejemplo «Grado 3 Máximo: 100.00 -> 120.00; ...»."""
    return '; '.join(f'Grado {c.grado} {ETIQUETAS_CAMPO.get(c.campo, c.campo)}: {c.viejo} -> {c.nuevo}' for c in cambios)


# ---------------------------------------------------------------------------------------------------------------------------
# Guardar (con bitácora)
# ---------------------------------------------------------------------------------------------------------------------------
def registrar_cambio(usuario, descripcion):
    """Agrega una fila a la bitácora de compensaciones (a nombre de `usuario`, o sin usuario si es una carga por comando)."""
    from .models import CambioCompensacion
    usuario = usuario if getattr(usuario, 'pk', None) else None
    return CambioCompensacion.objects.create(usuario=usuario, descripcion=descripcion)


@transaction.atomic
def aplicar_cambios_matriz(cambios, usuario=None, motivo='Recalculo de la matriz salarial', parametros_nuevos=None):
    """Guarda una lista de CambioCelda y deja UNA fila en la bitácora con todo el viejo -> nuevo. Devuelve la cantidad de celdas.

    parametros_nuevos: {'amplitud': ..., 'progresion': ..., 'vigencia': ...} opcional, para guardar en el mismo paso los parámetros
    que originaron el recálculo (también queda en la bitácora)."""
    from .models import GradoSalarial, ParametrosCompensacion
    partes = []
    if parametros_nuevos:
        p = ParametrosCompensacion.actual()
        for campo, valor in parametros_nuevos.items():
            viejo = getattr(p, campo)
            if viejo != valor:
                partes.append(f'Parámetro {campo}: {viejo} -> {valor}')
                setattr(p, campo, valor)
        p.save()
    if cambios:
        grados = {g.numero: g for g in GradoSalarial.objects.select_for_update().filter(numero__in={c.grado for c in cambios})}
        for c in cambios:
            setattr(grados[c.grado], c.campo, c.nuevo)
        for g in grados.values():
            g.save()
        partes.append(descripcion_cambios(cambios))
    registrar_cambio(usuario, f'{motivo}. ' + '; '.join(partes) if partes else f'{motivo}.')
    return len(cambios)


@transaction.atomic
def guardar_grado(grado, valores, usuario=None):
    """EDICIÓN MANUAL: guarda los campos indicados del grado tal cual, SIN recalcular ningún otro valor. Deja la bitácora con lo que
    cambió. `valores` = {campo: valor} (cualquier campo del grado, incluidos los percentiles). Devuelve la lista de campos que cambiaron."""
    cambiados = []
    for campo, valor in valores.items():
        viejo = getattr(grado, campo)
        if campo in CAMPOS_VALOR:
            valor = redondear(valor, DOS)
        if viejo != valor:
            cambiados.append(f'{ETIQUETAS_CAMPO.get(campo, campo)}: {viejo} -> {valor}')
            setattr(grado, campo, valor)
    if cambiados:
        grado.save()
        registrar_cambio(usuario, f'Edición manual del grado {grado.numero} (sin recalcular el resto). ' + '; '.join(cambiados))
    return cambiados


# ---------------------------------------------------------------------------------------------------------------------------
# Matriz de factores: recalcular los puntos de los niveles desde las ponderaciones
# ---------------------------------------------------------------------------------------------------------------------------
def recalcular_puntos_niveles(factores, puntos_totales):
    """Vista previa (NO guarda) de los puntos de cada nivel si se recalculan desde las ponderaciones y los puntos totales:
    lista de CambioNivel con los niveles cuyo valor cambia. `factores`: Factor con sus niveles (`.niveles`).
    Lanza ValorFueraDeRango si algún nivel da más puntos de los que entran en la base."""
    cambios = []
    for f in factores:
        nuevos = puntos_por_nivel(puntos_totales, f.ponderacion, f.cantidad_niveles, f.nivel_1_puntua)
        if any(v >= TOPE_PUNTOS_NIVEL for v in nuevos.values()):
            raise ValorFueraDeRango(f'Con esa ponderación y esos puntos totales, «{f.nombre}» supera los puntos admitidos por nivel '
                                    f'(hasta 99.999,999): revisá los números.')
        for nivel in f.niveles.all():
            if nivel.numero in nuevos and nivel.puntos != nuevos[nivel.numero]:
                cambios.append(CambioNivel(f.codigo, nivel.numero, nivel.puntos, nuevos[nivel.numero]))
    return cambios


@transaction.atomic
def aplicar_cambios_niveles(cambios, usuario=None, motivo='Recalculo de los puntos de los niveles desde las ponderaciones'):
    """Guarda una lista de CambioNivel y deja una fila en la bitácora. Devuelve la cantidad de niveles cambiados."""
    from puestos.models import FactorNivel
    for c in cambios:
        FactorNivel.objects.filter(factor__codigo=c.factor, numero=c.nivel).update(puntos=c.nuevo)
    detalle = '; '.join(f'{c.factor} nivel {c.nivel}: {c.viejo} -> {c.nuevo}' for c in cambios)
    registrar_cambio(usuario, f'{motivo}. {detalle}' if detalle else f'{motivo}.')
    return len(cambios)
