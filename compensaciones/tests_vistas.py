"""Pruebas de las pantallas de Compensaciones: permisos (403 sin permiso en TODAS las URLs, GET y POST), que ningún GET guarde o
recalcule, edición manual, recalcular con vista previa + confirmación, formato argentino y bitácora. Datos sintéticos."""
from decimal import Decimal

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from puestos.models import Factor
from puestos.tests_base_vistas import DatosDePrueba

from .forms import formato_ar, parsear_numero
from .models import CambioCompensacion, GradoSalarial, ParametrosCompensacion

D = Decimal


class FormatoNumeroTests(SimpleTestCase):
    def test_acepta_formato_argentino_y_con_punto_decimal(self):
        casos = {'1.234.567,89': '1234567.89', '1234567.89': '1234567.89', '1234567,89': '1234567.89', '$ 1.500': '1500',
                 '1500': '1500', '0,5': '0.5', '12,5 %': '12.5', '1.234': '1234', '12.5': '12.5'}
        for texto, esperado in casos.items():
            self.assertEqual(parsear_numero(texto), D(esperado), texto)

    def test_rechaza_lo_que_no_es_un_numero(self):
        for texto in ('', 'abc', '1,2,3', 'NaN', 'inf', '--5'):
            with self.assertRaises(ValueError, msg=texto):
                parsear_numero(texto)

    def test_formato_para_mostrar(self):
        self.assertEqual(formato_ar(D('1234567.8')), '1.234.567,80')
        self.assertEqual(formato_ar(D('0.5')), '0,50')
        self.assertEqual(formato_ar(None), '')


class CompBase(DatosDePrueba, TestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.g1, self.g2, self.g3 = (GradoSalarial.objects.get(numero=n) for n in (1, 2, 3))
        self.n0 = CambioCompensacion.objects.count()          # la importación ya dejó filas en la bitácora

    def snapshot(self):
        return {g.numero: (g.minimo, g.p25, g.p50, g.p75, g.maximo) for g in GradoSalarial.objects.all()}

    def datos_grado(self, g, **cambios):
        datos = {'puntos_min': str(g.puntos_min), 'puntos_max': str(g.puntos_max), 'categorias': g.categorias,
                 'flujo_carrera': g.flujo_carrera, 'minimo': str(g.minimo), 'p25': str(g.p25), 'p50': str(g.p50), 'p75': str(g.p75),
                 'maximo': str(g.maximo)}
        datos.update(cambios)
        return datos


class PermisosTests(CompBase):
    def urls(self):
        return [reverse('compensaciones:inicio'), reverse('compensaciones:factores'), reverse('compensaciones:ranking'),
                reverse('compensaciones:bitacora'), reverse('compensaciones:grado_editar', args=[1]),
                reverse('compensaciones:parametros_editar'), reverse('compensaciones:factores_editar')]

    def test_sin_sesion_va_al_ingreso(self):
        self.client.logout()
        for url in self.urls():
            for r in (self.client.get(url), self.client.post(url, {})):
                self.assertEqual(r.status_code, 302, url)
                self.assertIn('login', r['Location'])

    def test_usuario_comun_recibe_403_en_get_y_post(self):
        self.client.force_login(self.flor)
        antes = (self.snapshot(), CambioCompensacion.objects.count())
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 403, url)
            self.assertEqual(self.client.post(url, {'accion': 'guardar', 'maximo': '1'}).status_code, 403, url)
        self.assertEqual(antes, (self.snapshot(), CambioCompensacion.objects.count()))

    def test_el_editor_de_puestos_tampoco_entra(self):
        self.client.force_login(self.editor)
        for url in self.urls():
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_quien_solo_ve_no_puede_editar_y_no_ve_los_botones(self):
        self.client.force_login(self.mira)
        for url in self.urls()[:4]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        html = self.client.get(reverse('compensaciones:inicio')).content.decode()
        self.assertNotIn('grado_editar', html)
        self.assertNotIn('/grado/', html)
        for url in self.urls()[4:]:
            self.assertEqual(self.client.get(url).status_code, 403, url)
            self.assertEqual(self.client.post(url, {'accion': 'guardar'}).status_code, 403, url)

    def test_ver_sin_editar_tiene_que_poder_ver_para_editar(self):
        from django.contrib.auth.models import Permission, User
        solo_editar = User.objects.create_user('soloedita', password=self.CLAVE)
        solo_editar.user_permissions.add(Permission.objects.get(codename='editar_compensaciones'))
        self.client.force_login(solo_editar)
        self.assertEqual(self.client.get(reverse('compensaciones:grado_editar', args=[1])).status_code, 403)


