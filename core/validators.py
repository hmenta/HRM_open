"""Validadores reutilizables para subida de archivos."""

from django.core.exceptions import ValidationError

ALLOWED_DOC_EXT = ('.pdf', '.jpg', '.jpeg', '.png')
ALLOWED_IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.webp')
ALLOWED_PDF_EXT = ('.pdf',)
ALLOWED_ZIP_EXT = ('.zip',)

MAX_DOC_MB = 10
MAX_IMAGE_MB = 5
MAX_PDF_MB = 15
MAX_ZIP_MB = 50


def _extension(filename: str) -> str:
    name = (filename or '').lower()
    dot = name.rfind('.')
    return name[dot:] if dot >= 0 else ''


def validate_uploaded_file(uploaded, allowed_ext, max_mb, label='Archivo'):
    if not uploaded:
        return uploaded
    ext = _extension(getattr(uploaded, 'name', ''))
    if ext not in allowed_ext:
        raise ValidationError(
            f'{label}: extensión no permitida ({ext or "sin extensión"}). '
            f'Permitidas: {", ".join(allowed_ext)}'
        )
    size = getattr(uploaded, 'size', None)
    if size is not None and size > max_mb * 1024 * 1024:
        raise ValidationError(f'{label}: supera el máximo de {max_mb} MB.')
    return uploaded


def validate_document_file(uploaded):
    return validate_uploaded_file(uploaded, ALLOWED_DOC_EXT, MAX_DOC_MB, 'Documento')


def validate_image_file(uploaded):
    return validate_uploaded_file(uploaded, ALLOWED_IMAGE_EXT, MAX_IMAGE_MB, 'Imagen')


def validate_pdf_file(uploaded):
    return validate_uploaded_file(uploaded, ALLOWED_PDF_EXT, MAX_PDF_MB, 'PDF')


def validate_zip_file(uploaded):
    return validate_uploaded_file(uploaded, ALLOWED_ZIP_EXT, MAX_ZIP_MB, 'ZIP')
