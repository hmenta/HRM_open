"""Miniatura cuadrada de la foto de legajo, centrada en la cara.

Las fotos llegan con cualquier proporción (de apaisadas a muy altas) y las pantallas las muestran en cuadrados chicos:
con un recorte fijo del CSS la cabeza quedaba cortada. Acá se calcula un «encuadre» (qué cuadrado de la foto se toma) y se
guarda una miniatura de 320 px ya recortada. El encuadre es automático (detector de caras de OpenCV) y RR.HH. lo puede
ajustar a mano desde «Editar legajo».

Formato del encuadre (JSON en Employee.photo_frame):
    {"x": 0-1, "y": 0-1, "lado": 0,25-2, "origen": "cara" | "sin_cara" | "manual"}
x e y son el centro del cuadrado como fracción del ancho y del alto de la foto YA rotada según EXIF; lado es la fracción
del lado MENOR de la foto (1 = el cuadrado más grande que entra, >1 = se sale y se rellena, <1 = acercado).

Nada de esto puede impedir guardar un legajo: los errores se registran (sin datos personales) y se sigue.
"""
import logging
import math
import os
import secrets
import threading
from contextlib import contextmanager
from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image, ImageEnhance, ImageFilter, ImageOps, UnidentifiedImageError

log = logging.getLogger(__name__)

MINIATURA_PX = 320
LADO_MIN = 0.25
LADO_MAX = 2.0
# Tope de píxeles para decodificar una foto que no sea JPEG (el JPEG se decodifica reducido): más que esto no se abre.
# 30 MP con alfa ya piden ~250 MB entre la imagen, el fondo y las copias; las fotos grandes reales son JPEG.
MAX_PIXELES = 30_000_000
# Cada miniatura se guarda con un nombre propio (foto_miniatura_<hex>.jpg): la carpeta depende del número de legajo, que se
# reutiliza o se sanea igual para dos legajos, así que un nombre fijo podía pisar (o borrar) la miniatura de otra persona. Este
# nombre tampoco cumple la regex del importador del sistema anterior (foto(-N).ext).
PREFIJO_MINIATURA = 'foto_miniatura_'

# Clasificadores Haar, en orden de preferencia: (archivo, minNeighbors). Se cargan una sola vez.
_DETECTORES = [
    ('haarcascade_frontalface_alt2.xml', 5),
    ('haarcascade_frontalface_default.xml', 6),
    ('haarcascade_profileface.xml', 5),
]
_cache_clasificadores = {}
# Los CascadeClassifier no son seguros entre hilos (gunicorn corre con varios): la carga y la detección van bajo este candado.
_candado_deteccion = threading.Lock()
_detector_activo = True


class FotoNoProcesable(Exception):
    """La foto no se puede convertir en miniatura (no es una imagen o es demasiado grande)."""


@contextmanager
def sin_detector():
    """Dentro del bloque no se buscan caras: todas las fotos salen «sin_cara» (centradas, o arriba si son altas)."""
    global _detector_activo
    anterior, _detector_activo = _detector_activo, False
    try:
        yield
    finally:
        _detector_activo = anterior


def detector_disponible():
    """(True, '') si OpenCV y los clasificadores de caras están; si no, (False, motivo en palabras)."""
    try:
        import cv2
        import numpy  # noqa: F401
    except ImportError:
        return False, 'OpenCV (opencv-python-headless) no está instalado.'
    faltan = [a for a, _ in _DETECTORES if not os.path.isfile(cv2.data.haarcascades + a)]
    if faltan:
        return False, 'Faltan los clasificadores de caras de OpenCV: ' + ', '.join(faltan) + '.'
    return True, ''