class PantallasTests(CompBase):
    def test_matriz_muestra_parametros_y_montos_en_pesos(self):
        r = self.client.get(reverse('compensaciones:inicio'))
        self.assertContains(r, '25,00 %')            # amplitud sintética
        self.assertContains(r, '20,00 %')            # progresión sintética
        self.assertContains(r, '$ 1.728')            # máximo del grado 3 sintético
        self.assertContains(r, 'Solapamiento')
        self.assertContains(r, 'aria-current="page"')

    def test_factores_avisa_si_no_suman_100(self):
        r = self.client.get(reverse('compensaciones:factores'))
        self.assertNotContains(r, 'no 100 %')
        f = Factor.objects.get(codigo='idioma')
        f.ponderacion = D('0.2')
        f.save()
        self.assertContains(self.client.get(reverse('compensaciones:factores')), 'no 100 %')

    def test_ranking_ordena_por_puntos_y_marca_referencias(self):
        r = self.client.get(reverse('compensaciones:ranking'))
        html = r.content.decode()
        self.assertIn('referencia', html)
        self.assertIn('Puesto de Prueba Uno', html)
        puntos = [f['puntos'] for f in r.context['filas']]
        con = [p for p in puntos if p is not None]
        self.assertEqual(con, sorted(con, reverse=True))
        self.assertEqual(puntos[:len(con)], con)            # los que no tienen puntos van al final


