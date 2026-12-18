"""Pruebas de las pantallas de Puestos: permisos, confidencialidad (sin permiso no sale ni un punto, grado o monto), alta/edición,
borrado con confirmación, importación con vista previa y diccionario. Todo con Excel y datos sintéticos."""
import json
import io
from pathlib import Path

from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from compensaciones.models import GradoSalarial
from employees.models import Employee

from . import tests_excel as te
from .models import Competencia, EvaluacionCompetencia, Factor, Puesto, PuestoAsignado
from .tests_base_vistas import DatosDePrueba


class PuestosVistasBase(DatosDePrueba, TestCase):
    def entrar(self, usuario):
        self.client.force_login(usuario)

    def xlsx(self, nombre='PUESTO DE PRUEBA TRES', archivo='Tres.xlsx', **kw):
        return SimpleUploadedFile(archivo, te.guardar(te.libro_descripcion(nombre=nombre, **kw)).read(),
                                  content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


class ConfidencialidadTests(PuestosVistasBase):
    """Un usuario común no ve NINGÚN dato de compensaciones dentro de Puestos."""

    def setUp(self):
        self.uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        self.puntos = self.esperado_uno()
        self.grado = GradoSalarial.objects.get(numero=3)

    def prohibidos(self):
        """Textos que no pueden aparecer sin permiso: los puntos del puesto, los montos de cualquier grado y las palabras Puntos/Grado."""
        textos = set(self.formas(self.puntos))
        for g in GradoSalarial.objects.all():
            for campo in ('minimo', 'p25', 'p50', 'p75', 'maximo'):
                valor = int(getattr(g, campo))
                textos.add(f'{valor:,}'.replace(',', '.'))
        return textos

    def assertSinConfidencial(self, html):
        for t in self.prohibidos():
            self.assertNotIn(t, html, f'«{t}» no debería verse sin permiso')
        for palabra in ('Puntos', 'puntos', 'Grado', 'grado', 'Ponderaci', 'ponderaci', '$ '):
            self.assertNotIn(palabra, html, f'«{palabra}» no debería verse sin permiso')

    def test_lista_y_detalle_sin_permiso_no_muestran_nada_confidencial(self):
        self.entrar(self.flor)
        for url in (reverse('puestos:lista'), reverse('puestos:detalle', args=[self.uno.pk]),
                    reverse('puestos:detalle', args=[Puesto.objects.get(nombre='Puesto de Prueba Dos').pk]),
                    reverse('puestos:competencias'), reverse('dashboard')):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertSinConfidencial(r.content.decode())

    def test_formulario_de_edicion_no_muestra_puntos(self):
        self.entrar(self.editor)
        for url in (reverse('puestos:editar', args=[self.uno.pk]), reverse('puestos:nuevo')):
            self.assertSinConfidencial(self.client.get(url).content.decode())

    def test_menu_sin_permiso_no_ofrece_compensaciones(self):
        self.entrar(self.flor)
        html = self.client.get(reverse('puestos:lista')).content.decode()
        self.assertIn('Puestos</a>', html)
        self.assertNotIn('/compensaciones/', html)
        self.assertNotIn('Compensaciones', html)

    def test_con_permiso_se_ven_puntos_grado_y_rango(self):
        self.entrar(self.mira)
        html = self.client.get(reverse('puestos:detalle', args=[self.uno.pk])).content.decode()
        self.assertTrue(any(t in html for t in self.formas(self.puntos)))
        self.assertIn('Grado', html)
        self.assertIn('$ ', html)
        lista = self.client.get(reverse('puestos:lista')).content.decode()
        self.assertIn('Puntos', lista)
        self.assertIn('/compensaciones/', lista)

    def test_puesto_pendiente_con_referencia_solo_se_muestra_con_permiso(self):
        pendiente = Puesto.objects.filter(estado='pendiente', puntos_referencia__isnull=False).first()
        self.assertIsNotNone(pendiente)
        ref = pendiente.puntos_referencia
        self.entrar(self.flor)
        self.assertSinConfidencial(self.client.get(reverse('puestos:detalle', args=[pendiente.pk])).content.decode())
        self.entrar(self.mira)
        self.assertIn('referencia', self.client.get(reverse('puestos:lista') + '?estado=pendiente').content.decode())
        self.assertTrue(any(t in self.client.get(reverse('puestos:detalle', args=[pendiente.pk])).content.decode()
                            for t in self.formas(ref, 0) | self.formas(ref, 1)))


class ListaTests(PuestosVistasBase):
    def test_lista_con_compensaciones_no_consulta_por_puesto(self):
        self.entrar(self.admin)
        self.client.get(reverse('puestos:lista'))                  # la primera visita carga sesión y permisos una sola vez
        for i in range(6):
            Puesto.objects.create(nombre=f'Pendiente {i}', estado=Puesto.Estado.PENDIENTE)
        with CaptureQueriesContext(connection) as con:
            self.client.get(reverse('puestos:lista'))
        poco = len(con.captured_queries)
        for i in range(6, 20):
            Puesto.objects.create(nombre=f'Pendiente {i}', estado=Puesto.Estado.PENDIENTE)
        with CaptureQueriesContext(connection) as con:
            self.client.get(reverse('puestos:lista'))
        self.assertEqual(len(con.captured_queries), poco)          # la cantidad de consultas no crece con los puestos

    def test_sin_sesion_va_al_ingreso(self):
        r = self.client.get(reverse('puestos:lista'))
        self.assertEqual(r.status_code, 302)
        self.assertIn('login', r['Location'])

    def test_contadores_y_filtros(self):
        self.entrar(self.flor)
        html = self.client.get(reverse('puestos:lista')).content.decode()
        self.assertIn('2</b> descriptos', html)
        self.assertIn('pendientes de descripción', html)
        self.assertIn('valuación incompleta', html)
        r = self.client.get(reverse('puestos:lista'), {'estado': 'incompleta'})
        self.assertContains(r, 'Puesto de Prueba Dos')
        self.assertNotContains(r, 'Puesto de Prueba Uno')
        r = self.client.get(reverse('puestos:lista'), {'estado': 'pendiente'})
        self.assertNotContains(r, 'Puesto de Prueba Uno')
        r = self.client.get(reverse('puestos:lista'), {'q': 'prueba uno'})
        self.assertContains(r, 'Puesto de Prueba Uno')
        self.assertNotContains(r, 'Puesto de Prueba Dos')
        r = self.client.get(reverse('puestos:lista'), {'area': 'Área de Prueba'})
        self.assertEqual(r.status_code, 200)

    def test_cuenta_los_colaboradores_asignados(self):
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        PuestoAsignado.objects.create(employee=Employee.objects.create(first_name='Ana', last_name='Prueba'), puesto=uno)
        self.entrar(self.flor)
        html = self.client.get(reverse('puestos:detalle', args=[uno.pk])).content.decode()
        self.assertIn('Prueba, Ana', html)

    def test_paginar_conserva_una_busqueda_con_signos(self):
        # La búsqueda viaja codificada en los enlaces del paginador («&» no corta el parámetro).
        Puesto.objects.bulk_create([Puesto(nombre=f'Ventas & Logística {i:02d}') for i in range(55)])
        self.entrar(self.flor)
        r = self.client.get(reverse('puestos:lista'), {'q': 'Ventas & Log'})
        self.assertContains(r, '?q=Ventas+%26+Log&amp;p=2')
        self.assertEqual(self.client.get(reverse('puestos:lista'), {'q': 'Ventas & Log', 'p': 2}).context['page'].paginator.count, 55)

    def test_botones_de_alta_solo_con_permiso(self):
        self.entrar(self.flor)
        self.assertNotContains(self.client.get(reverse('puestos:lista')), reverse('puestos:nuevo'))
        self.entrar(self.editor)
        self.assertContains(self.client.get(reverse('puestos:lista')), reverse('puestos:nuevo'))


class PermisosEscrituraTests(PuestosVistasBase):
    def setUp(self):
        self.uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')

    def urls(self):
        return [reverse('puestos:nuevo'), reverse('puestos:editar', args=[self.uno.pk]), reverse('puestos:borrar', args=[self.uno.pk]),
                reverse('puestos:importar'), reverse('puestos:competencia_editar', args=[Competencia.objects.first().pk])]

    def test_usuario_comun_recibe_403_en_get_y_post(self):
        self.entrar(self.flor)
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 403, url)
            self.assertEqual(self.client.post(url, {}).status_code, 403, url)
        self.assertTrue(Puesto.objects.filter(pk=self.uno.pk).exists())

    def test_sin_sesion_redirige_al_ingreso(self):
        for url in self.urls():
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn('login', r['Location'])

    def test_ver_compensaciones_no_da_permiso_de_edicion_de_puestos(self):
        self.entrar(self.mira)
        self.assertEqual(self.client.get(reverse('puestos:editar', args=[self.uno.pk])).status_code, 403)


