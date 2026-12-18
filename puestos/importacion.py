"""Guardado en la base de lo que lee puestos/importar_excel.py. Todas las funciones son IDEMPOTENTES (update_or_create por clave
natural): volver a correr la importación no duplica nada, solo actualiza.

El orden lógico, que respeta `manage.py importar_puestos`, es: factores y niveles -> ponderaciones y puntos -> diccionario ->
grados -> descripciones -> ranking (los puestos del ranking que no se describieron quedan «pendientes»).

No hace `transaction.atomic` por su cuenta: lo hace quien llama (el comando, o la pantalla de importación), así el `--dry-run`
puede revertir todo.
"""
from decimal import Decimal

from .importar_excel import CODIGO_BLANDAS, NIVEL_1_PUNTUA, normalizar
from .models import Competencia, Factor, FactorNivel, Puesto, PuestoCompetencia, PuestoFactor, PuestoFuncion


class Informe:
    """Cuenta lo que pasó (creados, actualizados, sin cambios...) y junta las advertencias para mostrarlas al final."""

    def __init__(self):
        self.cuentas = {}
        self.advertencias = []
        self.asociaciones = []      # (nombre en el ranking, nombre del puesto, por alias?) de cada fila del ranking que ya estaba descripta

    def sumar(self, clave, n=1):
        self.cuentas[clave] = self.cuentas.get(clave, 0) + n

    def advertir(self, texto, origen=''):
        self.advertencias.append(f'{origen}: {texto}' if origen else texto)


def _actualizar(obj, **valores):
    """Asigna los valores que cambian y guarda solo si hubo algún cambio. Devuelve True si cambió algo."""
    cambio = False
    for campo, valor in valores.items():
        if getattr(obj, campo) != valor:
            setattr(obj, campo, valor)
            cambio = True
    if cambio:
        obj.save()
    return cambio


def _recortar(modelo, valores, informe, origen=''):
    """Recorta (con aviso) los textos que no entran en su columna. SQLite los guardaría enteros, pero PostgreSQL rechaza el INSERT
    («value too long for type character varying») y la importación terminaría en un error 500. Devuelve el mismo diccionario."""
    for campo, valor in valores.items():
        largo = getattr(modelo._meta.get_field(campo), 'max_length', None)
        if largo and isinstance(valor, str) and len(valor) > largo:
            valores[campo] = valor[:largo].rstrip()
            informe.advertir(f'el dato «{modelo._meta.get_field(campo).verbose_name}» tiene más de {largo} caracteres; se recortó.', origen)
    return valores


def _nombre(modelo, texto):
    """El nombre recortado al largo de la columna ANTES de buscarlo: así la clave con la que se busca es la del texto que queda
    guardado y volver a importar no lo duplica."""
    return (texto or '')[:modelo._meta.get_field('nombre').max_length].rstrip()


class Contexto:
    """Lo que ya hay en la base, indexado por nombre normalizado (para encontrar puestos y competencias sin duplicar)."""

    def __init__(self):
        self.puestos = {}
        for p in Puesto.objects.order_by('id'):
            self.puestos.setdefault(normalizar(p.nombre), p)
        self.competencias = {normalizar(c.nombre): c for c in Competencia.objects.order_by('id')}
        self.factores = {f.codigo: f for f in Factor.objects.all()}
        self.areas, self.deptos = {}, {}
        for p in self.puestos.values():
            self.registrar_area(p.area, p.departamento)

    @staticmethod
    def _recordar(tabla, texto):
        """Recuerda cómo se escribe un texto; si hay dos escrituras que solo difieren en tildes o mayúsculas, gana la que tiene tildes."""
        clave = normalizar(texto)
        if not clave:
            return
        actual = tabla.get(clave)
        if actual is None or (actual.isascii() and not texto.isascii()):
            tabla[clave] = texto

    def registrar_area(self, area, departamento=''):
        """Registra las escrituras de un área y su departamento (para unificar «Administracion» con «Administración»)."""
        self._recordar(self.areas, area)
        self._recordar(self.deptos, departamento)

    def area(self, texto):
        """El área con su escritura canónica."""
        return self.areas.get(normalizar(texto), texto)

    def depto(self, texto):
        """El departamento con su escritura canónica."""
        return self.deptos.get(normalizar(texto), texto)