def abrir(employee):
    """Abre la foto del legajo desde el almacenamiento: RGB, rotada según EXIF y sin transparencia (fondo blanco).
    Lanza FotoNoProcesable si la foto no es una imagen o supera MAX_PIXELES (salvo JPEG, que se decodifica reducido)."""
    storage = employee.photo.storage
    with storage.open(employee.photo.name, 'rb') as f:
        try:
            img = Image.open(f)
        except UnidentifiedImageError as e:
            raise FotoNoProcesable('el archivo no es una imagen') from e
        if img.format in ('JPEG', 'MPO'):
            # Las fotos de cámara pesan hasta 8 MB: el JPEG se decodifica ya reducido (más rápido y con menos memoria).
            # MPO es el JPEG que guardan muchos celulares y cámaras.
            img.draft('RGB', (2000, 2000))
        elif img.width * img.height > MAX_PIXELES:
            raise FotoNoProcesable(f'la imagen es demasiado grande ({img.width}x{img.height})')
        img.load()
        img = ImageOps.exif_transpose(img)
    if img.mode in ('I;16', 'I;16L', 'I;16B', 'I;16N', 'I'):
        # Gris de 16 bits: convertido directo a 8 bits se satura y sale todo blanco; se escala (valor / 256) antes.
        img = img.convert('I').point(lambda v: v * (1 / 256)).convert('L')
    if img.mode in ('RGBA', 'LA', 'PA', 'La', 'RGBa') or (img.mode == 'P' and 'transparency' in img.info):
        rgba = img.convert('RGBA')
        fondo = Image.new('RGB', rgba.size, (255, 255, 255))
        fondo.paste(rgba, mask=rgba.getchannel('A'))
        return fondo
    return img.convert('RGB')


_avisado_sin_detector = False


def _avisar_sin_detector(motivo):
    """Una sola vez por proceso: sin detector las fotos nuevas salen «sin cara» y eso no tiene que pasar en silencio."""
    global _avisado_sin_detector
    if not _avisado_sin_detector:
        _avisado_sin_detector = True
        log.warning('Encuadre de fotos sin detector de caras (%s): las fotos se centran sin buscar la cara.', motivo)


def _clasificador(cv2, archivo):
    if archivo not in _cache_clasificadores:
        _cache_clasificadores[archivo] = cv2.CascadeClassifier(cv2.data.haarcascades + archivo)
    return _cache_clasificadores[archivo]


def detectar_cara(imagen):
    """Busca la cara más grande. Devuelve (x, y, w, h) normalizado 0-1 sobre la imagen, o None si no hay, falta OpenCV o
    el detector está apagado (sin_detector)."""
    if not _detector_activo:
        return None
    try:
        import cv2
        import numpy as np
    except ImportError:
        _avisar_sin_detector('OpenCV no está instalado')
        return None
    ancho, alto = imagen.size
    escala = min(1.0, 800 / max(ancho, alto))
    chica = imagen.resize((max(1, round(ancho * escala)), max(1, round(alto * escala)))) if escala < 1 else imagen
    gris = cv2.equalizeHist(cv2.cvtColor(np.array(chica), cv2.COLOR_RGB2GRAY))
    h_img, w_img = gris.shape
    minimo = max(20, int(0.08 * min(w_img, h_img)))
    with _candado_deteccion:
        vacios = 0
        for archivo, vecinos in _DETECTORES:
            clasificador = _clasificador(cv2, archivo)
            if clasificador.empty():
                vacios += 1
                continue
            caras = clasificador.detectMultiScale(gris, scaleFactor=1.1, minNeighbors=vecinos, minSize=(minimo, minimo))
            if len(caras):
                x, y, w, h = max(caras, key=lambda c: int(c[2]) * int(c[3]))
                return (x / w_img, y / h_img, w / w_img, h / h_img)
    if vacios == len(_DETECTORES):
        _avisar_sin_detector('no se pudieron cargar los clasificadores de caras')
    return None


def normalizar(d, origen=None):
    """Valida un encuadre: recorta x e y a [0, 1] y lado a [LADO_MIN, LADO_MAX], redondea a 4 decimales.
    Acepta números o textos («0.4», «0,4»). Devuelve None si no es un dict con números finitos (basura, nan, inf, faltantes).
    `origen` pisa el que traiga."""
    if not isinstance(d, dict):
        return None
    try:
        x, y, lado = (float(str(d[k]).replace(',', '.') if isinstance(d[k], str) else d[k]) for k in ('x', 'y', 'lado'))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (x, y, lado)):
        return None
    origen = origen or d.get('origen')
    if origen not in ('cara', 'sin_cara', 'manual'):
        origen = 'manual'
    return {'x': round(min(max(x, 0.0), 1.0), 4), 'y': round(min(max(y, 0.0), 1.0), 4),
            'lado': round(min(max(lado, LADO_MIN), LADO_MAX), 4), 'origen': origen}


