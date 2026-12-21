"""Pruebas de lo que se ve de la foto del legajo: el editor de encuadre en «Editar legajo» y la miniatura en la ficha y en la lista.

No dependen de cómo se genera la miniatura (eso está en tests_fotos.py): acá el estado se arma a mano con `update`.
Correr:  python manage.py test employees.tests_fotos_pantalla      (con DEBUG=True o SECRET_KEY definido en el entorno)
Las imágenes se dibujan con Pillow y todos los datos son inventados.
"""
import datetime
import io
import os
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .models import Employee
from .tests_pantallas import datos_form

MEDIA = tempfile.mkdtemp(prefix='rrhh-fotos-pantalla-')
ORIGINAL = 'legajos/901/foto.jpg'
MINIATURA = 'legajos/901/foto_miniatura.jpg'
ENCUADRE = {'x': 0.4321, 'y': 0.3, 'lado': 0.75, 'origen': 'cara'}


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def dibujar(relativa, tamano):
    """Dibuja una imagen lisa en la media de prueba."""
    ruta = os.path.join(MEDIA, *relativa.split('/'))
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    Image.new('RGB', tamano, (120, 160, 200)).save(ruta, 'JPEG')


class PantallaFotoTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = override_settings(MEDIA_ROOT=MEDIA)
        cls._media.enable()
        cls.addClassCleanup(cls._media.disable)

    def setUp(self):
        cache.clear()
        self.cliente = Client()
        self.cliente.force_login(User.objects.create_superuser('jefa', 'jefa@x.com', 'clave-de-prueba-1234'))
        self.emp = Employee.objects.create(first_name='Ana', last_name='Pérez', email='ana@x.com', position='Técnica',
                                           hire_date=datetime.date(2022, 3, 1), employee_leg='901', dni='30111901',
                                           cuil='27-30111901-4')

    def con_foto(self, miniatura=True):
        """Le pone foto (y miniatura con su encuadre) sin pasar por save(), para no depender de la generación."""
        dibujar(ORIGINAL, (300, 400))
        datos = {'photo': ORIGINAL}
        if miniatura:
            dibujar(MINIATURA, (320, 320))
            datos.update(photo_thumb=MINIATURA, photo_frame=ENCUADRE)
        Employee.objects.filter(pk=self.emp.pk).update(**datos)

    def formulario(self):
        r = self.cliente.get(reverse('employee_update', args=[self.emp.pk]))
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_formulario_con_foto_dibuja_el_editor_con_los_valores_del_encuadre(self):
        self.con_foto()
        html = self.formulario()
        self.assertIn('data-encuadre', html)
        self.assertIn('data-src="/media/' + ORIGINAL + '"', html)
        self.assertIn('role="group" aria-label="Encuadre de la foto"', html)
        self.assertIn('tabindex="0"', html)
        # Sin JavaScript se ve la miniatura.
        self.assertIn('class="encuadre-foto" src="/media/' + MINIATURA + '"', html)
        for nombre, valor in (('encuadre_x', '0.4321'), ('encuadre_y', '0.3'), ('encuadre_lado', '0.75')):
            self.assertRegex(html, r'<input type="hidden" name="%s" value="%s" id="id_%s"' % (nombre, valor, nombre))
        self.assertIn('name="encuadre_auto"', html)
        self.assertIn('id="id_encuadre_auto"', html)
        self.assertIn('Encuadre automático.', html)
        # el encuadre guardado va en data-* para que el JS detecte un ajuste sin guardar
        self.assertIn('data-x="0.4321" data-y="0.3" data-lado="0.75"', html)
        self.assertIn('Volver al automático', html)
        self.assertIn('rrhh/js/encuadre.js', html)

    def test_el_origen_se_muestra_en_palabras(self):
        self.con_foto()
        Employee.objects.filter(pk=self.emp.pk).update(photo_frame=dict(ENCUADRE, origen='sin_cara'))
        self.assertIn('No se encontró la cara: conviene ajustarla.', self.formulario())
        Employee.objects.filter(pk=self.emp.pk).update(photo_frame=dict(ENCUADRE, origen='manual'))
        self.assertIn('Encuadre ajustado a mano.', self.formulario())

    def test_formulario_con_foto_sin_miniatura_muestra_la_original(self):
        self.con_foto(miniatura=False)
        html = self.formulario()
        self.assertIn('data-encuadre', html)
        self.assertIn('class="encuadre-foto" src="/media/' + ORIGINAL + '"', html)

    def test_con_errores_y_foto_nueva_no_hay_editor_sino_el_aviso(self):
        self.con_foto()
        buf = io.BytesIO()
        Image.new('RGB', (50, 50)).save(buf, 'JPEG')
        datos = datos_form(self.emp, last_name='', encuadre_x='0.9', encuadre_y='0.9', encuadre_lado='0.5',
                           photo=SimpleUploadedFile('nueva.jpg', buf.getvalue(), content_type='image/jpeg'))
        r = self.cliente.post(reverse('employee_update', args=[self.emp.pk]), datos)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('La foto nueva se encuadra sola al guardar; después la podés ajustar acá.', html)
        self.assertNotIn('data-encuadre', html)
        self.assertNotIn('data-src', html)
        self.assertNotIn('name="encuadre_x"', html)  # los valores del encuadre viejo no se reenvían

    def test_con_errores_sin_foto_nueva_el_editor_conserva_lo_enviado_y_lo_guardado(self):
        self.con_foto()
        datos = datos_form(self.emp, last_name='', encuadre_x='0.9', encuadre_y='0.8', encuadre_lado='0.5')
        r = self.cliente.post(reverse('employee_update', args=[self.emp.pk]), datos)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('data-x="0.4321" data-y="0.3" data-lado="0.75"', html)  # lo guardado
        self.assertRegex(html, r'<input type="hidden" name="encuadre_x" value="0.9"')  # lo enviado

    def test_formulario_sin_foto_no_tiene_editor(self):
        html = self.formulario()
        self.assertNotIn('data-encuadre', html)
        self.assertNotIn('encuadre-vista', html)
        self.assertIn('name="photo"', html)

    def test_alta_no_tiene_editor(self):
        r = self.cliente.get(reverse('employee_create'))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('data-encuadre', r.content.decode())

    def test_ficha_y_lista_usan_la_miniatura_si_existe(self):
        self.con_foto()
        ficha = self.cliente.get(reverse('employee_detail', args=[self.emp.pk])).content.decode()
        self.assertIn('src="/media/' + MINIATURA + '"', ficha)
        self.assertNotIn('src="/media/' + ORIGINAL + '"', ficha)
        lista = self.cliente.get(reverse('employee_list')).content.decode()
        self.assertIn('src="/media/' + MINIATURA + '"', lista)
        self.assertNotIn('src="/media/' + ORIGINAL + '"', lista)

    def test_ficha_y_lista_usan_la_original_si_no_hay_miniatura(self):
        self.con_foto(miniatura=False)
        ficha = self.cliente.get(reverse('employee_detail', args=[self.emp.pk])).content.decode()
        self.assertIn('src="/media/' + ORIGINAL + '"', ficha)
        lista = self.cliente.get(reverse('employee_list')).content.decode()
        self.assertIn('src="/media/' + ORIGINAL + '"', lista)
        self.assertNotIn('foto_miniatura', lista)