class EdicionGradoTests(CompBase):
    def url(self, n=2):
        return reverse('compensaciones:grado_editar', args=[n])

    def test_get_no_cambia_nada(self):
        antes = (self.snapshot(), CambioCompensacion.objects.count())
        r = self.client.get(self.url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Guardar sin recalcular')
        self.assertContains(r, 'value="1.440,00"')                          # el formulario arranca con los valores actuales
        self.assertEqual(antes, (self.snapshot(), CambioCompensacion.objects.count()))

    def test_guardar_sin_recalcular_toca_solo_lo_escrito(self):
        antes = self.snapshot()
        r = self.client.post(self.url(), dict(self.datos_grado(self.g2, p50='1.234,56', categorias='Nueva categoría'), accion='guardar'))
        self.assertRedirects(r, reverse('compensaciones:inicio'))
        despues = self.snapshot()
        self.assertEqual(despues[1], antes[1])
        self.assertEqual(despues[3], antes[3])
        self.g2.refresh_from_db()
        self.assertEqual((self.g2.p50, self.g2.categorias, self.g2.maximo), (D('1234.56'), 'Nueva categoría', antes[2][4]))
        self.assertEqual(CambioCompensacion.objects.count(), self.n0 + 1)
        self.assertIn('Edición manual del grado 2', CambioCompensacion.objects.first().descripcion)

    def test_acepta_monto_con_punto_decimal(self):
        nuevo = self.g2.p25 + D('0.89')                                     # «1234.89»: punto como separador decimal
        self.client.post(self.url(), dict(self.datos_grado(self.g2, p25=f'{nuevo:.2f}'), accion='guardar'))
        self.g2.refresh_from_db()
        self.assertEqual(self.g2.p25, nuevo)

    def test_guardar_tal_cual_exige_montos_en_orden(self):
        antes = self.snapshot()
        r = self.client.post(self.url(), dict(self.datos_grado(self.g2, p25=str(self.g2.p75 + 1)), accion='guardar'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'No puede ser menor que el percentil 25')
        self.assertEqual(self.snapshot(), antes)

    def test_recalcular_no_exige_orden_de_los_percentiles_escritos(self):
        r = self.client.post(self.url(), dict(self.datos_grado(self.g2, p25=str(self.g2.p75 + 1)), accion='recalcular'))
        self.assertContains(r, 'Confirmar y guardar')

    def test_recalcular_muestra_vista_previa_sin_guardar(self):
        antes = (self.snapshot(), CambioCompensacion.objects.count())
        r = self.client.post(self.url(), dict(self.datos_grado(self.g2, maximo='1.600,00'), accion='recalcular'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'vista previa')
        self.assertContains(r, 'Confirmar y guardar')
        self.assertContains(r, '$ 1.600')                                  # el valor nuevo
        self.assertContains(r, '$ 1.440')                                  # el viejo
        self.assertEqual(antes, (self.snapshot(), CambioCompensacion.objects.count()))   # no se guardó nada
        self.assertContains(r, 'name="maximo" value="1.600,00"')           # reenvía lo escrito para confirmar

    def test_confirmar_recalcula_hacia_arriba_y_hacia_abajo(self):
        datos = dict(self.datos_grado(self.g2, maximo='1600'), accion='confirmar')
        r = self.client.post(self.url(), datos)
        self.assertRedirects(r, reverse('compensaciones:inicio'))
        g1, g2, g3 = (GradoSalarial.objects.get(numero=n) for n in (1, 2, 3))
        self.assertEqual(g2.maximo, D('1600.00'))
        self.assertEqual(g2.minimo, D('1280.00'))                          # 1600 / 1,25
        self.assertEqual(g3.maximo, D('1920.00'))                          # 1600 * 1,20
        self.assertEqual(g1.maximo, D('1333.33'))                          # 1600 / 1,20
        self.assertEqual(CambioCompensacion.objects.count(), self.n0 + 1)

    def test_confirmar_recalcula_en_el_servidor_aunque_el_post_traiga_otros_valores(self):
        # El mínimo escrito a mano se descarta: manda la fórmula.
        self.client.post(self.url(), dict(self.datos_grado(self.g2, maximo='1600', minimo='1'), accion='confirmar'))
        self.assertEqual(GradoSalarial.objects.get(numero=2).minimo, D('1280.00'))

    def test_datos_invalidos_vuelven_al_formulario(self):
        antes = self.snapshot()
        for malo in ({'maximo': 'abc'}, {'maximo': '0'}, {'puntos_max': '1', 'puntos_min': '5'}, {'p25': '-4'}):
            r = self.client.post(self.url(), dict(self.datos_grado(self.g2, **malo), accion='guardar'))
            self.assertEqual(r.status_code, 200, malo)
            self.assertTrue(r.context['form'].errors, malo)
        self.assertEqual(antes, self.snapshot())

    def test_grado_inexistente_da_404(self):
        self.assertEqual(self.client.get(self.url(99)).status_code, 404)

    def test_recalculo_que_no_entra_en_la_base_avisa_en_el_formulario(self):
        # Antes daba 500 (decimal.InvalidOperation al guardar): el grado 3 quedaba por encima del tope de la columna.
        antes = self.snapshot()
        for accion in ('recalcular', 'confirmar'):
            r = self.client.post(self.url(1), dict(self.datos_grado(self.g1, maximo='999.999.999.999'), accion=accion))
            self.assertEqual(r.status_code, 200, accion)
            self.assertIn('maximo', r.context['form'].errors)
        self.assertEqual(antes, self.snapshot())


class EdicionParametrosTests(CompBase):
    url = property(lambda self: reverse('compensaciones:parametros_editar'))

    def test_guardar_sin_recalcular_no_toca_los_grados(self):
        antes = self.snapshot()
        r = self.client.post(self.url, {'amplitud': '30', 'progresion': '22,5', 'vigencia': '2026-06-01', 'accion': 'guardar'})
        self.assertRedirects(r, reverse('compensaciones:inicio'))
        p = ParametrosCompensacion.actual()
        self.assertEqual((p.amplitud, p.progresion), (D('0.3'), D('0.225')))
        self.assertEqual(antes, self.snapshot())
        self.assertEqual(CambioCompensacion.objects.count(), self.n0 + 1)

    def test_recalcular_ancla_el_grado_mas_alto_y_pide_confirmacion(self):
        antes = (self.snapshot(), CambioCompensacion.objects.count())
        datos = {'amplitud': '50', 'progresion': '10', 'vigencia': '', 'accion': 'recalcular'}
        r = self.client.post(self.url, datos)
        self.assertContains(r, 'Confirmar y guardar')
        self.assertEqual(antes, (self.snapshot(), CambioCompensacion.objects.count()))
        self.assertEqual(ParametrosCompensacion.actual().amplitud, D('0.25'))
        self.client.post(self.url, dict(datos, accion='confirmar'))
        g3, g2 = GradoSalarial.objects.get(numero=3), GradoSalarial.objects.get(numero=2)
        self.assertEqual(g3.maximo, D('1728.00'))                          # el más alto no se mueve
        self.assertEqual(g3.minimo, D('1152.00'))                          # 1728 / 1,5
        self.assertEqual(g2.maximo, D('1570.91'))                          # 1728 / 1,1
        self.assertEqual(ParametrosCompensacion.actual().progresion, D('0.1'))

    def test_recalcular_sin_maximo_en_el_grado_mas_alto_avisa_y_no_da_500(self):
        GradoSalarial.objects.filter(numero=3).update(maximo=0)          # p. ej. una matriz importada con esa celda vacía o en cero
        antes = self.snapshot()
        for accion in ('recalcular', 'confirmar'):
            r = self.client.post(self.url, {'amplitud': '50', 'progresion': '10', 'vigencia': '', 'accion': accion})
            self.assertEqual(r.status_code, 200)
            self.assertIn('progresion', r.context['form'].errors)
        self.assertEqual(antes, self.snapshot())
        self.assertEqual(ParametrosCompensacion.actual().amplitud, D('0.25'))

    def test_valida_porcentajes(self):
        r = self.client.post(self.url, {'amplitud': 'x', 'progresion': '-1', 'accion': 'guardar'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(r.context['form'].errors), {'amplitud', 'progresion'})


class EdicionFactoresTests(CompBase):
    url = property(lambda self: reverse('compensaciones:factores_editar'))

    def datos(self, **cambios):
        r = self.client.get(self.url)
        datos = {}
        for nombre, campo in r.context['form'].fields.items():
            valor = r.context['form'].initial.get(nombre)
            datos[nombre] = campo.prepare_value(valor)
        datos.update(cambios)
        return datos

    def test_get_muestra_el_formulario_sin_guardar(self):
        n = CambioCompensacion.objects.count()
        r = self.client.get(self.url)
        self.assertContains(r, 'Guardar tal cual')
        self.assertEqual(CambioCompensacion.objects.count(), n)

    def test_guardar_tal_cual_no_recalcula_el_resto(self):
        nivel = Factor.objects.get(codigo='idioma').niveles.get(numero=2)
        otro = Factor.objects.get(codigo='educacion').niveles.get(numero=2)
        puntos_otro = otro.puntos
        r = self.client.post(self.url, dict(self.datos(pts_idioma_2='99,5'), accion='guardar'))
        self.assertRedirects(r, reverse('compensaciones:factores'))
        nivel.refresh_from_db()
        otro.refresh_from_db()
        self.assertEqual(nivel.puntos, D('99.5'))
        self.assertEqual(otro.puntos, puntos_otro)
        self.assertEqual(CambioCompensacion.objects.count(), self.n0 + 1)

    def test_recalcular_vista_previa_y_confirmar(self):
        nivel = Factor.objects.get(codigo='idioma').niveles.get(numero=3)
        viejo = nivel.puntos
        datos = self.datos(pond_idioma='10')                              # la ponderación pasa de 5 % a 10 %
        r = self.client.post(self.url, dict(datos, accion='recalcular'))
        self.assertContains(r, 'Confirmar y guardar')
        self.assertContains(r, 'suman 105')                               # aviso: ya no suman 100 %
        nivel.refresh_from_db()
        self.assertEqual(nivel.puntos, viejo)                             # la vista previa no guarda
        self.assertEqual(Factor.objects.get(codigo='idioma').ponderacion, D('0.05'))
        self.client.post(self.url, dict(datos, accion='confirmar'))
        nivel.refresh_from_db()
        self.assertEqual(Factor.objects.get(codigo='idioma').ponderacion, D('0.10'))
        self.assertEqual(nivel.puntos, D('30.000'))                       # 500 * 0,10 / 5 * 3
        self.assertGreaterEqual(CambioCompensacion.objects.count(), self.n0 + 2)

    def test_recalculo_que_no_entra_en_la_base_avisa_sin_guardar(self):
        # Ponderaciones y puntos totales válidos por separado, pero el nivel 5 daría más de 99.999,999 puntos (antes: 500).
        n = CambioCompensacion.objects.count()
        pond = {f'pond_{f.codigo}': '900' for f in Factor.objects.all()}
        for accion in ('recalcular', 'confirmar'):
            r = self.client.post(self.url, dict(self.datos(puntos_totales='999.999', **pond), accion=accion))
            self.assertEqual(r.status_code, 200, accion)
            self.assertTrue(r.context['form'].non_field_errors(), accion)
        self.assertEqual(Factor.objects.get(codigo='idioma').ponderacion, D('0.05'))
        self.assertEqual(CambioCompensacion.objects.count(), n)

    def test_valida_numeros(self):
        r = self.client.post(self.url, dict(self.datos(pts_idioma_2='mucho'), accion='guardar'))
        self.assertEqual(r.status_code, 200)
        self.assertIn('pts_idioma_2', r.context['form'].errors)


class BitacoraTests(CompBase):
    def test_lista_los_cambios(self):
        self.client.post(reverse('compensaciones:grado_editar', args=[2]),
                         dict(self.datos_grado(self.g2, p50=str(self.g2.p50 + 1)), accion='guardar'))
        r = self.client.get(reverse('compensaciones:bitacora'))
        self.assertContains(r, 'Edición manual del grado 2')
        self.assertContains(r, 'admin')