# ---------------------------------------------------------------------------------------------------------------------------
# Factores, niveles y puntos
# ---------------------------------------------------------------------------------------------------------------------------
def guardar_factores(factores_leidos, ponderaciones, puntos_totales, informe, ctx):
    """Crea o actualiza los factores y sus niveles (texto y ejemplos del modelo; ponderación y puntos de la matriz).

    ponderaciones: [PonderacionLeida] (de leer_ponderaciones). puntos_totales: total de la matriz. Deja una fila en la bitácora de
    compensaciones solo si cambió algún número."""
    from compensaciones.calculos import registrar_cambio
    from compensaciones.models import ParametrosCompensacion
    pond = {p.codigo: p for p in ponderaciones}
    hubo_cambio_numerico = False
    por_codigo = {f.codigo: f for f in factores_leidos}
    for codigo in pond:
        if codigo not in por_codigo:
            informe.advertir(f'la matriz tiene el factor «{codigo}» pero el modelo no.', 'Factores')
    for fl in factores_leidos:
        p = pond.get(fl.codigo)
        cantidad = max(fl.cantidad_niveles, len(p.puntos) if p else 0) or 5
        valores = dict(nombre=(p.nombre if p and p.nombre else fl.nombre), grupo=fl.grupo, orden=fl.orden, cantidad_niveles=cantidad,
                       es_competencias=fl.codigo == CODIGO_BLANDAS)
        _recortar(Factor, valores, informe, 'Factores')
        if p:
            valores['ponderacion'] = p.ponderacion
            valores['nivel_1_puntua'] = bool(p.puntos.get(1)) if p.puntos.get(1) is not None else fl.codigo in NIVEL_1_PUNTUA
            if (valores['nivel_1_puntua']) != (fl.codigo in NIVEL_1_PUNTUA):
                informe.advertir(f'el nivel 1 de «{fl.codigo}» no coincide con lo esperado (¿cambió la matriz?).', 'Factores')
        f = ctx.factores.get(fl.codigo)
        if f is None:
            f = Factor.objects.create(codigo=fl.codigo, **valores)
            ctx.factores[fl.codigo] = f
            informe.sumar('factores creados')
            hubo_cambio_numerico = hubo_cambio_numerico or bool(p)
        else:
            if p and (f.ponderacion != p.ponderacion):
                hubo_cambio_numerico = True
            if _actualizar(f, **valores):
                informe.sumar('factores actualizados')
        textos = {n.numero: n for n in fl.niveles}
        numeros = sorted(set(textos) | (set(p.puntos) if p else set()))
        for numero in numeros:
            n = textos.get(numero)
            valores_n = {}
            if n:
                valores_n.update(descripcion=n.descripcion, ejemplo=n.ejemplo)
            if p and numero in p.puntos and p.puntos[numero] is not None:
                valores_n['puntos'] = Decimal(p.puntos[numero]).quantize(Decimal('0.001'))
            nivel, creado = FactorNivel.objects.get_or_create(factor=f, numero=numero, defaults=valores_n)
            if creado:
                informe.sumar('niveles creados')
                hubo_cambio_numerico = hubo_cambio_numerico or 'puntos' in valores_n
            else:
                if 'puntos' in valores_n and nivel.puntos != valores_n['puntos']:
                    hubo_cambio_numerico = True
                if _actualizar(nivel, **valores_n):
                    informe.sumar('niveles actualizados')
    parametros = ParametrosCompensacion.actual()
    if puntos_totales is not None and parametros.puntos_totales != puntos_totales:
        parametros.puntos_totales = puntos_totales
        parametros.save()
        hubo_cambio_numerico = True
    if hubo_cambio_numerico:
        registrar_cambio(None, 'Importación desde Excel: ponderaciones y puntos de la matriz de factores.')