class AltaEdicionTests(PuestosVistasBase):
    def datos(self, form_html_response, **cambios):
        """Los datos mínimos para guardar un puesto nuevo."""
        datos = {'nombre': 'Puesto Nuevo de Prueba', 'area': 'Área de Prueba', 'estado': 'vigente', 'funciones': 'Hacer algo\n\nHacer otra cosa'}
        datos.update(cambios)
        return datos

    def test_alta_con_funciones_nivel_y_competencias(self):
        self.entrar(self.editor)
        edu = Factor.objects.get(codigo='educacion')
        nivel = edu.niveles.get(numero=3)
        calidad = Competencia.objects.filter(grupo='calidad').first()
        blanda = Competencia.objects.exclude(grupo='calidad').first()
        r = self.client.post(reverse('puestos:nuevo'), self.datos(None, nivel_educacion=str(nivel.pk), espec_educacion='Ingeniería',
                                                                  blanda_1=str(blanda.pk), blanda_nivel_1='4', **{f'calidad_{calidad.pk}': '2'}))
        puesto = Puesto.objects.get(nombre='Puesto Nuevo de Prueba')
        self.assertRedirects(r, reverse('puestos:detalle', args=[puesto.pk]))
        self.assertEqual([f.texto for f in puesto.funciones.all()], ['Hacer algo', 'Hacer otra cosa'])
        pf = puesto.factores.get(factor=edu)
        self.assertEqual((pf.nivel_id, pf.especificacion), (nivel.pk, 'Ingeniería'))
        self.assertEqual(puesto.factores.filter(nivel__isnull=True).count(), Factor.objects.filter(es_competencias=False).count() - 1)
        self.assertEqual(sorted(pc.nivel_requerido for pc in puesto.competencias.all()), [2, 4])

    def test_edicion_cambia_el_nivel_y_reemplaza_funciones(self):
        self.entrar(self.editor)
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        idioma = Factor.objects.get(codigo='idioma')
        form = self.client.get(reverse('puestos:editar', args=[uno.pk])).context['form']
        datos = {k: ('' if v is None else v) for k, v in form.initial.items()}
        datos.update({n: f.initial or '' for n, f in form.fields.items()})
        datos.update(nombre=uno.nombre, estado='vigente', funciones='Única función', **{'nivel_idioma': str(idioma.niveles.get(numero=4).pk)})
        r = self.client.post(reverse('puestos:editar', args=[uno.pk]), datos)
        self.assertEqual(r.status_code, 302, getattr(r, 'context', None) and r.context['form'].errors)
        self.assertEqual(list(uno.funciones.values_list('texto', flat=True)), ['Única función'])
        self.assertEqual(uno.factores.get(factor=idioma).nivel.numero, 4)

    def test_validaciones(self):
        self.entrar(self.editor)
        blanda = Competencia.objects.exclude(grupo='calidad').first()
        # nombre repetido (sin importar mayúsculas ni tildes)
        r = self.client.post(reverse('puestos:nuevo'), self.datos(None, nombre='PUESTO DE PRUEBA UNO'))
        self.assertEqual(r.status_code, 200)
        self.assertIn('nombre', r.context['form'].errors)
        # competencia sin nivel, nivel sin competencia, competencia repetida
        r = self.client.post(reverse('puestos:nuevo'), self.datos(None, blanda_1=str(blanda.pk), blanda_2=str(blanda.pk), blanda_nivel_2='3',
                                                                  blanda_nivel_3='2'))
        errores = r.context['form'].errors
        self.assertIn('blanda_nivel_1', errores)
        self.assertIn('blanda_2', errores)
        self.assertIn('blanda_3', errores)
        # un nivel de OTRO factor
        otro = Factor.objects.get(codigo='idioma').niveles.first()
        r = self.client.post(reverse('puestos:nuevo'), self.datos(None, nivel_educacion=str(otro.pk)))
        self.assertIn('nivel_educacion', r.context['form'].errors)
        self.assertFalse(Puesto.objects.filter(nombre='Puesto Nuevo de Prueba').exists())


