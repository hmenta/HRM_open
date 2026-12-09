"""Lectura de la exportación del sistema anterior (siempre en solo lectura: nunca se escribe en la carpeta legado/)."""
import json
import sqlite3
from pathlib import Path


class ErrorLegado(Exception):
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
        if not self.manifiesto:
            return None
        info = self.manifiesto.get('tablas', {}).get(tabla)
        return info.get('filas') if info else None

    def existe(self, tabla):
        return tabla in self.tablas

    def contar(self, tabla):
        if not self.existe(tabla):
            return 0
        return self.cn.execute(f'select count(*) from "{tabla}"').fetchone()[0]

    def columnas(self, tabla):
        if not self.existe(tabla):
            return []
        return [r[1] for r in self.cn.execute(f'pragma table_info("{tabla}")')]

    def filas(self, tabla, orden='rowid'):
        """Lista de dict (una por fila). Tabla ausente → lista vacía."""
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
        """Ruta absoluta de un archivo de la exportación (archivos/...), validando que no se salga de la carpeta."""
        if not relativa:
            return None
        ruta = (self.carpeta / relativa).resolve()
        if self.carpeta not in ruta.parents:
            raise ErrorLegado(f'Ruta de archivo fuera de la exportación: {relativa}')
        return ruta

    def cerrar(self):
        self.cn.close()