# ---------------------------------------------------------------------------------------------------------------------------
# Diccionario de competencias
# ---------------------------------------------------------------------------------------------------------------------------
def guardar_diccionario(competencias, informe, ctx):
    """Crea o actualiza las competencias del diccionario (se comparan por nombre normalizado: sin tildes ni espacios de más)."""
    for cl in competencias:
        nombre = _nombre(Competencia, cl.nombre)
        c = ctx.competencias.get(normalizar(nombre))
        valores = dict(definicion=cl.definicion, grupo=cl.grupo, orden=cl.orden)
        if c is None:
            ctx.competencias[normalizar(nombre)] = Competencia.objects.create(nombre=nombre, **valores)
            informe.sumar('competencias creadas')
        elif _actualizar(c, nombre=nombre, **valores):
            informe.sumar('competencias actualizadas')


# ---------------------------------------------------------------------------------------------------------------------------
# Grados y parámetros de la matriz salarial
# ---------------------------------------------------------------------------------------------------------------------------
def guardar_grados(parametros, grados, informe):
    """Crea o actualiza los parámetros (amplitud, progresión, vigencia) y los grados salariales. Bitácora si cambió algún valor."""
    from compensaciones.calculos import registrar_cambio
    from compensaciones.models import GradoSalarial, ParametrosCompensacion
    dos = Decimal('0.01')
    cambio = False
    p = ParametrosCompensacion.actual()
    cambio |= _actualizar(p, amplitud=parametros.amplitud, progresion=parametros.progresion, vigencia=parametros.vigencia)
    for g in grados:
        valores = dict(puntos_min=g.puntos_min, puntos_max=g.puntos_max, categorias=g.categorias, flujo_carrera=g.flujo_carrera,
                       minimo=g.minimo.quantize(dos), p25=g.p25.quantize(dos), p50=g.p50.quantize(dos), p75=g.p75.quantize(dos),
                       maximo=g.maximo.quantize(dos))
        _recortar(GradoSalarial, valores, informe, f'Grado {g.numero}')
        obj, creado = GradoSalarial.objects.get_or_create(numero=g.numero, defaults=valores)
        if creado:
            informe.sumar('grados creados')
            cambio = True
        else:
            # Se compara con la misma precisión con la que se guarda (2 decimales en valores) para que repetir la carga no «cambie» nada.
            if _actualizar(obj, **valores):
                informe.sumar('grados actualizados')
                cambio = True
    if cambio:
        registrar_cambio(None, 'Importación desde Excel: parámetros y grados de la matriz salarial.')


# ---------------------------------------------------------------------------------------------------------------------------
# Puestos descriptos
# ---------------------------------------------------------------------------------------------------------------------------
def _competencia(nombre, grupo_si_falta, informe, ctx, origen):
    """La competencia del diccionario con ese nombre; si no existe la crea sin definición (con aviso)."""
    nombre = _nombre(Competencia, nombre.strip())
    clave = normalizar(nombre)
    c = ctx.competencias.get(clave)
    if c is None:
        c = Competencia.objects.create(nombre=nombre, grupo=grupo_si_falta, orden=100 + len(ctx.competencias))
        ctx.competencias[clave] = c
        informe.sumar('competencias creadas')
        if grupo_si_falta != Competencia.Grupo.CALIDAD:
            informe.advertir(f'la competencia «{nombre}» no está en el diccionario; se creó sin definición.', origen)
    return c


