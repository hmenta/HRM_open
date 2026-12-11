"""Informe de la importación: por cada tabla de origen, filas origen / creadas / actualizadas / sin cambios / usadas /
salteadas (con el motivo), más avisos. Se muestra en consola y se guarda como JSON.

Lo arma el Importador mientras trabaja: cada tabla de origen tiene una `Tabla` con sus contadores, y el `Informe` las junta.
La cuenta tiene que cuadrar: creadas + actualizadas + sin cambios + usadas + salteadas == filas de origen. Si no, algo se
perdió y se marca «¡NO CUADRA!». En los ejemplos van solo claves (nros de legajo), nunca datos personales.
"""
import datetime as dt
import json
from collections import Counter

MAX_EJEMPLOS = 40


class Tabla:
    """Contadores de una tabla de origen (qué pasó con cada una de sus filas)."""
    def __init__(self, nombre, destino, origen=0, manifiesto=None):
        self.nombre = nombre
        self.destino = destino
        self.origen = origen
        self.manifiesto = manifiesto
        self.creadas = 0
        self.actualizadas = 0
        self.sin_cambios = 0
        self.usadas = 0                  # volcadas en otro registro (p. ej. EntPersona → el legajo) o usadas como catálogo
        self.salteadas = Counter()
        self.ejemplos = {}               # motivo -> [claves de ejemplo] (nros de legajo, nunca datos personales)
        self.avisos = Counter()
        self.ejemplos_avisos = {}
        self.campos_actualizados = Counter()

    def saltear(self, motivo, ejemplo=None):
        """Cuenta una fila salteada por `motivo` y guarda hasta MAX_EJEMPLOS claves de ejemplo."""
        self.salteadas[motivo] += 1
        if ejemplo is not None:
            lista = self.ejemplos.setdefault(motivo, [])
            if len(lista) < MAX_EJEMPLOS:
                lista.append(str(ejemplo))

    def avisar(self, aviso, ejemplo=None):
        """Igual que saltear, pero para algo dudoso que igual se importó (no cuenta como salteada)."""
        self.avisos[aviso] += 1
        if ejemplo is not None:
            lista = self.ejemplos_avisos.setdefault(aviso, [])
            if len(lista) < MAX_EJEMPLOS:
                lista.append(str(ejemplo))

    def resultado(self, creado, cambios):
        """Anota el resultado de una fila importada: creada, actualizada (con los campos que cambiaron) o sin cambios."""
        if creado:
            self.creadas += 1
        elif cambios:
            self.actualizadas += 1
            self.campos_actualizados.update(cambios)
        else:
            self.sin_cambios += 1

    @property
    def total_salteadas(self):
        return sum(self.salteadas.values())

    @property
    def cuadra(self):
        """True si todas las filas de origen están contabilizadas."""
        return self.creadas + self.actualizadas + self.sin_cambios + self.usadas + self.total_salteadas == self.origen

    def como_dict(self):
        """Versión serializable a JSON; los ejemplos y avisos solo aparecen si hay."""
        d = {
            'destino': self.destino,
            'origen': self.origen,
            'manifiesto': self.manifiesto,
            'creadas': self.creadas,
            'actualizadas': self.actualizadas,
            'sin_cambios': self.sin_cambios,
            'usadas': self.usadas,
            'salteadas': dict(self.salteadas),
            'cuadra': self.cuadra,
        }
        if self.ejemplos:
            d['ejemplos_salteadas'] = self.ejemplos
        if self.avisos:
            d['avisos'] = dict(self.avisos)
        if self.ejemplos_avisos:
            d['ejemplos_avisos'] = self.ejemplos_avisos
        if self.campos_actualizados:
            d['campos_actualizados'] = dict(self.campos_actualizados)
        return d


class Informe:
    """Informe de toda la importación: las tablas, datos extra (archivos, recibos, reingresos...) y los tiempos."""
    def __init__(self):
        self.tablas = {}
        self.extra = {}
        self.inicio = dt.datetime.now()
        self.fin = None

    def tabla(self, nombre, destino=None, origen=None, manifiesto=None):
        """Devuelve la `Tabla` de ese nombre (la crea si falta) y actualiza los datos que lleguen."""
        if nombre not in self.tablas:
            self.tablas[nombre] = Tabla(nombre, destino or '', origen or 0, manifiesto)
        t = self.tablas[nombre]
        if destino:
            t.destino = destino
        if origen is not None:
            t.origen = origen
        if manifiesto is not None:
            t.manifiesto = manifiesto
        return t

    def terminar(self):
        self.fin = dt.datetime.now()

    @property
    def segundos(self):
        return round(((self.fin or dt.datetime.now()) - self.inicio).total_seconds(), 1)

    def como_dict(self):
        return {
            'inicio': self.inicio.isoformat(timespec='seconds'),
            'fin': self.fin.isoformat(timespec='seconds') if self.fin else None,
            'segundos': self.segundos,
            **self.extra,
            'tablas': {n: t.como_dict() for n, t in self.tablas.items()},
        }

    def guardar(self, ruta):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        with open(ruta, 'w', encoding='utf-8') as f:
            json.dump(self.como_dict(), f, ensure_ascii=False, indent=1, default=str)

    # ------------------------------------------------------------ consola
    def texto(self):
        """Tabla de texto para la consola, con el detalle de salteadas y avisos debajo."""
        lineas = []
        cab = f"{'Tabla de origen':38} {'destino':28} {'origen':>7} {'manif.':>7} {'creadas':>7} {'actual.':>7} " \
              f"{'iguales':>7} {'usadas':>7} {'saltead.':>8}"
        lineas.append(cab)
        lineas.append('-' * len(cab))
        for t in self.tablas.values():
            man = '' if t.manifiesto is None else str(t.manifiesto)
            marca = '' if t.cuadra else '  ¡NO CUADRA!'
            if t.manifiesto is not None and t.manifiesto != t.origen:
                marca += '  ¡distinto del manifiesto!'
            lineas.append(f'{t.nombre[:38]:38} {t.destino[:28]:28} {t.origen:7} {man:>7} {t.creadas:7} {t.actualizadas:7} '
                          f'{t.sin_cambios:7} {t.usadas:7} {t.total_salteadas:8}{marca}')
        detalles = []
        for t in self.tablas.values():
            if t.salteadas or t.avisos:
                detalles.append(f'{t.nombre}:')
                for motivo, n in t.salteadas.most_common():
                    detalles.append(f'   salteadas  {n:6}  {motivo}')
                for aviso, n in t.avisos.most_common():
                    detalles.append(f'   aviso      {n:6}  {aviso}')
        if detalles:
            lineas.append('')
            lineas.append('Salteadas y avisos:')
            lineas.extend(detalles)
        return '\n'.join(lineas)
