"""Lectura de la exportación del sistema anterior (siempre en solo lectura: nunca se escribe en la carpeta legado/).

Es la única puerta de entrada a los datos viejos: el importador no abre la base ni los archivos por su cuenta.
"""
import json
import sqlite3
from pathlib import Path


class ErrorLegado(Exception):
    """Problema con la exportación (falta algo, ruta inválida...). El comando lo muestra como error de uso, no como falla."""
    pass


class Fuente:
    """legado.sqlite3: una tabla por tabla de origen, nombre <base>__<tabla>, todas las columnas como texto/número."""

    def __init__(self, carpeta):
        self.carpeta = Path(carpeta).resolve()
        self.ruta_base = self.carpeta / 'legado.sqlite3'
        if not self.ruta_base.is_file():
            raise ErrorLegado(f'No encuentro {self.ruta_base}: la carpeta tiene que ser la exportación del sistema anterior.')
        # mode=ro: solo lectura (la exportación no se toca).
        uri = self.ruta_base.as_uri() + '?mode=ro'
        self.cn = sqlite3.connect(uri, uri=True, timeout=60)
        self.cn.row_factory = sqlite3.Row
        self.tablas = {r[0] for r in self.cn.execute("select name from sqlite_master where type = 'table'")}
        self.manifiesto = self._leer_manifiesto()

    def _leer_manifiesto(self):
        ruta = self.carpeta / 'manifiesto.json'
        if not ruta.is_file():
            return None
        with open(ruta, encoding='utf-8') as f:
            return json.load(f)

    def filas_manifiesto(self, tabla):
        """Cantidad de filas que el exportador declaró para la tabla (None si no hay manifiesto o no la menciona)."""
        if not self.manifiesto:
            return None
        info = self.manifiesto.get('tablas', {}).get(tabla)
        return info.get('filas') if info else None

    def existe(self, tabla):
        """True si la tabla vino en la exportación (algunas bases viejas no tienen todas)."""
        return tabla in self.tablas

    def contar(self, tabla):
        """Cantidad de filas de la tabla (0 si no existe)."""
        if not self.existe(tabla):
            return 0
        return self.cn.execute(f'select count(*) from "{tabla}"').fetchone()[0]

    def columnas(self, tabla):
        """Nombres de las columnas de la tabla (lista vacía si no existe)."""
        if not self.existe(tabla):
            return []
        return [r[1] for r in self.cn.execute(f'pragma table_info("{tabla}")')]

    def filas(self, tabla, orden='rowid'):
        """Lista de dict (una por fila). Tabla ausente → lista vacía.

        Cada dict trae además `__fila`: el rowid, para poder citar la fila en los informes. `orden` es una expresión SQL (la pone el código, nunca el usuario).
        """
        if not self.existe(tabla):
            return []
        cur = self.cn.execute(f'select rowid as __fila, * from "{tabla}" order by {orden}')
        return [dict(r) for r in cur]

    def catalogo(self, tabla, clave, valor):
        """{clave: valor} de una tabla chica (TipoParentesco, Pais, ...)."""
        res = {}
        for f in self.filas(tabla):
            k = f.get(clave)
            if k is None:
                continue
            res[str(k).strip()] = (str(f.get(valor)).strip() if f.get(valor) is not None else '')
        return res

    def ruta_archivo(self, relativa):
        """Ruta absoluta de un archivo de la exportación (archivos/...), validando que no se salga de la carpeta.

        El path viene de una columna de la base: se resuelve y se verifica para que un valor tramposo (../..) no lea fuera.
        """
        if not relativa:
            return None
        ruta = (self.carpeta / relativa).resolve()
        if self.carpeta not in ruta.parents:
            raise ErrorLegado(f'Ruta de archivo fuera de la exportación: {relativa}')
        return ruta

    def cerrar(self):
        """Cierra la conexión a legado.sqlite3."""
        self.cn.close()