def guardar_puesto(leido, informe, ctx):
    """Crea o actualiza un puesto descripto (se lo busca por nombre normalizado). Reemplaza sus funciones, factores y competencias.
    Devuelve el Puesto."""
    origen = leido.archivo or leido.nombre
    ctx.registrar_area(leido.area, leido.departamento)
    nombre = _nombre(Puesto, leido.nombre)
    clave = normalizar(nombre)
    valores = dict(nombre=nombre, area=ctx.area(leido.area), departamento=ctx.depto(leido.departamento), codigo=leido.codigo,
                   categoria_convenio=leido.categoria_convenio, fecha_relevamiento=leido.fecha_relevamiento,
                   realizada_por=leido.realizada_por, resumen=leido.resumen, objetivo=leido.objetivo,
                   supervisor_inmediato=leido.supervisor_inmediato, asistente=leido.asistente, subordinados=leido.subordinados,
                   estado=Puesto.Estado.VIGENTE, archivo_origen=leido.archivo)
    _recortar(Puesto, valores, informe, origen)
    p = ctx.puestos.get(clave)
    if p is None:
        p = Puesto.objects.create(**valores)
        ctx.puestos[clave] = p
        informe.sumar('puestos creados')
    else:
        if _actualizar(p, **valores):
            informe.sumar('puestos actualizados')
        else:
            informe.sumar('puestos sin cambios')
    # Funciones: se reemplazan (el orden es el de la planilla).
    p.funciones.all().delete()
    PuestoFuncion.objects.bulk_create([PuestoFuncion(puesto=p, orden=i, texto=t) for i, t in enumerate(leido.funciones, 1)])
    # Factores: un nivel por factor; con 0 o más de 1 marca queda sin nivel (la valuación queda incompleta).
    completo = True
    vistos = set()
    for fl in leido.valuacion.factores:
        if fl.codigo == CODIGO_BLANDAS:
            continue
        factor = ctx.factores.get(fl.codigo)
        if factor is None:
            informe.advertir(f'el factor «{fl.codigo}» no existe en la base (¿se importó el modelo?); se ignora.', origen)
            completo = False
            continue
        marcas = fl.marcas
        nivel = FactorNivel.objects.filter(factor=factor, numero=marcas[0]).first() if len(marcas) == 1 else None
        if nivel is None:
            completo = False
        PuestoFactor.objects.update_or_create(puesto=p, factor=factor, defaults={'nivel': nivel, 'especificacion': fl.especificacion})
        vistos.add(factor.id)
    p.factores.exclude(factor_id__in=vistos).delete()
    if len(vistos) != len([f for f in ctx.factores.values() if not f.es_competencias]):
        completo = False
    # Competencias (blandas y de Calidad): se reemplazan.
    p.competencias.all().delete()
    usadas = set()
    orden = 0
    for lista, grupo in ((leido.valuacion.blandas, Competencia.Grupo.TODOS), (leido.valuacion.calidad, Competencia.Grupo.CALIDAD)):
        for nombre, nivel in lista:
            c = _competencia(nombre, grupo, informe, ctx, origen)
            if c.id in usadas:
                informe.advertir(f'la competencia «{nombre}» está repetida; se toma una sola vez.', origen)
                continue
            usadas.add(c.id)
            orden += 1
            PuestoCompetencia.objects.create(puesto=p, competencia=c, nivel_requerido=nivel, orden=orden)
    # Con valuación propia completa, el dato del ranking ya no hace falta.
    if completo and p.puntos_referencia is not None:
        p.puntos_referencia = None
        p.save(update_fields=['puntos_referencia', 'actualizado'])
    return p


# ---------------------------------------------------------------------------------------------------------------------------
# Ranking: puestos pendientes de descripción
# ---------------------------------------------------------------------------------------------------------------------------
def guardar_ranking(filas, alias, informe, ctx):
    """Por cada fila del ranking: si ya hay un puesto con ese nombre (o con el que indica el alias) no se hace nada más que
    registrar la asociación; si no, se crea un puesto «Pendiente de descripción» con sus puntos de referencia.

    alias: {nombre en el ranking: nombre del puesto descripto}. Las filas repetidas (mismo nombre) se toman una sola vez."""
    alias = {normalizar(k): normalizar(v) for k, v in (alias or {}).items()}
    for fila in filas:
        ctx.registrar_area(fila.area, fila.departamento)
        nombre = _nombre(Puesto, fila.puesto)
        clave = normalizar(nombre)
        destino = alias.get(clave, clave)
        p = ctx.puestos.get(destino)
        lugar = _recortar(Puesto, dict(area=ctx.area(fila.area), departamento=ctx.depto(fila.departamento)), informe,
                          f'Ranking, fila {fila.fila}')
        if p is None:
            p = Puesto.objects.create(nombre=nombre, estado=Puesto.Estado.PENDIENTE, puntos_referencia=fila.puntos, **lugar)
            ctx.puestos[clave] = p
            informe.sumar('puestos pendientes creados')
        elif p.estado == Puesto.Estado.PENDIENTE:
            if _actualizar(p, puntos_referencia=fila.puntos if fila.puntos is not None else p.puntos_referencia, **lugar):
                informe.sumar('puestos pendientes actualizados')
        else:
            informe.asociaciones.append((fila.puesto, p.nombre, destino != clave, fila.puntos, p.pk))
            if destino != clave:
                informe.sumar('filas del ranking asociadas por alias')