def encuadre_automatico(imagen):
    """Encuadre para la foto: con cara, un cuadrado de ~2 veces la cara con el centro de la cara al 45 % desde arriba (sin
    cortar la cabeza si entra);
    sin cara, el cuadrado más grande (en fotos altas, arrancando cerca de arriba, donde suele estar la cabeza)."""
    ancho, alto = imagen.size
    menor = min(ancho, alto)
    cara = detectar_cara(imagen)
    if cara:
        fx, fy, fw, fh = cara[0] * ancho, cara[1] * alto, cara[2] * ancho, cara[3] * alto
        m = max(fw, fh)
        ideal, minimo = 2.0 * m, 1.6 * m
        lado_px = min(ideal, menor)
        if lado_px < minimo:
            lado_px = minimo  # no entra: se rellena con la foto difuminada
        # En fotos chicas no se acerca tanto: un cuadrado de menos de 160 px de la foto, agrandado a 320, se ve borroso.
        lado_px = max(lado_px, min(menor, MINIATURA_PX / 2))
        cx = fx + fw / 2
        cy = (fy + fh / 2) + 0.05 * lado_px
        # La caja del detector va de la frente al mentón: la cabeza (con el pelo) sube ~35 % más y baja ~15 %. Si la cabeza
        # entra en el cuadrado, el corrimiento hacia abajo nunca la corta; si no entra, el cuadrado se centra en ella.
        cabeza_arriba, cabeza_abajo = fy - 0.35 * fh, fy + 1.15 * fh
        if cabeza_abajo - cabeza_arriba <= lado_px:
            top = _clamp(cy - lado_px / 2, cabeza_abajo - lado_px, cabeza_arriba)
        else:
            top = (cabeza_arriba + cabeza_abajo) / 2 - lado_px / 2
        cy = top + lado_px / 2
        return normalizar({'x': cx / ancho, 'y': cy / alto, 'lado': lado_px / menor}, origen='cara')
    y = 0.5
    if alto > ancho:
        y = (0.2 * (alto - menor) + menor / 2) / alto
    return normalizar({'x': 0.5, 'y': y, 'lado': 1}, origen='sin_cara')


def _clamp(v, minimo, maximo):
    return max(minimo, min(maximo, v))


def region(ancho, alto, encuadre):
    """Cuadrado (left, top, lado_px) del encuadre sobre la foto. En cada eje, si el cuadrado entra no se sale de la foto;
    si no entra, la foto queda dentro del cuadrado. La pantalla de edición usa la misma regla."""
    lado_px = encuadre['lado'] * min(ancho, alto)
    left = encuadre['x'] * ancho - lado_px / 2
    top = encuadre['y'] * alto - lado_px / 2
    left = _clamp(left, min(0, ancho - lado_px), max(0, ancho - lado_px))
    top = _clamp(top, min(0, alto - lado_px), max(0, alto - lado_px))
    return left, top, lado_px


def componer(imagen, encuadre, px=MINIATURA_PX):
    """Miniatura px×px: la foto en la región del encuadre, y lo que cae fuera de la foto se rellena con la misma foto
    agrandada, difuminada y algo oscurecida."""
    ancho, alto = imagen.size
    left, top, lado = region(ancho, alto, encuadre)
    escala = px / lado
    # Fondo: la foto recortada «cover» a un cuadrado con el mismo centro.
    menor = min(ancho, alto)
    cx, cy = left + lado / 2, top + lado / 2
    cover = min(menor, lado)
    c_left = _clamp(cx - cover / 2, 0, ancho - cover)
    c_top = _clamp(cy - cover / 2, 0, alto - cover)
    fondo = imagen.resize((px, px), Image.LANCZOS, box=(c_left, c_top, c_left + cover, c_top + cover))
    fondo = fondo.filter(ImageFilter.GaussianBlur(px / 14))
    fondo = ImageEnhance.Brightness(fondo).enhance(0.85)
    # Frente: la parte de la foto que cae dentro de la región.
    i_left, i_top = max(left, 0), max(top, 0)
    i_right, i_bottom = min(left + lado, ancho), min(top + lado, alto)
    if i_right - i_left < 1 or i_bottom - i_top < 1:
        return fondo
    destino = (round((i_left - left) * escala), round((i_top - top) * escala),
               round((i_right - left) * escala), round((i_bottom - top) * escala))
    tam = (max(1, destino[2] - destino[0]), max(1, destino[3] - destino[1]))
    if tam == (px, px):
        return imagen.resize((px, px), Image.LANCZOS, box=(i_left, i_top, i_right, i_bottom))
    trozo = imagen.resize(tam, Image.LANCZOS, box=(i_left, i_top, i_right, i_bottom))
    fondo.paste(trozo, (destino[0], destino[1]))
    return fondo


