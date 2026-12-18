"""Base común de las pruebas de pantallas (Puestos y Compensaciones): importa un modelo, una matriz y dos descripciones SINTÉTICAS
(todo inventado, ver tests_excel.py) y crea los usuarios de cada perfil. No tiene casos de prueba propios: es un mixin."""
import io
import os
import tempfile
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.core.management import call_command

from . import tests_excel as te


class DatosDePrueba:
    """Mixin para TestCase: deja en la base los factores, grados, diccionario y dos puestos sintéticos («Uno» completo y «Dos» con
    el idioma sin marcar) y estos usuarios (la contraseña es la de `CLAVE`, inventada para las pruebas):
      admin   superusuario (ve y edita todo, también compensaciones)
      flor    sin ningún permiso (como el usuario común del sistema real)
      editor  permisos de puestos (alta, edición, borrado y diccionario) pero NO de compensaciones
      mira    solo ver_compensaciones
    """
    CLAVE = 'clave-de-prueba-123'

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        with tempfile.TemporaryDirectory() as tmp:
            modelo, matriz, desc = (os.path.join(tmp, n) for n in ('modelo.xlsx', 'matriz.xlsx', 'desc'))
            os.mkdir(desc)
            te.libro_modelo().save(modelo)
            te.libro_matriz().save(matriz)
            te.libro_descripcion().save(os.path.join(desc, 'Uno.xlsx'))
            te.libro_descripcion(nombre='PUESTO DE PRUEBA DOS', marcas=dict(te.MARCAS, idioma=None)).save(os.path.join(desc, 'Dos.xlsx'))
            call_command('importar_puestos', '--modelo', modelo, '--matriz', matriz, '--descripciones', desc, stdout=io.StringIO())
        cls.admin = User.objects.create_superuser('admin', 'a@example.com', cls.CLAVE)
        cls.flor = User.objects.create_user('flor', password=cls.CLAVE)
        cls.editor = User.objects.create_user('editor', password=cls.CLAVE)
        cls.editor.user_permissions.add(*Permission.objects.filter(
            content_type__app_label='puestos', codename__in=['add_puesto', 'change_puesto', 'delete_puesto', 'change_competencia']))
        cls.mira = User.objects.create_user('mira', password=cls.CLAVE)
        cls.mira.user_permissions.add(Permission.objects.get(codename='ver_compensaciones'))

    @staticmethod
    def esperado_uno():
        """Puntos del puesto «Uno» con la matriz sintética (niveles marcados + blandas fijo = J_blandas / 5)."""
        suma = sum(te.puntos_nivel(c, n, 6 if c == 'niveles_cargo' else 5) for c, n in te.MARCAS.items())
        return Decimal(str(round(suma + te.PUNTOS_TOTALES * te.PONDERACIONES['blandas'] / 5, 3)))

    @staticmethod
    def formas(valor, decimales=1):
        """Un número escrito de las dos maneras en que podría salir en pantalla (coma o punto decimal)."""
        t = f'{float(valor):.{decimales}f}'
        return {t, t.replace('.', ',')}