class BorradoTests(PuestosVistasBase):
    def test_confirmacion_muestra_cantidades_y_borra_solo_por_post(self):
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        emp = Employee.objects.create(first_name='Ana', last_name='Prueba')
        PuestoAsignado.objects.create(employee=emp, puesto=uno)
        EvaluacionCompetencia.objects.create(employee=emp, puesto=uno, factor=Factor.objects.first(), estado='cumple')
        self.entrar(self.editor)
        html = self.client.get(reverse('puestos:borrar', args=[uno.pk])).content.decode()
        self.assertIn('<b>1 legajo</b>', html)
        self.assertIn('<b>1 evaluación</b>', html)
        self.assertTrue(Puesto.objects.filter(pk=uno.pk).exists())        # el GET no borra
        r = self.client.post(reverse('puestos:borrar', args=[uno.pk]))
        self.assertRedirects(r, reverse('puestos:lista'))
        self.assertFalse(Puesto.objects.filter(pk=uno.pk).exists())
        self.assertFalse(PuestoAsignado.objects.filter(employee=emp).exists())


class ImportarTests(PuestosVistasBase):
    def setUp(self):
        self.entrar(self.editor)
        self.url = reverse('puestos:importar')

    def test_solo_agregar_no_alcanza_para_pisar_un_puesto_existente(self):
        solo_alta = User.objects.create_user('solo_alta', password=self.CLAVE)
        solo_alta.user_permissions.add(Permission.objects.get(content_type__app_label='puestos', codename='add_puesto'))
        self.entrar(solo_alta)
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx('PUESTO DE PRUEBA UNO', 'Uno.xlsx')]})
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        antes = uno.actualizado
        r = self.client.post(self.url, {'accion': 'confirmar', 'token': r.context['token']}, follow=True)
        self.assertContains(r, 'no tenés permiso para modificar puestos')
        uno.refresh_from_db()
        self.assertEqual(uno.actualizado, antes)

    def test_vista_previa_vencida_se_descarta(self):
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx()]})
        token = r.context['token']
        sesion = self.client.session
        sesion['puestos_importacion']['creado'] -= 3 * 3600
        sesion.save()
        r = self.client.post(self.url, {'accion': 'confirmar', 'token': token})
        self.assertRedirects(r, self.url)
        self.assertNotIn('puestos_importacion', self.client.session)
        self.assertFalse(Puesto.objects.filter(nombre='Puesto de Prueba Tres').exists())

    def test_vista_previa_y_confirmacion_sin_volver_a_subir(self):
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx(), self.xlsx('PUESTO DE PRUEBA UNO', 'Uno.xlsx')]})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('Se crea', html)
        self.assertIn('Se actualiza', html)
        self.assertFalse(Puesto.objects.filter(nombre='Puesto de Prueba Tres').exists())      # la vista previa no guarda
        token = r.context['token']
        guardado = self.client.session['puestos_importacion']                                 # lo leído, como JSON en la sesión
        self.assertEqual(guardado['token'], token)
        self.assertNotIn('PK\x03\x04', json.dumps(guardado))                                 # nunca el archivo
        r = self.client.post(self.url, {'accion': 'confirmar', 'token': token})
        self.assertRedirects(r, reverse('puestos:lista'))
        self.assertTrue(Puesto.objects.filter(nombre='Puesto de Prueba Tres', estado='vigente').exists())
        self.assertEqual(Puesto.objects.filter(nombre='Puesto de Prueba Uno').count(), 1)     # no duplica
        self.assertNotIn('puestos_importacion', self.client.session)                          # se descarta al confirmar
        r = self.client.post(self.url, {'accion': 'confirmar', 'token': token})                # no se puede confirmar dos veces
        self.assertRedirects(r, self.url)

    def test_cancelar_borra_el_temporal(self):
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx()]})
        token = r.context['token']
        self.client.post(self.url, {'accion': 'cancelar', 'token': token})
        r = self.client.post(self.url, {'accion': 'confirmar', 'token': token})
        self.assertRedirects(r, self.url)
        self.assertFalse(Puesto.objects.filter(nombre='Puesto de Prueba Tres').exists())

    def test_token_ajeno_o_invalido_no_se_acepta(self):
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx()]})
        token = r.context['token']
        self.client.force_login(self.admin)                       # otro usuario con otra sesión
        for malo in (token, '../../etc/passwd', 'x' * 32, ''):
            self.assertRedirects(self.client.post(self.url, {'accion': 'confirmar', 'token': malo}), self.url)
        self.assertFalse(Puesto.objects.filter(nombre='Puesto de Prueba Tres').exists())

    def test_valida_extension_tamano_y_contenido(self):
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [SimpleUploadedFile('malo.csv', b'a,b')]})
        self.assertContains(r, 'tiene que ser un archivo .xlsx')
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [SimpleUploadedFile('grande.xlsx', b'0' * (5 * 1024 * 1024 + 1))]})
        self.assertContains(r, 'pesa más de 5 MB')
        r = self.client.post(self.url, {'accion': 'previa', 'archivos': [SimpleUploadedFile('roto.xlsx', b'no soy un excel')]})
        self.assertContains(r, 'roto.xlsx')
        r = self.client.post(self.url, {'accion': 'previa'})
        self.assertContains(r, 'Elegí al menos una planilla')

    def test_no_guarda_el_archivo_en_media(self):
        from django.conf import settings
        antes = set(Path(settings.MEDIA_ROOT).rglob('*')) if Path(settings.MEDIA_ROOT).exists() else set()
        self.client.post(self.url, {'accion': 'previa', 'archivos': [self.xlsx()]})
        despues = set(Path(settings.MEDIA_ROOT).rglob('*')) if Path(settings.MEDIA_ROOT).exists() else set()
        self.assertEqual(antes, despues)

    def test_sin_modelo_cargado_avisa(self):
        Factor.objects.all().delete()
        self.assertContains(self.client.get(self.url), 'importar_puestos')


class DiccionarioTests(PuestosVistasBase):
    def test_todos_ven_las_definiciones(self):
        self.entrar(self.flor)
        r = self.client.get(reverse('puestos:competencias'))
        self.assertContains(r, 'Definición de Alfa Uno.')
        self.assertContains(r, 'Calidad / Medio ambiente')
        self.assertNotContains(r, 'competencia_editar')

    def test_editar_con_permiso_y_sin_duplicar_nombre(self):
        self.entrar(self.editor)
        c = Competencia.objects.get(nombre='Alfa Uno')
        url = reverse('puestos:competencia_editar', args=[c.pk])
        r = self.client.post(url, {'nombre': 'Alfa Uno Nuevo', 'grupo': 'todos', 'orden': 1, 'definicion': 'Otra definición'})
        self.assertRedirects(r, reverse('puestos:competencias'))
        c.refresh_from_db()
        self.assertEqual((c.nombre, c.definicion), ('Alfa Uno Nuevo', 'Otra definición'))
        r = self.client.post(url, {'nombre': 'BETA  dos', 'grupo': 'todos', 'orden': 1, 'definicion': ''})
        self.assertEqual(r.status_code, 200)
        self.assertIn('nombre', r.context['form'].errors)
