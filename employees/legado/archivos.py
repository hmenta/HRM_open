"""Ubicación de los archivos del sistema anterior dentro de MEDIA_ROOT.

Reglas (contrato de la migración):
  legajos/<nro>/foto.<ext>
  legajos/<nro>/documentos/<orden>-<tipo-slug>.<ext>
  legajos/<nro>/recibos/<aaaa>/<liquidacion-slug>.<ext>      ("sin-fecha" si no se deduce el año)
  legajos/<nro>/novedades/<aaaa>/<aaaa-mm-dd>-<orden>.<ext>
  legajos/<nro>/licencias/<nrosec>.<ext>
Si dos archivos chocan de nombre se agrega -2, -3...

- Se hace hard-link si se puede (mismo disco y permisos); si no, se copia (por un archivo temporal, para no dejar copias a medias).
- Los TIFF se reemplazan por el PDF de la carpeta de convertidos (conversiones.json); si no hay PDF se usa el TIFF.
- Idempotente: si el registro ya apunta a un archivo en el lugar correcto con el mismo tamaño, no se toca. Si un archivo
  quedó en disco de una corrida interrumpida (sin registro que lo use) y es igual, se reutiliza en vez de crear «-2».
- En simulación no se escribe nada en disco: solo se reservan los nombres en memoria.

Lo usa el Importador para cada archivo (foto, documento, recibo, comprobante): le pasa el nombre que ya tiene el registro (si
lo tiene) y la ruta dentro de la exportación, y recibe el nombre final dentro de MEDIA_ROOT para guardar en el registro.
"""
import filecmp
import json
import os
import posixpath
import shutil
import uuid
from collections import Counter
from pathlib import Path

from .normalizar import extension


