"""Pruebas de la sección «Competencias» del legajo. Todo con datos inventados (el repo es público: nada de la empresa va acá)."""
import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from compensaciones.models import GradoSalarial
from employees.models import Employee

from .models import (Competencia, EvaluacionCompetencia, Factor, FactorNivel, Puesto, PuestoAsignado, PuestoCompetencia,
                     PuestoFactor)

User = get_user_model()
PUNTOS_SECRETOS = '777.123'      # número inventado: no tiene que aparecer nunca para un usuario común


class LegajoCompetenciasTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.comun = User.objects.create_user('comun', password='x-no-se-usa-1')       # como Flor: sin permisos
        cls.admin = User.objects.create_superuser('jefe', password='x-no-se-usa-2')
        cls.emp = Employee.objects.create(first_name='Luz', last_name='Ejemplo', position='Analista Ficticio')
        cls.f1 = Factor.objects.create(codigo='educacion', nombre='Educación', orden=1, ponderacion=Decimal('0.1'))
        cls.f2 = Factor.objects.create(codigo='idioma', nombre='Idioma', orden=2, ponderacion=Decimal('0.1'))
        cls.fb = Factor.objects.create(codigo='blandas', nombre='Blandas', orden=3, es_competencias=True)
        cls.n1 = FactorNivel.objects.create(factor=cls.f1, numero=3, descripcion='Terciario completo inventado.', puntos=Decimal(PUNTOS_SECRETOS))
        cls.n2 = FactorNivel.objects.create(factor=cls.f2, numero=1, descripcion='No requiere idioma.', puntos=Decimal('0'))
        cls.c1 = Competencia.objects.create(nombre='Orden Inventado', definicion='Definición de prueba.', grupo='todos')
        cls.c2 = Competencia.objects.create(nombre='Control Ficticio', grupo='calidad')
        cls.puesto = Puesto.objects.create(nombre='Analista Ficticio', area='Área Z')
        PuestoFactor.objects.create(puesto=cls.puesto, factor=cls.f1, nivel=cls.n1, especificacion='Carrera inventada')
        PuestoFactor.objects.create(puesto=cls.puesto, factor=cls.f2, nivel=cls.n2)
        PuestoFactor.objects.create(puesto=cls.puesto, factor=cls.fb)
        PuestoCompetencia.objects.create(puesto=cls.puesto, competencia=cls.c1, nivel_requerido=4)
        PuestoCompetencia.objects.create(puesto=cls.puesto, competencia=cls.c2, nivel_requerido=2)
        cls.otro = Puesto.objects.create(nombre='Otro Puesto')
        cls.pendiente = Puesto.objects.create(nombre='Puesto Pendiente', estado='pendiente')
        cls.url = reverse('employee_section', args=[cls.emp.pk, 'competencias'])
        cls.post = reverse('employee_competencias_guardar', args=[cls.emp.pk])

    def setUp(self):
        self.client.force_login(self.comun)

    def _asignar(self, puesto=None):
        return PuestoAsignado.objects.create(employee=self.emp, puesto=puesto or self.puesto)

    def test_requiere_sesion(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.post(self.post, {'accion': 'asignar', 'puesto': self.puesto.pk}).status_code, 302)
        self.assertFalse(PuestoAsignado.objects.exists())

    def test_sin_post_por_get(self):
        self.assertEqual(self.client.get(self.post).status_code, 405)

    def test_sin_puesto_sugiere_el_que_coincide(self):
        r = self.client.get(self.url)
        self.assertContains(r, 'Asignar puesto')
        self.assertContains(r, f'<option value="{self.puesto.pk}" selected>')

    def test_usuario_comun_asigna_puesto_y_ve_la_tabla(self):
        r = self.client.post(self.post, {'accion': 'asignar', 'puesto': self.puesto.pk}, follow=True)
        self.assertEqual(self.emp.puesto_asignado.puesto, self.puesto)
        self.assertContains(r, 'Terciario completo inventado.')
        self.assertContains(r, 'Carrera inventada')
        self.assertContains(r, 'El puesto no lo requiere.')      # nivel 1 «No requiere...»
        self.assertContains(r, 'Orden Inventado')
        self.assertContains(r, 'Definición de prueba.')
        self.assertContains(r, 'Nivel 4 de 5')
        self.assertContains(r, 'Calidad / Medio ambiente')
        # Las de Calidad / Medio ambiente dicen qué significa el nivel, con la escala bajo el título del grupo; las blandas no.
        self.assertContains(r, 'Nivel 2 de 5</span> Básico</div>')
        self.assertContains(r, '(1) A desarrollar')
        self.assertContains(r, '(5) Crítico')
        self.assertContains(r, 'Nivel 4 de 5</span></div>')
        self.assertNotContains(r, 'name="estado_f%d"' % self.fb.pk)       # «blandas» se evalúa por competencia
        self.assertContains(r, reverse('puestos:detalle', args=[self.puesto.pk]))

    def test_sin_puntos_ni_grado_para_usuario_comun(self):
        GradoSalarial.objects.create(numero=9, puntos_min=0, puntos_max=5000)
        self._asignar()
        html = self.client.get(self.url).content.decode()
        self.assertNotIn('777', html)
        self.assertNotIn('Grado 9', html)
        self.assertNotIn('onderaci', html)
        self.assertNotIn('Puntos', html)

    def test_con_permiso_se_ve_solo_el_grado(self):
        GradoSalarial.objects.create(numero=9, puntos_min=0, puntos_max=5000)
        self._asignar()
        self.client.force_login(self.admin)
        html = self.client.get(self.url).content.decode()
        self.assertIn('Grado 9', html)
        self.assertNotIn('777', html)

    def test_puesto_pendiente_avisa(self):
        self._asignar(self.pendiente)
        r = self.client.get(self.url)
        self.assertContains(r, 'todavía no tiene descripción')
        self.assertNotContains(r, 'Guardar evaluación')

    def test_guardar_evaluaciones_y_resumen(self):
        self._asignar()
        datos = {'accion': 'guardar', 'puesto': self.puesto.pk,
                 f'estado_f{self.f1.pk}': 'cumple', f'obs_f{self.f1.pk}': 'ok',
                 f'estado_f{self.f2.pk}': 'no_requiere',
                 f'estado_c{self.c1.pk}': 'en_proceso', f'estado_c{self.c2.pk}': ''}
        r = self.client.post(self.post, datos, follow=True)
        self.assertEqual(EvaluacionCompetencia.objects.count(), 3)
        e = EvaluacionCompetencia.objects.get(factor=self.f1)
        self.assertEqual((e.estado, e.observacion, e.actualizado_por), ('cumple', 'ok', self.comun))
        self.assertContains(r, '1 cumple')
        self.assertContains(r, '1 en proceso')
        self.assertContains(r, '1 sin evaluar')
        # Volver a guardar vaciando una fila la borra.
        datos[f'estado_f{self.f1.pk}'] = ''
        datos[f'obs_f{self.f1.pk}'] = ''
        self.client.post(self.post, datos)
        self.assertEqual(EvaluacionCompetencia.objects.count(), 2)

    def test_observacion_con_caracter_nulo_se_guarda_sin_el(self):
        # PostgreSQL no admite el carácter NUL en un texto (daría error 500); SQLite sí, por eso se limpia antes de guardar.
        self._asignar()
        self.client.post(self.post, {'accion': 'guardar', 'puesto': self.puesto.pk, f'estado_f{self.f1.pk}': 'cumple',
                                     f'obs_f{self.f1.pk}': 'bien\x00 hecho'})
        self.assertEqual(EvaluacionCompetencia.objects.get(factor=self.f1).observacion, 'bien hecho')

    def test_rechaza_estado_invalido_y_filas_ajenas(self):
        self._asignar()
        mal = {'accion': 'guardar', 'puesto': self.puesto.pk, f'estado_f{self.f1.pk}': 'inventado'}
        self.client.post(self.post, mal)
        ajeno = Factor.objects.create(codigo='otro', nombre='Otro factor')
        mal2 = {'accion': 'guardar', 'puesto': self.puesto.pk, f'estado_f{self.f1.pk}': 'cumple', f'estado_f{ajeno.pk}': 'cumple'}
        self.client.post(self.post, mal2)
        self.assertFalse(EvaluacionCompetencia.objects.exists())

    def test_guardar_con_puesto_desactualizado_no_guarda(self):
        self._asignar()
        self.client.post(self.post, {'accion': 'guardar', 'puesto': self.otro.pk, f'estado_f{self.f1.pk}': 'cumple'})
        self.assertFalse(EvaluacionCompetencia.objects.exists())

    def test_legajo_inexistente_404(self):
        r = self.client.post(reverse('employee_competencias_guardar', args=[99999]), {'accion': 'asignar', 'puesto': self.puesto.pk})
        self.assertEqual(r.status_code, 404)

    def test_cambiar_de_puesto_pide_confirmacion_y_conserva_evaluaciones(self):
        self._asignar()
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.f1, estado='cumple')
        r = self.client.post(self.post, {'accion': 'asignar', 'puesto': self.otro.pk}, follow=True)
        self.assertContains(r, 'Indicá desde cuándo')
        r = self.client.post(self.post, {'accion': 'asignar', 'puesto': self.otro.pk, 'desde': '2024-05-02'})
        self.assertEqual(self.emp.puesto_asignado.puesto, self.puesto)             # paso 1: todavía no cambia
        self.assertEqual(r.status_code, 302)
        aviso = self.client.get(r['Location'])
        self.assertContains(aviso, 'Confirmar el cambio')
        self.assertContains(aviso, 'desde el 02/05/2024')
        self.client.post(self.post, {'accion': 'confirmar_cambio', 'puesto': self.otro.pk, 'desde': '2024-05-02'})
        self.emp.refresh_from_db()
        self.assertEqual((self.emp.puesto_asignado.puesto, self.emp.puesto_asignado.desde), (self.otro, datetime.date(2024, 5, 2)))
        self.assertEqual(EvaluacionCompetencia.objects.filter(puesto=self.puesto, estado='cumple').count(), 1)
        # Al volver al puesto anterior, la evaluación reaparece.
        self.client.post(self.post, {'accion': 'confirmar_cambio', 'puesto': self.puesto.pk, 'desde': '2024-06-03'})
        self.assertContains(self.client.get(self.url), 'name="estado_f%d" value="cumple" checked' % self.f1.pk)

    def test_menu_muestra_la_entrada_con_su_cantidad(self):
        self._asignar()
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.f1, estado='cumple')
        r = self.client.get(self.url)
        self.assertContains(r, '<span>Competencias</span><i class="n">1</i>', html=False)

    def test_borrar_factor_o_competencia_no_se_lleva_las_evaluaciones(self):
        # PROTECT: limpiar el diccionario (por ejemplo desde /admin/) no puede borrar en cascada lo que RRHH ya evaluó.
        from django.db.models import ProtectedError
        self._asignar()
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.f1, estado='cumple')
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, competencia=self.c1, estado='en_proceso')
        with self.assertRaises(ProtectedError):
            self.c1.delete()
        with self.assertRaises(ProtectedError):
            self.f1.delete()
        self.assertEqual(EvaluacionCompetencia.objects.count(), 2)
        # Borrar el legajo o el puesto sí se las lleva (eso ya pide confirmación mostrando la cantidad).
        self.puesto.delete()
        self.assertFalse(EvaluacionCompetencia.objects.exists())
