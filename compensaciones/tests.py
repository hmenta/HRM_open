"""Pruebas de Compensaciones: fórmulas de la matriz salarial, recálculo desde un máximo (con vista previa), edición manual,
puntos de niveles, permisos y bitácora. Todos los números son inventados (el repo es público)."""
from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth.models import AnonymousUser, Group, User
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase

from core import perfiles
from puestos.models import Factor, FactorNivel

from . import calculos as c
from .context_processors import compensaciones_permisos
from .models import CambioCompensacion, GradoSalarial, ParametrosCompensacion
from .permisos import (editar_compensaciones_required, puede_editar_compensaciones, puede_ver_compensaciones,
                       ver_compensaciones_required)

D = Decimal
AMPLITUD, PROGRESION = D('0.25'), D('0.20')


def matriz(maximos=(1000, 1200, 1440)):
    """Grados 1..N (objetos simples) con la matriz ya calculada desde los máximos, como la dejaría el Excel."""
    grados = []
    for i, mx in enumerate(maximos, 1):
        v = c.valores_de_grado(mx, AMPLITUD)
        grados.append(SimpleNamespace(numero=i, **{k: c.redondear(x, '0.01') for k, x in v.items()}))
    return grados


def como_dict(cambios):
    return {(x.grado, x.campo): (x.viejo, x.nuevo) for x in cambios}


class FormulasMatrizTests(SimpleTestCase):
    def test_minimo_y_percentiles(self):
        v = c.valores_de_grado(1000, D('0.25'))
        self.assertEqual(v['minimo'], D('800'))
        self.assertEqual(v['p50'], D('900'))
        self.assertEqual(v['p25'], D('850'))
        self.assertEqual(v['p75'], D('950'))
        self.assertEqual(v['maximo'], D('1000'))

    def test_solapamiento_entre_grados(self):
        # máximo(g) / mínimo(g+1) - 1; el último no tiene siguiente.
        g = [SimpleNamespace(numero=1, minimo=D('800'), maximo=D('1000')), SimpleNamespace(numero=2, minimo=D('960'), maximo=D('1200'))]
        s = c.solapamientos(g)
        self.assertEqual(round(s[1], 6), D('0.041667'))
        self.assertIsNone(s[2])

    def test_formato_pesos(self):
        self.assertEqual(c.formato_pesos(D('1234567.49')), '$ 1.234.567')
        self.assertEqual(c.formato_pesos(D('999.50')), '$ 1.000')
        self.assertEqual(c.formato_pesos(0), '$ 0')
        self.assertEqual(c.formato_pesos(None), '')