class Archivos:
    """Coloca los archivos de la exportación en MEDIA_ROOT con nombres ordenados, sin duplicar entre corridas.

    Lleva la cuenta (stats, bytes_nuevos, por_tipo) para el informe final y recuerda los archivos que quedaron reemplazados
    para borrarlos recién al confirmar (borrar_reemplazados), así una simulación o un error no destruyen nada.
    """
    def __init__(self, fuente, media_root, convertidos=None, simular=False):
        self.fuente = fuente
        self.media_root = Path(media_root)
        self.simular = simular
        self.reservadas = set()          # nombres (relativos a MEDIA_ROOT) en uso por registros o asignados en esta corrida
        self.conversiones = {}           # 'archivos/.../x.tif' -> Path absoluta del PDF
        self.carpeta_convertidos = None
        self.stats = Counter()
        self.bytes_nuevos = 0
        self.por_tipo = Counter()
        self.a_borrar = []               # archivos propios que quedaron reemplazados (se borran al confirmar)
        if convertidos:
            self._cargar_conversiones(convertidos)

    # ------------------------------------------------------------ conversiones TIFF → PDF
    def _cargar_conversiones(self, carpeta):
        """Lee conversiones.json ({tif: pdf}, rutas relativas) y guarda el mapa tif → ruta absoluta del PDF.

        Se ignoran los PDF que, resueltos, quedarían fuera de la carpeta de convertidos (el JSON no es de fiar a ciegas).
        """
        carpeta = Path(carpeta).resolve()
        ruta = carpeta / 'conversiones.json'
        if not ruta.is_file():
            raise FileNotFoundError(f'No encuentro {ruta} (lo genera deploy/preparar_legado.py).')
        with open(ruta, encoding='utf-8') as f:
            datos = json.load(f)
        self.carpeta_convertidos = carpeta
        for tif, pdf in datos.items():
            destino = (carpeta / pdf).resolve()
            if carpeta in destino.parents:
                self.conversiones[tif.replace('\\', '/')] = destino

    # ------------------------------------------------------------ nombres ya usados
    def reservar(self, nombres):
        """Marca nombres (relativos a MEDIA_ROOT) como ocupados: los que ya usan registros de la base, para no pisarlos ni repetirlos."""
        self.reservadas.update(n for n in nombres if n)

    # ------------------------------------------------------------ origen
    def origen(self, relativa, tipo):
        """(ruta absoluta, extensión con punto, se_uso_conversion) o (None, None, False) si el archivo no está."""
        if not relativa:
            return None, None, False
        relativa = relativa.replace('\\', '/')
        if (tipo or '').lower() in ('tif', 'tiff'):
            pdf = self.conversiones.get(relativa)
            if pdf is not None and pdf.is_file():
                return pdf, '.pdf', True
        ruta = self.fuente.ruta_archivo(relativa)
        if ruta is None or not ruta.is_file():
            return None, None, False
        if (tipo or '').lower() == 'ole':
            return ruta, self._extension_ole(ruta), False
        return ruta, extension(tipo), False

    @staticmethod
    def _extension_ole(ruta):
        """Archivos de Office viejos (contenedor OLE): la exportación no siempre los reconoce; se mira qué streams tienen."""
        datos = ruta.read_bytes()
        if 'WordDocument'.encode('utf-16-le') in datos:
            return '.doc'
        if 'Workbook'.encode('utf-16-le') in datos or 'Book'.encode('utf-16-le') in datos:
            return '.xls'
        if 'PowerPoint Document'.encode('utf-16-le') in datos:
            return '.ppt'
        if '__substg1.0_'.encode('utf-16-le') in datos:
            return '.msg'
        return '.ole'

    # ------------------------------------------------------------ ubicar
    def ubicar(self, actual, carpeta, base, relativa, tipo):
        """Deja el archivo de la exportación en MEDIA_ROOT/<carpeta>/<base><ext> y devuelve el nombre relativo.

        actual: nombre que ya tiene el registro (o '' si es nuevo). Devuelve None si el archivo de origen no existe.
        """
        src, ext, convertido = self.origen(relativa, tipo)
        if src is None:
            return None
        tamano = src.stat().st_size
        self.por_tipo['pdf (TIFF convertido)' if convertido else ext.lstrip('.')] += 1
        if (tipo or '').lower() in ('tif', 'tiff') and not convertido:
            self.stats['tif_sin_convertir'] += 1
        if convertido:
            self.stats['tif_convertidos'] += 1

        # 1) El registro ya apunta a un archivo en la carpeta correcta, con la misma extensión y tamaño: no se toca.
        if actual and posixpath.dirname(actual) == carpeta and posixpath.splitext(actual)[1].lower() == ext:
            ruta_actual = self.media_root / actual
            if ruta_actual.is_file() and ruta_actual.stat().st_size == tamano:
                self.reservadas.add(actual)
                self.stats['ya_estaban'] += 1
                return actual

        # 2) Buscar un nombre libre: base, base-2, base-3...
        n = 1
        while True:
            nombre = f'{carpeta}/{base}{ext}' if n == 1 else f'{carpeta}/{base}-{n}{ext}'
            n += 1
            if nombre in self.reservadas:
                continue
            destino = self.media_root / nombre
            if destino.exists():
                if self._mismo_contenido(src, destino, tamano):
                    self.stats['ya_estaban'] += 1     # quedó de una corrida anterior interrumpida
                    break
                continue
            self._poner(src, destino, tamano)
            break
        self.reservadas.add(nombre)
        if actual and actual != nombre and actual.startswith('legajos/'):
            self.a_borrar.append(actual)
        return nombre

    @staticmethod
    def _mismo_contenido(a, b, tamano):
        """True si `b` ya es el mismo archivo que `a` (mismo inode o contenido idéntico). Primero se compara el tamaño, que es barato."""
        try:
            if b.stat().st_size != tamano:
                return False
            if os.path.samefile(a, b):
                return True
            return filecmp.cmp(a, b, shallow=False)
        except OSError:
            return False

    def _poner(self, src, destino, tamano):
        """Deja `src` en `destino`: hard-link si se puede (no gasta disco), si no copia por un temporal y renombra.

        En simulación solo cuenta; no escribe nada.
        """
        self.bytes_nuevos += tamano
        if self.simular:
            self.stats['a_poner'] += 1
            return
        destino.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, destino)
            self.stats['enlazados'] += 1
            return
        except OSError:
            pass
        # Copia atómica: se copia a un .tmp oculto y se renombra, así un corte no deja un archivo a medias con el nombre final.
        temporal = destino.with_name(f'.{destino.name}.{uuid.uuid4().hex[:8]}.tmp')
        try:
            shutil.copyfile(src, temporal)
            os.replace(temporal, destino)
        finally:
            if temporal.exists():
                temporal.unlink()
        self.stats['copiados'] += 1

    # ------------------------------------------------------------ limpieza al confirmar
    def borrar_reemplazados(self, en_uso):
        """Borra los archivos propios (legajos/...) que quedaron reemplazados y ya no usa ningún registro."""
        borrados = 0
        for nombre in self.a_borrar:
            if nombre in en_uso:
                continue
            ruta = self.media_root / nombre
            try:
                if ruta.is_file():
                    ruta.unlink()
                    borrados += 1
            except OSError:
                pass
        self.stats['reemplazados_borrados'] += borrados
        return borrados

    def resumen(self):
        """Contadores para el informe de la importación (se muestran en consola y van al JSON)."""
        return {
            'enlazados (hard-link)': self.stats['enlazados'],
            'copiados': self.stats['copiados'],
            'a enlazar o copiar (simulación)': self.stats['a_poner'],
            'ya estaban': self.stats['ya_estaban'],
            'reemplazados y borrados': self.stats['reemplazados_borrados'],
            'bytes nuevos': self.bytes_nuevos,
            'TIFF convertidos a PDF': self.stats['tif_convertidos'],
            'TIFF sin convertir (quedan como TIFF)': self.stats['tif_sin_convertir'],
            'por tipo': dict(sorted(self.por_tipo.items(), key=lambda x: -x[1])),
        }
