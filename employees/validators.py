"""Validación de archivos subidos (fotos, documentos y certificados)."""
import os

from django.conf import settings
from django.core.exceptions import ValidationError

# extensión permitida -> cómo tiene que empezar el archivo de verdad (no alcanza con el nombre)
_FIRMAS = {
    '.pdf': (b'%PDF-',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
}


def _ya_guardado(f):
    # Los archivos que ya estaban guardados no se revisan de nuevo (solo los que se suben ahora).
    return getattr(f, '_committed', False)


def _revisar_tamano(f, max_mb=None):
    max_mb = max_mb or settings.SUBIDA_MAX_MB
    if f.size > max_mb * 1024 * 1024:
        raise ValidationError(f'El archivo pesa más de {max_mb} MB.')


def validar_adjunto(f, max_mb=None):
    """Documentos y certificados: solo PDF, JPG o PNG, del tamaño permitido y con contenido real.
    `max_mb` permite un tope distinto de SUBIDA_MAX_MB (los recibos de sueldo usan RECIBOS_MAX_MB)."""
    if _ya_guardado(f):
        return
    ext = os.path.splitext(f.name or '')[1].lower()
    if ext not in _FIRMAS:
        raise ValidationError('Solo se aceptan archivos PDF, JPG o PNG.')
    _revisar_tamano(f, max_mb)
    f.seek(0)
    cabecera = f.read(16)
    f.seek(0)
    if not any(cabecera.startswith(firma) for firma in _FIRMAS[ext]):
        raise ValidationError('El contenido del archivo no corresponde a un PDF, JPG o PNG válido.')


def validar_foto(f):
    """Fotos del legajo: JPG, PNG o WebP y del tamaño permitido (que sea una imagen real lo comprueba Pillow)."""
    if _ya_guardado(f):
        return
    ext = os.path.splitext(f.name or '')[1].lower()
    if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
        raise ValidationError('La foto tiene que ser JPG, PNG o WebP.')
    _revisar_tamano(f)
