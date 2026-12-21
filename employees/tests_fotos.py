"""Pruebas de la miniatura y el encuadre de las fotos de legajo (employees/fotos.py).

Las imágenes se dibujan con Pillow y la detección de cara se reemplaza por una caja conocida, así que no dependen de
OpenCV ni de fotos reales. Todos los datos son inventados.
"""
import io
import os
import re
import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw

from . import fotos
from .models import Employee
from .tests_pantallas import CLAVE, datos_form, legajo, usuario

MEDIA = tempfile.mkdtemp(prefix='rrhh-fotos-')


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def imagen_bytes(ancho, alto, formato='JPEG', exif_orientacion=None, color=(200, 120, 60)):
    """Foto dibujada: fondo de color con una «cabeza» oscura arriba a la izquierda (sirve para ver rotaciones)."""
    img = Image.new('RGB', (ancho, alto), color)
    ImageDraw.Draw(img).rectangle((0, 0, ancho // 4, alto // 8), fill=(10, 10, 10))
    buf = io.BytesIO()
    if exif_orientacion:
        exif = Image.Exif()
        exif[0x0112] = exif_orientacion
        img.save(buf, formato, exif=exif)
    else:
        img.save(buf, formato)
    return buf.getvalue()


def subir(emp, datos, nombre='retrato.jpg'):
    """Sube la foto y guarda. Sin transacción de por medio la miniatura se genera en el acto (en las pruebas hay que
    ejecutar los on_commit: ver FotosBase.subir)."""
    emp.photo.save(nombre, ContentFile(datos), save=True)
    return Employee.objects.get(pk=emp.pk)


def archivos_de_miniatura():
    """Nombres (relativos a MEDIA) de todas las miniaturas que hay en disco."""
    return sorted(os.path.relpath(os.path.join(raiz, f), MEDIA).replace(os.sep, '/')
                  for raiz, _, nombres in os.walk(MEDIA) for f in nombres if f.startswith(fotos.PREFIJO_MINIATURA))


@override_settings(MEDIA_ROOT=MEDIA)
class FotosBase(TestCase):
    def setUp(self):
        self.emp = legajo()

    def subir(self, emp, datos, nombre='retrato.jpg'):
        """Sube la foto y ejecuta los on_commit (el trabajo con archivos del legajo corre al confirmar la transacción)."""
        with self.captureOnCommitCallbacks(execute=True):
            emp.photo.save(nombre, ContentFile(datos), save=True)
        return Employee.objects.get(pk=emp.pk)

    def abrir_miniatura(self, emp):
        emp.refresh_from_db()
        with emp.photo_thumb.storage.open(emp.photo_thumb.name, 'rb') as f:
            img = Image.open(f)
            img.load()
        return img


class EncuadreTests(FotosBase):
    def test_con_cara_en_foto_alta_la_cabeza_queda_dentro(self):
        img = Image.new('RGB', (400, 800))
        # cara de 100×120 px con el centro en (200, 150)
        with mock.patch.object(fotos, 'detectar_cara', return_value=(150 / 400, 90 / 800, 100 / 400, 120 / 800)):
            e = fotos.encuadre_automatico(img)
        self.assertEqual(e['origen'], 'cara')
        lado_px = e['lado'] * 400
        self.assertAlmostEqual(lado_px, 240, delta=1)  # 2 × el lado mayor de la cara
        left, top, lado = fotos.region(400, 800, e)
        # el cuadrado contiene la cara entera y el centro de la cara está cerca del 45 % desde arriba
        self.assertLessEqual(left, 150)
        self.assertLessEqual(top, 90)
        self.assertGreaterEqual(left + lado, 250)
        self.assertGreaterEqual(top + lado, 210)
        self.assertAlmostEqual((150 - top) / lado, 0.45, delta=0.02)

    def test_cara_que_ocupa_todo_el_ancho_rellena(self):
        img = Image.new('RGB', (400, 600))
        with mock.patch.object(fotos, 'detectar_cara', return_value=(0.05, 0.2, 0.9, 0.6)):
            e = fotos.encuadre_automatico(img)
        self.assertEqual(e['origen'], 'cara')
        self.assertGreater(e['lado'], 1)
        mini = fotos.componer(img, e)
        self.assertEqual(mini.size, (320, 320))

    def test_sin_cara_foto_alta_arranca_arriba(self):
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            e = fotos.encuadre_automatico(Image.new('RGB', (400, 800)))
        self.assertEqual(e, {'x': 0.5, 'y': 0.35, 'lado': 1.0, 'origen': 'sin_cara'})

    def test_sin_cara_foto_apaisada_queda_centrada(self):
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            e = fotos.encuadre_automatico(Image.new('RGB', (800, 400)))
        self.assertEqual((e['x'], e['y'], e['lado']), (0.5, 0.5, 1.0))

    def test_sin_opencv_se_usa_sin_cara(self):
        # Simula que «import cv2» falla.
        with mock.patch.dict('sys.modules', {'cv2': None}):
            self.assertIsNone(fotos.detectar_cara(Image.new('RGB', (200, 200))))
            self.assertEqual(fotos.encuadre_automatico(Image.new('RGB', (200, 200)))['origen'], 'sin_cara')

    def test_region_respeta_los_limites(self):
        # entra: no se sale de la foto aunque el centro pedido esté en la punta
        left, top, lado = fotos.region(400, 800, {'x': 0.0, 'y': 0.0, 'lado': 0.5})
        self.assertEqual((left, top, lado), (0, 0, 200))
        left, top, lado = fotos.region(400, 800, {'x': 1.0, 'y': 1.0, 'lado': 0.5})
        self.assertEqual((left, top), (200, 600))
        # no entra en ningún eje (lado 2): la foto queda dentro del cuadrado
        left, top, lado = fotos.region(400, 800, {'x': 0.5, 'y': 0.5, 'lado': 2.0})
        self.assertEqual(lado, 800)
        self.assertEqual(left, -200)
        self.assertEqual(top, 0)
        left, _, _ = fotos.region(400, 800, {'x': 0.0, 'y': 0.5, 'lado': 2.0})
        self.assertEqual(left, -400)  # el eje que no entra se mueve entre [ancho - lado, 0]: la foto no se corta

    def test_normalizar(self):
        self.assertIsNone(fotos.normalizar('basura'))
        self.assertIsNone(fotos.normalizar({'x': 'a', 'y': 1, 'lado': 1}))
        self.assertIsNone(fotos.normalizar({'x': float('nan'), 'y': 1, 'lado': 1}))
        self.assertIsNone(fotos.normalizar({'x': 0.5, 'y': 0.5}))
        n = fotos.normalizar({'x': -3, 'y': 7.123456, 'lado': 99}, origen='manual')
        self.assertEqual(n, {'x': 0.0, 'y': 1.0, 'lado': 2.0, 'origen': 'manual'})
        self.assertEqual(fotos.normalizar({'x': 0.5, 'y': 0.5, 'lado': 0.01})['lado'], 0.25)
        self.assertEqual(fotos.normalizar({'x': 0.123456, 'y': 0.5, 'lado': 1})['x'], 0.1235)


class MiniaturaTests(FotosBase):
    def test_subir_foto_genera_miniatura_y_foto_url_la_usa(self):
        self.assertEqual(self.emp.foto_url, '')
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            emp = self.subir(self.emp, imagen_bytes(400, 800))
        self.assertRegex(emp.photo_thumb.name, r'^legajos/101/foto_miniatura_[0-9a-f]{10}\.jpg$')
        # el nombre no puede confundirse con una foto del importador del sistema anterior (foto.jpg, foto-2.jpg...)
        self.assertIsNone(re.fullmatch(r'legajos/101/foto(-\d+)?\.[a-z0-9]+', emp.photo_thumb.name))
        self.assertEqual(emp.photo_frame['origen'], 'sin_cara')
        self.assertEqual(self.abrir_miniatura(emp).size, (320, 320))
        self.assertEqual(emp.foto_url, emp.photo_thumb.url)

    def test_sin_miniatura_foto_url_es_la_original(self):
        emp = self.subir(self.emp, imagen_bytes(100, 100))
        Employee.objects.filter(pk=emp.pk).update(photo_thumb=None)
        emp.refresh_from_db()
        self.assertEqual(emp.foto_url, emp.photo.url)

    def test_exif_orientacion_6_sale_rotada(self):
        # Foto guardada apaisada 400×200 con orientación 6: se ve vertical (200×400) y la marca oscura (arriba a la izquierda
        # en el archivo) queda arriba a la derecha.
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            emp = self.subir(self.emp, imagen_bytes(400, 200, exif_orientacion=6))
        self.assertEqual(fotos.abrir(emp).size, (200, 400))
        mini = self.abrir_miniatura(emp)
        self.assertEqual(mini.size, (320, 320))
        self.assertLess(sum(mini.getpixel((300, 10))), 150)   # oscuro arriba a la derecha
        self.assertGreater(sum(mini.getpixel((10, 10))), 300)  # claro arriba a la izquierda

    def test_cambiar_la_foto_regenera_y_borra_la_anterior(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        primera, miniatura_anterior = emp.photo.name, emp.photo_thumb.name
        antes = set(archivos_de_miniatura())  # el MEDIA de la prueba es compartido: se compara contra lo que había
        storage = emp.photo_thumb.storage
        self.assertTrue(storage.exists(miniatura_anterior))
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            emp = self.subir(emp, imagen_bytes(300, 500, color=(1, 2, 3)), nombre='otra.jpg')
        self.assertNotEqual(emp.photo.name, primera)
        self.assertNotEqual(emp.photo_thumb.name, miniatura_anterior)  # nombre nuevo...
        self.assertFalse(storage.exists(miniatura_anterior))           # ...y el archivo anterior ya no está
        self.assertTrue(storage.exists(emp.photo_thumb.name))
        self.assertEqual(set(archivos_de_miniatura()), antes - {miniatura_anterior} | {emp.photo_thumb.name})
        self.assertEqual(emp.photo_frame['origen'], 'sin_cara')
        self.assertLess(sum(self.abrir_miniatura(emp).getpixel((200, 200))), 30)

    def test_quitar_la_foto_borra_la_miniatura(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        storage = emp.photo_thumb.storage
        nombre = emp.photo_thumb.name
        self.assertTrue(storage.exists(nombre))
        emp.photo = None
        with self.captureOnCommitCallbacks(execute=True):
            emp.save()
        emp.refresh_from_db()
        self.assertFalse(emp.photo_thumb)
        self.assertIsNone(emp.photo_frame)
        self.assertFalse(storage.exists(nombre))
        self.assertEqual(emp.foto_url, '')

    def test_guardado_parcial_sin_foto_no_regenera(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        with mock.patch.object(fotos, 'actualizar_miniatura') as m:
            emp.position = 'Otra'
            emp.save(update_fields=['position'])
            emp.save()
        m.assert_not_called()

    def test_foto_rota_no_impide_guardar(self):
        with self.assertLogs('employees.fotos', 'WARNING'):
            emp = self.subir(self.emp, b'esto no es una imagen')
        self.assertTrue(Employee.objects.filter(pk=emp.pk).exists())
        self.assertFalse(emp.photo_thumb)
        self.assertEqual(emp.foto_url, emp.photo.url)

    def test_falla_inesperada_no_impide_guardar(self):
        with mock.patch.object(fotos, 'actualizar_miniatura', side_effect=RuntimeError('disco')), \
                self.assertLogs('employees.models', 'WARNING'):
            emp = self.subir(self.emp, imagen_bytes(100, 100))
        self.assertTrue(emp.photo.name)

    def test_png_con_transparencia_va_con_fondo_blanco(self):
        img = Image.new('RGBA', (100, 100), (0, 0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, 'PNG')
        emp = self.subir(self.emp, buf.getvalue(), nombre='x.png')
        self.assertEqual(fotos.abrir(emp).getpixel((5, 5)), (255, 255, 255))

    def foto_en_modo(self, img, formato='PNG', nombre='x.png', **opciones):
        buf = io.BytesIO()
        img.save(buf, formato, **opciones)
        emp = self.emp
        emp.photo.save(nombre, ContentFile(buf.getvalue()), save=False)
        return emp

    def test_png_gris_de_16_bits_no_sale_blanco(self):
        img = Image.new('I;16', (40, 40), 32768)  # gris medio
        emp = self.foto_en_modo(img)
        pixel = fotos.abrir(emp).getpixel((5, 5))
        for canal in pixel:
            self.assertAlmostEqual(canal, 128, delta=2)
        # y también en modo «I» (enteros de 32 bits con valores de 16 bits)
        emp = self.foto_en_modo(Image.new('I', (40, 40), 16384), formato='TIFF', nombre='x.tif')
        for canal in fotos.abrir(emp).getpixel((5, 5)):
            self.assertAlmostEqual(canal, 64, delta=2)

    def test_paleta_con_alfa_se_aplana_sobre_blanco(self):
        # Pillow no escribe PA en ningún formato: el modo llega a abrir() mockeando Image.open.
        emp = self.foto_en_modo(Image.new('RGB', (20, 20)))
        img = Image.new('PA', (20, 20))
        img.putalpha(0)
        self.assertEqual(img.mode, 'PA')
        with mock.patch('employees.fotos.Image.open', return_value=img):
            self.assertEqual(fotos.abrir(emp).getpixel((3, 3)), (255, 255, 255))

    def test_imagen_demasiado_grande_que_no_es_jpeg_no_se_decodifica(self):
        emp = self.foto_en_modo(Image.new('RGB', (30, 30)))
        with mock.patch.object(fotos, 'MAX_PIXELES', 100), mock.patch.object(Image.Image, 'load') as carga:
            with self.assertRaises(fotos.FotoNoProcesable):
                fotos.abrir(emp)
        carga.assert_not_called()

    def test_foto_nueva_con_miniatura_que_falla_muestra_la_original_nueva(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        vieja = emp.photo_thumb.name
        storage = emp.photo_thumb.storage
        with mock.patch.object(fotos, 'componer', side_effect=RuntimeError('falla')), self.assertLogs('employees.fotos', 'WARNING'):
            emp = self.subir(emp, imagen_bytes(300, 500), nombre='nueva.jpg')
        self.assertFalse(emp.photo_thumb)
        self.assertIsNone(emp.photo_frame)
        self.assertEqual(emp.foto_url, emp.photo.url)
        self.assertNotIn('foto_miniatura', emp.foto_url)
        self.assertFalse(storage.exists(vieja))
        # el próximo guardado reintenta
        with self.captureOnCommitCallbacks(execute=True):
            emp.save()
        emp.refresh_from_db()
        self.assertTrue(emp.photo_thumb)

    def test_falla_con_la_misma_foto_deja_la_miniatura_que_habia(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        vieja = emp.photo_thumb.name
        with mock.patch.object(fotos, 'componer', side_effect=RuntimeError('falla')), self.assertLogs('employees.fotos', 'WARNING'):
            self.assertFalse(fotos.actualizar_miniatura(emp, {'x': 0.5, 'y': 0.5, 'lado': 0.5}))
        emp.refresh_from_db()
        self.assertEqual(emp.photo_thumb.name, vieja)


class SeguridadDeArchivosTests(FotosBase):
    def test_dos_legajos_que_comparten_carpeta_no_se_pisan(self):
        # «10/1» y «10-1» se sanean al mismo nombre de carpeta: legajos/10-1
        a = legajo(employee_leg='10/1', dni='30000001', cuil='27-30000001-4', email='a@x.com')
        b = legajo(employee_leg='10-1', dni='30000002', cuil='27-30000002-4', email='b@x.com')
        a = self.subir(a, imagen_bytes(300, 300, color=(250, 0, 0)))
        miniatura_a = a.photo_thumb.name
        contenido_a = a.photo_thumb.storage.open(miniatura_a, 'rb').read()
        b = self.subir(b, imagen_bytes(300, 300, color=(0, 0, 250)))
        self.assertNotEqual(b.photo_thumb.name, miniatura_a)
        self.assertEqual(os.path.dirname(b.photo_thumb.name), os.path.dirname(miniatura_a))
        a.refresh_from_db()
        self.assertEqual(a.photo_thumb.name, miniatura_a)
        self.assertEqual(a.photo_thumb.storage.open(miniatura_a, 'rb').read(), contenido_a)
        # y regenerar la de b tampoco toca la de a
        with self.captureOnCommitCallbacks(execute=True):
            b.photo_frame = None
            b.photo_thumb = None
            b.save()
        self.assertTrue(a.photo_thumb.storage.exists(miniatura_a))

    def test_nunca_se_borra_una_miniatura_que_usa_otro_legajo(self):
        a = self.subir(legajo(employee_leg='7', dni='30000003', cuil='27-30000003-4', email='c@x.com'), imagen_bytes(200, 200))
        b = self.subir(legajo(employee_leg='8', dni='30000004', cuil='27-30000004-4', email='d@x.com'), imagen_bytes(200, 200))
        # datos viejos con el mismo archivo en dos legajos: al regenerar b no se borra el de a
        Employee.objects.filter(pk=b.pk).update(photo_thumb=a.photo_thumb.name)
        b.refresh_from_db()
        self.assertTrue(fotos.actualizar_miniatura(b))
        self.assertTrue(a.photo_thumb.storage.exists(a.photo_thumb.name))

    def test_si_se_deshace_la_transaccion_no_se_escribe_ni_se_borra_nada(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        antes = archivos_de_miniatura()
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                emp.photo.save('otra.jpg', ContentFile(imagen_bytes(300, 500)), save=True)
                transaction.set_rollback(True)  # el formset inválido o la simulación del importador deshacen todo
        self.assertEqual(callbacks, [])
        self.assertEqual(archivos_de_miniatura(), antes)
        # y las que quedan encoladas no corren hasta que se confirma
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            emp.photo.save('tercera.jpg', ContentFile(imagen_bytes(300, 500)), save=True)
        self.assertEqual(archivos_de_miniatura(), antes)
        self.assertEqual(len(callbacks), 1)

    def test_con_only_sin_foto_no_regenera(self):
        emp = self.subir(self.emp, imagen_bytes(300, 300))
        Employee.objects.filter(pk=emp.pk).update(photo_thumb=None, photo_frame=None)
        parcial = Employee.objects.only('first_name').get(pk=emp.pk)
        with mock.patch.object(fotos, 'actualizar_miniatura') as m, self.captureOnCommitCallbacks(execute=True) as cb:
            parcial.first_name = 'Otro'
            parcial.save()
        m.assert_not_called()
        self.assertEqual(cb, [])


class FormularioFotoTests(FotosBase):
    def setUp(self):
        super().setUp()
        self.user = usuario('editor', 'change_employee')
        self.c = Client()
        self.c.force_login(self.user)
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            self.emp = self.subir(self.emp, imagen_bytes(400, 800))
        self.url = reverse('employee_update', args=[self.emp.pk])

    def post(self, url, datos):
        """POST del formulario ejecutando los on_commit (la miniatura se arma al confirmar la transacción)."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.c.post(url, datos)

    def test_formulario_trae_los_valores_iniciales(self):
        r = self.c.get(self.url)
        form = r.context['form']
        self.assertEqual(form.fields['encuadre_lado'].initial, 1.0)
        self.assertEqual(form.fields['encuadre_x'].initial, 0.5)

    def test_ajuste_manual_guarda_origen_manual(self):
        r = self.post(self.url, datos_form(self.emp, encuadre_x='0.4', encuadre_y='0.2', encuadre_lado='0.6'))
        self.assertEqual(r.status_code, 302)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame, {'x': 0.4, 'y': 0.2, 'lado': 0.6, 'origen': 'manual'})

    def test_ajuste_manual_sin_miniatura_previa_no_se_pierde(self):
        # Legajo con foto pero todavía sin miniatura (antes de correr encuadrar_fotos, o tras una falla): el ajuste vale igual.
        Employee.objects.filter(pk=self.emp.pk).update(photo_thumb=None, photo_frame=None)
        r = self.post(self.url, datos_form(self.emp, encuadre_x='0.4', encuadre_y='0.2', encuadre_lado='0.6'))
        self.assertEqual(r.status_code, 302)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame, {'x': 0.4, 'y': 0.2, 'lado': 0.6, 'origen': 'manual'})
        self.assertTrue(self.emp.photo_thumb.storage.exists(self.emp.photo_thumb.name))

    def test_miniatura_que_ya_no_esta_en_disco_se_regenera(self):
        self.emp.photo_thumb.storage.delete(self.emp.photo_thumb.name)
        with self.captureOnCommitCallbacks(execute=True):
            self.emp.save()
        self.emp.refresh_from_db()
        self.assertTrue(self.emp.photo_thumb.storage.exists(self.emp.photo_thumb.name))

    def test_valores_fuera_de_rango_se_recortan_y_basura_se_ignora(self):
        r = self.post(self.url, datos_form(self.emp, encuadre_x='5', encuadre_y='-1', encuadre_lado='9'))
        self.assertEqual(r.status_code, 302)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame, {'x': 1.0, 'y': 0.0, 'lado': 2.0, 'origen': 'manual'})
        antes = self.emp.photo_frame
        for x in ('hola', 'nan', 'inf', '-inf', '', '1e999'):
            r = self.post(self.url, datos_form(self.emp, encuadre_x=x, encuadre_y='0.1', encuadre_lado='1'))
            self.assertEqual(r.status_code, 302, x)  # la basura no es un error de formulario: se ignora y el legajo se guarda
            self.emp.refresh_from_db()
            self.assertEqual(self.emp.photo_frame, antes, x)

    def test_sin_cambios_no_regenera(self):
        with mock.patch.object(fotos, 'actualizar_miniatura') as m:
            self.post(self.url, datos_form(self.emp, encuadre_x='0.5', encuadre_y='0.35', encuadre_lado='1'))
            self.post(self.url, datos_form(self.emp))
        m.assert_not_called()

    def test_encuadre_auto_vuelve_al_automatico(self):
        self.post(self.url, datos_form(self.emp, encuadre_x='0.4', encuadre_y='0.2', encuadre_lado='0.6'))
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            self.post(self.url, datos_form(self.emp, encuadre_auto='1', encuadre_x='0.4', encuadre_y='0.2', encuadre_lado='0.6'))
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame['origen'], 'sin_cara')

    def test_foto_nueva_por_formulario_se_encuadra_sola(self):
        nueva = ContentFile(imagen_bytes(300, 300), name='nueva.jpg')
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            r = self.post(self.url, datos_form(self.emp, photo=nueva, encuadre_x='0.1', encuadre_y='0.1', encuadre_lado='0.5'))
        self.assertEqual(r.status_code, 302)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame['origen'], 'sin_cara')
        self.assertNotEqual(self.emp.photo.name, 'legajos/101/foto.jpg')


class ComandoTests(FotosBase):
    def setUp(self):
        super().setUp()
        self.original_detector = fotos.detector_disponible
        parche = mock.patch.object(fotos, 'detector_disponible', return_value=(True, ''))
        parche.start()
        self.addCleanup(parche.stop)
        with mock.patch.object(fotos, 'detectar_cara', return_value=None):
            self.emp = self.subir(self.emp, imagen_bytes(300, 300))
        Employee.objects.filter(pk=self.emp.pk).update(photo_thumb=None, photo_frame=None)

    def correr(self, *args):
        salida = io.StringIO()
        call_command('encuadrar_fotos', *args, stdout=salida, stderr=io.StringIO())
        return salida.getvalue()

    def test_sin_opencv_se_niega_y_no_toca_nada(self):
        with mock.patch.object(fotos, 'detector_disponible', return_value=(False, 'OpenCV no está instalado.')):
            for args in ((), ('--todas',), ('--simular',)):
                with self.assertRaisesMessage(CommandError, 'OpenCV no está instalado.'):
                    self.correr(*args)
        self.emp.refresh_from_db()
        self.assertFalse(self.emp.photo_thumb)

    def test_sin_opencv_con_sin_detector_corre_y_no_busca_caras(self):
        with mock.patch.object(fotos, 'detector_disponible', return_value=(False, 'falta')), \
                mock.patch.object(fotos, 'encuadre_automatico', wraps=fotos.encuadre_automatico) as auto:
            texto = self.correr('--sin-detector')
        self.assertIn('procesadas 1 (con cara 0, sin cara 1', texto)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame['origen'], 'sin_cara')
        self.assertTrue(auto.called)
        self.assertTrue(fotos._detector_activo)  # se vuelve a encender al terminar

    def test_sin_detector_ignora_a_opencv_aunque_este(self):
        with mock.patch.object(fotos, 'encuadre_automatico', wraps=fotos.encuadre_automatico):
            with fotos.sin_detector():
                self.assertIsNone(fotos.detectar_cara(Image.new('RGB', (200, 200))))

    def test_detector_disponible_avisa_si_falta_opencv_o_un_clasificador(self):
        with mock.patch.object(fotos, 'detector_disponible', self.original_detector):
            with mock.patch.dict('sys.modules', {'cv2': None}):
                self.assertFalse(fotos.detector_disponible()[0])
            with mock.patch('employees.fotos.os.path.isfile', return_value=False):
                disponible, motivo = fotos.detector_disponible()
            self.assertFalse(disponible)
            self.assertIn('haarcascade_frontalface_alt2.xml', motivo)

    def test_simular_no_escribe(self):
        texto = self.correr('--simular')
        self.assertIn('procesadas 1', texto)
        self.emp.refresh_from_db()
        self.assertFalse(self.emp.photo_thumb)

    def test_genera_las_que_faltan(self):
        with mock.patch.object(fotos, 'detectar_cara', return_value=(0.3, 0.3, 0.3, 0.3)):
            texto = self.correr()
        self.assertIn('procesadas 1 (con cara 1', texto)
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame['origen'], 'cara')
        self.assertIn('procesadas 0', self.correr())  # ya tiene miniatura

    def test_todas_respeta_las_manuales_y_forzar_implica_todas(self):
        self.correr()
        manual = {'x': 0.5, 'y': 0.5, 'lado': 0.5, 'origen': 'manual'}
        Employee.objects.filter(pk=self.emp.pk).update(photo_frame=manual)
        self.assertIn('procesadas 0', self.correr())
        self.assertIn('procesadas 0', self.correr('--todas'))
        self.emp.refresh_from_db()
        self.assertEqual(self.emp.photo_frame, manual)
        self.assertIn('procesadas 1', self.correr('--forzar'))  # sin --todas: --forzar la implica
        self.emp.refresh_from_db()
        self.assertNotEqual(self.emp.photo_frame['origen'], 'manual')