def _borrar_archivo(employee, nombre, conservar=''):
    """Borra el archivo de una miniatura anterior, nunca el que se acaba de guardar ni uno que use otro legajo.
    Si falla el borrado solo se registra: el archivo huérfano no rompe nada."""
    if not nombre or nombre == conservar:
        return
    try:
        modelo = type(employee)
        if modelo.objects.filter(photo_thumb=nombre).exclude(pk=employee.pk).exists():
            return
        modelo._meta.get_field('photo_thumb').storage.delete(nombre)
    except Exception:
        log.warning('No se pudo borrar una miniatura anterior del legajo %s', employee.pk, exc_info=True)


def _miniatura_en_base(employee):
    """Nombre de la miniatura que la base tiene para ESTE legajo (puede diferir de la del objeto en memoria)."""
    if not employee.pk:
        return ''
    return type(employee).objects.filter(pk=employee.pk).values_list('photo_thumb', flat=True).first() or ''


def borrar_miniatura(employee):
    """Deja vacíos la miniatura y el encuadre en la base y recién después borra el archivo anterior de ese legajo."""
    anterior = _miniatura_en_base(employee) or (employee.photo_thumb.name if employee.photo_thumb else '')
    if employee.pk:
        type(employee).objects.filter(pk=employee.pk).update(photo_thumb=None, photo_frame=None)
    employee.photo_thumb = None
    employee.photo_frame = None
    _borrar_archivo(employee, anterior)


def actualizar_miniatura(employee, encuadre=None, foto_nueva=False):
    """Genera (o regenera) la miniatura. `encuadre` None = automático; un dict = manual. Devuelve True si quedó guardada.
    Orden seguro: escribe la miniatura nueva (con nombre único), actualiza la base y recién después borra la anterior.
    No vuelve a llamar a save() del legajo: actualiza las columnas directo.
    Si falla y `foto_nueva` es True, la miniatura vieja era de la foto anterior: se quita (y con ella el encuadre) para que se
    muestre la foto original; el próximo guardado reintenta. Si la foto no cambió, la miniatura vieja se deja."""
    if not (employee.photo and employee.photo.name):
        borrar_miniatura(employee)
        return False
    guardado = ''
    try:
        imagen = abrir(employee)
        if encuadre is None:
            datos = encuadre_automatico(imagen)
        else:
            datos = normalizar(encuadre, origen='manual')
            if datos is None:
                datos = encuadre_automatico(imagen)
        miniatura = componer(imagen, datos)

        from .models import ruta_legajo
        storage = type(employee)._meta.get_field('photo_thumb').storage
        anterior = _miniatura_en_base(employee)
        buf = BytesIO()
        miniatura.save(buf, 'JPEG', quality=85, optimize=True, progressive=True)
        guardado = storage.save(ruta_legajo(employee, f'{PREFIJO_MINIATURA}{secrets.token_hex(5)}.jpg'),
                                ContentFile(buf.getvalue()))
        type(employee).objects.filter(pk=employee.pk).update(photo_thumb=guardado, photo_frame=datos)
        employee.photo_thumb = guardado
        employee.photo_frame = datos
        _borrar_archivo(employee, anterior, conservar=guardado)
        return True
    except Exception as e:
        if guardado and employee.photo_thumb != guardado:
            _borrar_archivo(employee, guardado)  # se escribió pero no se pudo registrar: no queda huérfano
        if isinstance(e, (FotoNoProcesable, UnidentifiedImageError)):
            log.warning('La foto del legajo %s no se puede convertir en miniatura: %s', employee.pk, e)
        else:
            log.warning('No se pudo generar la miniatura de la foto del legajo %s', employee.pk, exc_info=True)
        if foto_nueva:
            try:
                borrar_miniatura(employee)
            except Exception:
                log.warning('No se pudo quitar la miniatura vieja del legajo %s', employee.pk, exc_info=True)
        return False