class RecalcularMatrizTests(SimpleTestCase):
    def test_sin_cambiar_nada_no_hay_cambios(self):
        self.assertEqual(c.recalcular_matriz(matriz(), 2, D('1200'), AMPLITUD, PROGRESION), [])

    def test_subir_el_maximo_de_un_grado_del_medio_propaga_hacia_arriba_y_abajo(self):
        g = matriz((1000, 1200, 1440, 1728))
        cambios = como_dict(c.recalcular_matriz(g, 2, D('1500'), AMPLITUD, PROGRESION))
        # grado 2 = 1500; grado 3 = 1500 * 1,2 = 1800; grado 4 = 2160; grado 1 = 1500 / 1,2 = 1250
        self.assertEqual(cambios[(2, 'maximo')], (D('1200.00'), D('1500.00')))
        self.assertEqual(cambios[(3, 'maximo')][1], D('1800.00'))
        self.assertEqual(cambios[(4, 'maximo')][1], D('2160.00'))
        self.assertEqual(cambios[(1, 'maximo')][1], D('1250.00'))
        # y todos recalculan mínimo y percentiles con la amplitud: grado 2 = 1500 / 1,25 = 1200; P50 = 1350
        self.assertEqual(cambios[(2, 'minimo')][1], D('1200.00'))
        self.assertEqual(cambios[(2, 'p50')][1], D('1350.00'))
        self.assertEqual(cambios[(2, 'p25')][1], D('1275.00'))
        self.assertEqual(cambios[(2, 'p75')][1], D('1425.00'))
        self.assertEqual(len(cambios), 4 * 5)

    def test_bajar_el_maximo(self):
        g = matriz((1000, 1200, 1440))
        cambios = como_dict(c.recalcular_matriz(g, 3, D('1200'), AMPLITUD, PROGRESION))
        self.assertEqual(cambios[(3, 'maximo')][1], D('1200.00'))
        self.assertEqual(cambios[(2, 'maximo')][1], D('1000.00'))
        self.assertEqual(round(cambios[(1, 'maximo')][1], 2), D('833.33'))

    def test_cambiar_el_ultimo_grado_solo_mueve_los_de_abajo(self):
        g = matriz((1000, 1200, 1440))
        cambios = como_dict(c.recalcular_matriz(g, 1, D('2000'), AMPLITUD, PROGRESION))
        self.assertEqual(cambios[(3, 'maximo')][1], D('2880.00'))     # 2000 * 1,2 * 1,2

    def test_no_guarda_nada(self):
        g = matriz()
        antes = [(x.numero, x.maximo) for x in g]
        c.recalcular_matriz(g, 2, D('5000'), AMPLITUD, PROGRESION)
        self.assertEqual(antes, [(x.numero, x.maximo) for x in g])

    def test_cambiar_amplitud_ancla_el_grado_mas_alto(self):
        g = matriz((1000, 1200, 1440))
        cambios = como_dict(c.recalcular_desde_el_mas_alto(g, D('0.50'), PROGRESION))
        self.assertNotIn((3, 'maximo'), cambios)                      # el más alto conserva su máximo
        self.assertEqual(cambios[(3, 'minimo')][1], D('960.00'))      # 1440 / 1,5
        self.assertEqual(cambios[(3, 'p50')][1], D('1200.00'))
        self.assertEqual(c.recalcular_desde_el_mas_alto([], AMPLITUD, PROGRESION), [])

    def test_errores(self):
        with self.assertRaises(ValueError):
            c.recalcular_matriz(matriz(), 9, D('1000'), AMPLITUD, PROGRESION)
        with self.assertRaises(ValueError):
            c.recalcular_matriz(matriz(), 1, D('0'), AMPLITUD, PROGRESION)

    def test_rechaza_valores_que_no_entran_en_la_base(self):
        # Montos: Decimal(14, 2) -> hasta 999.999.999.999,99. Subir desde el grado 1 con una progresión enorme se pasa.
        with self.assertRaises(c.ValorFueraDeRango):
            c.recalcular_matriz(matriz(), 1, D('900000000000'), AMPLITUD, D('9'))
        # Redondeado a centavos daría justo el tope: también se rechaza.
        with self.assertRaises(c.ValorFueraDeRango):
            c.recalcular_matriz(matriz((1000,)), 1, D('999999999999.996'), AMPLITUD, PROGRESION)
        # Puntos de nivel: Decimal(8, 3) -> hasta 99.999,999.
        f = SimpleNamespace(codigo='x', nombre='X', ponderacion=D('9'), cantidad_niveles=5, nivel_1_puntua=False,
                            niveles=SimpleNamespace(all=lambda: []))
        with self.assertRaises(c.ValorFueraDeRango):
            c.recalcular_puntos_niveles([f], D('999999'))


class GuardadoMatrizTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('admin1', password='x' * 12)
        ParametrosCompensacion.objects.create(pk=1, amplitud=AMPLITUD, progresion=PROGRESION)
        for g in matriz((1000, 1200, 1440)):
            GradoSalarial.objects.create(numero=g.numero, puntos_min=g.numero * 100, puntos_max=g.numero * 100 + 99,
                                         minimo=g.minimo, p25=g.p25, p50=g.p50, p75=g.p75, maximo=g.maximo)

    def test_aplicar_cambios_guarda_y_deja_bitacora(self):
        grados = list(GradoSalarial.objects.all())
        cambios = c.recalcular_matriz(grados, 2, D('1500'), AMPLITUD, PROGRESION)
        n = c.aplicar_cambios_matriz(cambios, self.user, 'Prueba de recálculo')
        self.assertEqual(n, len(cambios))
        self.assertEqual(GradoSalarial.objects.get(numero=2).maximo, D('1500.00'))
        self.assertEqual(GradoSalarial.objects.get(numero=3).maximo, D('1800.00'))
        self.assertEqual(GradoSalarial.objects.get(numero=2).p50, D('1350.00'))
        log = CambioCompensacion.objects.get()
        self.assertEqual(log.usuario, self.user)
        self.assertIn('Prueba de recálculo', log.descripcion)
        self.assertIn('Grado 2 Máximo: 1200.00 -> 1500.00', log.descripcion)

    def test_aplicar_cambios_con_parametros_nuevos(self):
        grados = list(GradoSalarial.objects.all())
        cambios = c.recalcular_desde_el_mas_alto(grados, D('0.5'), PROGRESION)
        c.aplicar_cambios_matriz(cambios, self.user, 'Nueva amplitud', parametros_nuevos={'amplitud': D('0.5')})
        self.assertEqual(ParametrosCompensacion.actual().amplitud, D('0.5'))
        self.assertIn('amplitud', CambioCompensacion.objects.get().descripcion)

    def test_edicion_manual_no_propaga(self):
        antes = {g.numero: g.maximo for g in GradoSalarial.objects.all()}
        g2 = GradoSalarial.objects.get(numero=2)
        cambiados = c.guardar_grado(g2, {'maximo': D('1500'), 'p25': D('1111.114'), 'categorias': 'Otra'}, self.user)
        self.assertEqual(len(cambiados), 3)
        g2.refresh_from_db()
        self.assertEqual((g2.maximo, g2.p25, g2.categorias), (D('1500.00'), D('1111.11'), 'Otra'))
        self.assertEqual(g2.p50, D('1080.00'))                        # no se recalculó nada más
        for n in (1, 3):
            self.assertEqual(GradoSalarial.objects.get(numero=n).maximo, antes[n])
        self.assertEqual(CambioCompensacion.objects.count(), 1)
        self.assertIn('sin recalcular', CambioCompensacion.objects.get().descripcion)

    def test_edicion_sin_cambios_no_deja_bitacora(self):
        g1 = GradoSalarial.objects.get(numero=1)
        self.assertEqual(c.guardar_grado(g1, {'maximo': g1.maximo}, self.user), [])
        self.assertFalse(CambioCompensacion.objects.exists())

    def test_recalcular_y_aplicar_deja_la_matriz_coherente(self):
        # Después de aplicar, volver a recalcular con los mismos datos ya no propone cambios.
        grados = list(GradoSalarial.objects.all())
        c.aplicar_cambios_matriz(c.recalcular_matriz(grados, 1, D('2000'), AMPLITUD, PROGRESION), self.user)
        grados = list(GradoSalarial.objects.all())
        self.assertEqual(c.recalcular_matriz(grados, 1, D('2000'), AMPLITUD, PROGRESION), [])


class PuntosDeNivelesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('admin2', password='x' * 12)
        self.f = Factor.objects.create(codigo='uno', nombre='Uno', ponderacion=D('0.10'), cantidad_niveles=5)
        self.g = Factor.objects.create(codigo='dos', nombre='Dos', ponderacion=D('0.20'), cantidad_niveles=4, nivel_1_puntua=True)
        for f in (self.f, self.g):
            for n in range(1, f.cantidad_niveles + 1):
                FactorNivel.objects.create(factor=f, numero=n, puntos=D('1'))

    def test_vista_previa_no_guarda_y_aplicar_si(self):
        factores = list(Factor.objects.prefetch_related('niveles'))
        cambios = c.recalcular_puntos_niveles(factores, D('500'))
        self.assertEqual({(x.factor, x.nivel): x.nuevo for x in cambios}[('uno', 5)], D('50.000'))
        self.assertEqual({(x.factor, x.nivel): x.nuevo for x in cambios}[('uno', 1)], D('0'))
        self.assertEqual({(x.factor, x.nivel): x.nuevo for x in cambios}[('dos', 1)], D('25.000'))
        self.assertEqual(FactorNivel.objects.get(factor=self.f, numero=5).puntos, D('1'))     # todavía no se guardó
        c.aplicar_cambios_niveles(cambios, self.user)
        self.assertEqual(FactorNivel.objects.get(factor=self.f, numero=5).puntos, D('50.000'))
        self.assertEqual(FactorNivel.objects.get(factor=self.g, numero=4).puntos, D('100.000'))
        self.assertEqual(CambioCompensacion.objects.count(), 1)
        # Con todo al día ya no hay nada para cambiar.
        self.assertEqual(c.recalcular_puntos_niveles(list(Factor.objects.prefetch_related('niveles')), D('500')), [])


class PermisosCompensacionesTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()

    def vista(self, decorador):
        @decorador
        def _vista(request):
            return HttpResponse('ok')
        return _vista

    def pedir(self, decorador, usuario, metodo='get'):
        request = getattr(self.rf, metodo)('/x/')
        request.user = usuario
        return self.vista(decorador)(request)

    def test_usuario_comun_no_ve_ni_edita(self):
        u = User.objects.create_user('flor', password='x' * 12)
        self.assertFalse(puede_ver_compensaciones(u))
        self.assertFalse(puede_editar_compensaciones(u))
        for deco in (ver_compensaciones_required, editar_compensaciones_required):
            for metodo in ('get', 'post'):
                with self.assertRaises(PermissionDenied):
                    self.pedir(deco, u, metodo)

    def test_anonimo_va_al_ingreso(self):
        r = self.pedir(ver_compensaciones_required, AnonymousUser())
        self.assertEqual(r.status_code, 302)
        self.assertFalse(puede_ver_compensaciones(AnonymousUser()))

    def test_superusuario_puede_todo(self):
        u = User.objects.create_superuser('root', 'r@example.com', 'x' * 12)
        self.assertTrue(puede_ver_compensaciones(u) and puede_editar_compensaciones(u))
        self.assertEqual(self.pedir(editar_compensaciones_required, u).status_code, 200)

    def test_el_perfil_compensaciones_ve_y_edita(self):
        u = User.objects.create_user('comp', password='x' * 12)
        u.groups.add(Group.objects.get(name=perfiles.PERFIL_COMPENSACIONES))
        u = User.objects.get(pk=u.pk)
        self.assertTrue(puede_ver_compensaciones(u))
        self.assertTrue(puede_editar_compensaciones(u))

    def test_solo_ver_no_edita_y_solo_editar_tampoco_edita(self):
        from django.contrib.auth.models import Permission
        ver = Permission.objects.get(codename='ver_compensaciones')
        editar = Permission.objects.get(codename='editar_compensaciones')
        a = User.objects.create_user('a', password='x' * 12)
        a.user_permissions.add(ver)
        b = User.objects.create_user('b', password='x' * 12)
        b.user_permissions.add(editar)
        a, b = User.objects.get(pk=a.pk), User.objects.get(pk=b.pk)
        self.assertTrue(puede_ver_compensaciones(a))
        self.assertFalse(puede_editar_compensaciones(a))
        self.assertFalse(puede_editar_compensaciones(b))         # editar sin poder ver no alcanza

    def test_administracion_no_ve_compensaciones(self):
        u = User.objects.create_user('adm', password='x' * 12)
        u.groups.add(Group.objects.get(name=perfiles.PERFIL_ADMINISTRACION))
        u = User.objects.get(pk=u.pk)
        self.assertFalse(puede_ver_compensaciones(u))

    def test_context_processor(self):
        req = self.rf.get('/')
        req.user = User.objects.create_user('flor2', password='x' * 12)
        self.assertEqual(compensaciones_permisos(req), {'comp_ve': False, 'comp_edita': False})
        req.user = User.objects.create_superuser('root2', 'r2@example.com', 'x' * 12)
        self.assertEqual(compensaciones_permisos(req), {'comp_ve': True, 'comp_edita': True})
        req.user = AnonymousUser()
        self.assertEqual(compensaciones_permisos(req), {'comp_ve': False, 'comp_edita': False})
