"""Pruebas de Reclutamiento: permisos por rol, flujo de etapas, portal público y protección de los CV.

Correr:  python manage.py test recruitment      (con DEBUG=True o SECRET_KEY definido en el entorno)
Todos los datos son inventados.
"""
import shutil
import tempfile

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Application, Candidate, Position, StageLog

CLAVE = "clave-de-prueba-1234"
MEDIA = tempfile.mkdtemp(prefix="rrhh-reclutamiento-")
PDF = b"%PDF-1.4 cv de prueba"


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def usuario(nombre, *permisos, superusuario=False):
    """Crea un usuario con los permisos de `recruitment` indicados (por codename)."""
    u = User.objects.create_user(nombre, password=CLAVE, is_superuser=superusuario)
    for p in permisos:
        u.user_permissions.add(Permission.objects.get(content_type__app_label="recruitment", codename=p))
    return u


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    """Escenario común: usuarios por rol (consulta, reclutador, administrador y sin permisos), una búsqueda, un postulante con CV y su postulación."""
    def setUp(self):
        self.consulta = usuario("consulta", "view_candidate")
        self.reclutador = usuario("reclutador", "view_candidate", "add_candidate")
        self.admin = usuario("admin_rec", superusuario=True)
        self.otro = usuario("otro")          # usuario de RRHH sin permisos de reclutamiento
        self.puesto = Position.objects.create(title="Técnico de laboratorio")
        self.cand = Candidate.objects.create(
            first_name="Ana", last_name="Prueba", email="ana@example.com",
            cv_file=SimpleUploadedFile("cv.pdf", PDF))
        self.app = Application.objects.create(candidate=self.cand, position=self.puesto)

    def entrar(self, u):
        self.client.login(username=u.username, password=CLAVE)


class PermisosTests(Base):
    """Quién puede ver y quién puede modificar, según el rol."""
    def test_sin_sesion_redirige_al_login(self):
        for nombre in ("kanban_board", "position_list", "candidate_list"):
            r = self.client.get(reverse(f"recruitment:{nombre}"))
            self.assertEqual(r.status_code, 302, nombre)
            self.assertIn("/accounts/login/", r["Location"])

    def test_usuario_sin_permisos_no_ve_nada(self):
        self.entrar(self.otro)
        for nombre in ("kanban_board", "position_list", "candidate_list"):
            self.assertEqual(self.client.get(reverse(f"recruitment:{nombre}")).status_code, 403, nombre)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_cv", args=[self.cand.pk])).status_code, 403)

    def test_el_menu_solo_aparece_con_acceso(self):
        self.entrar(self.otro)
        self.assertNotContains(self.client.get(reverse("dashboard")), "Reclutamiento")
        self.entrar(self.consulta)
        self.assertContains(self.client.get(reverse("dashboard")), "Reclutamiento")

    def test_consulta_lee_pero_no_edita(self):
        self.entrar(self.consulta)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("recruitment:kanban_board")).status_code, 200)
        self.assertEqual(self.client.get(reverse("recruitment:position_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_create")).status_code, 403)
        r = self.client.post(reverse("recruitment:update_stage_ajax", args=[self.app.pk]), {"new_stage": "en_revision"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse("recruitment:application_move", args=[self.app.pk]), {"to_stage": "en_revision"})
        self.assertEqual(r.status_code, 403)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, Application.Stage.NEW)
        self.assertNotContains(self.client.get(reverse("recruitment:position_list")), "Nueva búsqueda")

    def test_reclutador_puede_cargar_y_mover(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:position_create"), {"title": "Nueva", "status": "abierta"})
        self.assertEqual(r.status_code, 302)
        r = self.client.post(reverse("recruitment:application_move", args=[self.app.pk]),
                             {"to_stage": "en_revision", "comment": "ok"})
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "en_revision")
        log = StageLog.objects.get(application=self.app)
        self.assertEqual((log.from_stage, log.to_stage, log.changed_by), ("nuevo", "en_revision", self.reclutador))


class TableroTests(Base):
    """Tablero kanban y movimiento de postulaciones entre etapas."""
    def test_mover_en_el_tablero_registra_historial(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:update_stage_ajax", args=[self.app.pk]), {"new_stage": "entrevista_1"})
        self.assertEqual(r.status_code, 200)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "entrevista_1")
        self.assertEqual(StageLog.objects.filter(application=self.app, to_stage="entrevista_1").count(), 1)

    def test_etapa_invalida_se_rechaza(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:update_stage_ajax", args=[self.app.pk]), {"new_stage": "inventada"})
        self.assertEqual(r.status_code, 400)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "nuevo")

    def test_por_get_no_mueve(self):
        self.entrar(self.reclutador)
        r = self.client.get(reverse("recruitment:update_stage_ajax", args=[self.app.pk]))
        self.assertEqual(r.status_code, 405)

    def test_la_url_del_tablero_respeta_el_prefijo(self):
        self.entrar(self.reclutador)
        html = self.client.get(reverse("recruitment:kanban_board")).content.decode()
        self.assertIn(reverse("recruitment:update_stage_ajax", args=[0]), html)
        self.assertIn('draggable="true"', html)
        self.entrar(self.consulta)
        self.assertNotIn('draggable="true"', self.client.get(reverse("recruitment:kanban_board")).content.decode())

    def test_filtro_por_busqueda(self):
        otro = Position.objects.create(title="Otra búsqueda")
        c2 = Candidate.objects.create(first_name="Beto", last_name="Dos", email="beto@example.com")
        Application.objects.create(candidate=c2, position=otro)
        self.entrar(self.consulta)
        html = self.client.get(reverse("recruitment:kanban_board"), {"position": self.puesto.pk}).content.decode()
        self.assertIn("Ana Prueba", html)
        self.assertNotIn("Beto Dos", html)


class PostulantesTests(Base):
    """Listado, búsqueda y CV de postulantes."""
    def test_busqueda_por_texto_del_cv(self):
        self.cand.cv_text = "experiencia en soldadura smd"
        self.cand.save()
        self.entrar(self.consulta)
        r = self.client.get(reverse("recruitment:candidate_list"), {"q": "soldadura"})
        self.assertContains(r, "ana@example.com")
        r = self.client.get(reverse("recruitment:candidate_list"), {"q": "zzz"})
        self.assertNotContains(r, "ana@example.com")

    def test_desafectar_conserva_el_historial(self):
        self.entrar(self.reclutador)
        self.client.post(reverse("recruitment:application_delete", args=[self.app.pk]))
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "baja")
        self.assertTrue(StageLog.objects.filter(application=self.app, to_stage="baja").exists())

    def test_cv_con_extension_falsa_se_rechaza(self):
        self.entrar(self.reclutador)
        falso = SimpleUploadedFile("cv.pdf", b"MZ esto es un ejecutable")
        r = self.client.post(reverse("recruitment:candidate_create"), {
            "first_name": "X", "last_name": "Y", "email": "x@example.com", "cv_file": falso})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Candidate.objects.filter(email="x@example.com").exists())

    def test_descarga_del_cv_con_permiso(self):
        self.entrar(self.consulta)
        r = self.client.get(reverse("recruitment:candidate_cv", args=[self.cand.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), PDF)


class PortalPublicoTests(Base):
    """Portal público de postulación (sin sesión) en su funcionamiento básico."""
    def datos(self, **extra):
        d = {"first_name": "Carla", "last_name": "Portal", "email": "Carla@Example.com", "phone": "11 5555",
             "consent": "on", "cv_file": SimpleUploadedFile("cv.pdf", PDF)}
        d.update(extra)
        return d

    def test_el_formulario_abre_sin_sesion_y_sin_menu_interno(self):
        r = self.client.get(reverse("recruitment:portal_apply"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Legajos")

    def test_postulacion_crea_candidato_y_postulacion(self):
        r = self.client.post(reverse("recruitment:portal_apply"), self.datos(position=self.puesto.pk))
        self.assertRedirects(r, reverse("recruitment:portal_thanks"))
        c = Candidate.objects.get(email="carla@example.com")
        self.assertEqual(c.source, "portal")
        self.assertTrue(Application.objects.filter(candidate=c, position=self.puesto, stage="nuevo").exists())

    def test_sin_consentimiento_no_guarda(self):
        d = self.datos()
        del d["consent"]
        self.client.post(reverse("recruitment:portal_apply"), d)
        self.assertFalse(Candidate.objects.filter(email="carla@example.com").exists())

    def test_el_portal_no_deja_ver_datos_de_otros(self):
        # Postular con el mismo email de un candidato existente no expone ni pisa sus datos
        r = self.client.post(reverse("recruitment:portal_apply"), self.datos(email="ana@example.com"))
        self.assertRedirects(r, reverse("recruitment:portal_thanks"))
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.first_name, "Ana")


class MediaTests(Base):
    """Los archivos de CV bajo /media/ solo se entregan a quien tiene acceso a Reclutamiento."""
    def test_los_cv_en_media_exigen_acceso_a_reclutamiento(self):
        url = reverse("media", args=[self.cand.cv_file.name])
        self.entrar(self.otro)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.entrar(self.consulta)
        self.assertEqual(self.client.get(url).status_code, 200)


class RegresionesTests(Base):
    """Errores ya corregidos, para que no vuelvan (primera tanda)."""
    def test_el_portal_no_reemplaza_el_cv_de_un_perfil_existente(self):
        antes = self.cand.cv_file.name
        self.client.post(reverse("recruitment:portal_apply"), {
            "first_name": "Otro", "last_name": "Nombre", "email": "ANA@example.com", "consent": "on",
            "cv_file": SimpleUploadedFile("nuevo.pdf", PDF)})
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.cv_file.name, antes)

    def test_reasignar_no_reinicia_la_etapa(self):
        self.app.stage = "entrevista_1"
        self.app.save()
        self.entrar(self.reclutador)
        self.client.post(reverse("recruitment:assign_candidate_position", args=[self.cand.pk]), {"position_id": self.puesto.pk})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "entrevista_1")

    def test_reasignar_una_baja_la_reactiva(self):
        self.app.stage = "baja"
        self.app.save()
        self.entrar(self.reclutador)
        self.client.post(reverse("recruitment:assign_candidate_position", args=[self.cand.pk]), {"position_id": self.puesto.pk})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "nuevo")

    def test_email_duplicado_con_otras_mayusculas_se_rechaza(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:candidate_create"), {
            "first_name": "X", "last_name": "Y", "email": "ANA@Example.com"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Candidate.objects.count(), 1)

    def test_texto_de_relleno_no_pisa_el_texto_del_cv(self):
        self.cand.cv_text = "texto real"
        self.cand.save()
        from .services import enrich_from_cv
        enrich_from_cv(self.cand)
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.cv_text, "texto real")


class RegresionesTests2(Base):
    """Errores ya corregidos, para que no vuelvan (segunda tanda)."""
    def test_el_portal_no_toca_un_perfil_existente_sin_cv(self):
        sin_cv = Candidate.objects.create(first_name="Sin", last_name="Cv", email="sincv@example.com")
        self.client.post(reverse("recruitment:portal_apply"), {
            "first_name": "X", "last_name": "Y", "email": "sincv@example.com", "phone": "1", "consent": "on",
            "cv_file": SimpleUploadedFile("cv.pdf", PDF), "position": self.puesto.pk})
        sin_cv.refresh_from_db()
        self.assertFalse(sin_cv.cv_file)
        self.assertFalse(sin_cv.consent_given)
        self.assertEqual(sin_cv.phone, "")

    def test_filtro_busqueda_y_etapa_en_la_misma_postulacion(self):
        otra = Position.objects.create(title="Otra")
        self.app.stage = "entrevista_1"
        self.app.save()
        Application.objects.create(candidate=self.cand, position=otra, stage="nuevo")
        self.entrar(self.consulta)
        r = self.client.get(reverse("recruitment:candidate_list"), {"position": otra.pk, "stage": "entrevista_1"})
        self.assertNotContains(r, "ana@example.com")

    def test_parametros_no_numericos_no_rompen(self):
        self.entrar(self.reclutador)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_list"), {"position": "abc"}).status_code, 200)
        r = self.client.post(reverse("recruitment:assign_candidate_position", args=[self.cand.pk]), {"position_id": "abc"})
        self.assertEqual(r.status_code, 302)

    def test_no_se_asigna_a_una_busqueda_cerrada(self):
        cerrada = Position.objects.create(title="Cerrada", status="cerrada")
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:assign_candidate_position", args=[self.cand.pk]), {"position_id": cerrada.pk})
        self.assertEqual(r.status_code, 404)

    def test_mover_a_la_misma_etapa_no_deja_historial(self):
        self.entrar(self.reclutador)
        self.client.post(reverse("recruitment:application_move", args=[self.app.pk]), {"to_stage": "nuevo"})
        self.assertFalse(StageLog.objects.filter(application=self.app).exists())

    def test_editar_con_el_cv_ya_guardado_no_lo_revalida(self):
        import os
        os.remove(self.cand.cv_file.path)        # el archivo físico no está: editar el teléfono igual debe funcionar
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:candidate_edit", args=[self.cand.pk]), {
            "first_name": "Ana", "last_name": "Prueba", "email": "ana@example.com", "phone": "123"})
        self.assertEqual(r.status_code, 302)

    def test_tope_de_envios_por_ip_en_el_portal(self):
        """Pasado el máximo de envíos por hora desde una misma IP, el portal deja de guardar."""
        from django.core.cache import cache
        cache.clear()
        for i in range(6):
            self.client.post(reverse("recruitment:portal_apply"), {
                "first_name": "N", "last_name": "A", "email": f"n{i}@example.com", "consent": "on",
                "cv_file": SimpleUploadedFile("cv.pdf", PDF)})
        self.assertEqual(Candidate.objects.filter(email__startswith="n").count(), 5)
        cache.clear()


# ======================================================================================
# Mejoras: fechas/vacantes, notas por etapa, listado, eliminar/reemplazar CV, portal, lector de CV
# ======================================================================================
import datetime
import os
from unittest import mock

from django.test import override_settings as _override
from django.utils import timezone

from .forms import HONEYPOT, PositionForm


def hoy():
    return timezone.localdate()


class FechasVacantesTests(Base):
    """Fechas de vigencia y vacantes de las búsquedas."""
    def datos(self, **extra):
        d = {"title": "Búsqueda", "status": "abierta", "vacancies": "2"}
        d.update(extra)
        return d

    def test_cierre_anterior_al_inicio_se_rechaza(self):
        f = PositionForm(self.datos(start_date="2026-05-10", closing_date="2026-05-01"))
        self.assertFalse(f.is_valid())
        self.assertIn("closing_date", f.errors)

    def test_vacantes_cero_se_rechaza(self):
        self.assertFalse(PositionForm(self.datos(vacancies="0")).is_valid())

    def test_vacantes_vacias_valen_uno(self):
        f = PositionForm(self.datos(vacancies=""))
        self.assertTrue(f.is_valid())
        self.assertEqual(f.cleaned_data["vacancies"], 1)

    def test_el_formulario_guarda_las_fechas(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:position_create"),
                             self.datos(start_date="2026-05-01", closing_date="2026-06-01"))
        self.assertEqual(r.status_code, 302)
        p = Position.objects.get(title="Búsqueda")
        self.assertEqual((p.start_date, p.closing_date, p.vacancies),
                         (datetime.date(2026, 5, 1), datetime.date(2026, 6, 1), 2))

    def test_aviso_cuando_los_contratados_llenan_las_vacantes(self):
        self.app.stage = "contratado"
        self.app.save()                       # vacantes = 1 por defecto
        self.entrar(self.consulta)
        self.assertContains(self.client.get(reverse("recruitment:position_detail", args=[self.puesto.pk])), "se cubrió el cupo")
        self.puesto.vacancies = 3
        self.puesto.save()
        self.assertNotContains(self.client.get(reverse("recruitment:position_detail", args=[self.puesto.pk])), "se cubrió el cupo")

    def test_la_migracion_existe_sobre_la_nuestra(self):
        """Chequea que la migración 0004 exista y dependa de la 0003."""
        from importlib import import_module
        m = import_module("recruitment.migrations.0004_fechas_vacantes_notas").Migration
        self.assertIn(("recruitment", "0003_etapas_anteriores"), m.dependencies)


class NotasPorEtapaTests(Base):
    """Notas de texto por etapa de cada postulación."""
    def url(self):
        return reverse("recruitment:application_stage_note", args=[self.app.pk])

    def test_reclutador_guarda_y_se_muestra_en_la_ficha(self):
        self.entrar(self.reclutador)
        r = self.client.post(self.url(), {"stage": "nuevo", "note": "Buen perfil <b>técnico</b>"})
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage_notes, {"nuevo": "Buen perfil <b>técnico</b>"})
        html = self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])).content.decode()
        self.assertIn("Buen perfil &lt;b&gt;técnico&lt;/b&gt;", html)

    def test_consulta_no_guarda_pero_ve_las_notas(self):
        self.app.stage_notes = {"nuevo": "nota visible"}
        self.app.save()
        self.entrar(self.consulta)
        self.assertEqual(self.client.post(self.url(), {"stage": "nuevo", "note": "x"}).status_code, 403)
        self.assertContains(self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])), "nota visible")

    def test_sin_sesion_y_por_get(self):
        self.assertEqual(self.client.post(self.url(), {"stage": "nuevo", "note": "x"}).status_code, 302)
        self.entrar(self.reclutador)
        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_etapa_invalida_no_guarda(self):
        self.entrar(self.reclutador)
        self.client.post(self.url(), {"stage": "inventada", "note": "x"})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage_notes, {})

    def test_nota_vacia_borra_la_clave(self):
        self.app.stage_notes = {"nuevo": "a", "psico": "b"}
        self.app.save()
        self.entrar(self.reclutador)
        self.client.post(self.url(), {"stage": "nuevo", "note": "  "})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage_notes, {"psico": "b"})

    def test_texto_demasiado_largo_se_rechaza(self):
        self.entrar(self.reclutador)
        self.client.post(self.url(), {"stage": "nuevo", "note": "a" * 2001})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage_notes, {})

    def test_postulacion_inexistente_404(self):
        self.entrar(self.reclutador)
        self.assertEqual(self.client.post(reverse("recruitment:application_stage_note", args=[99999]),
                                          {"stage": "nuevo", "note": "x"}).status_code, 404)


class ListadoBusquedasTests(Base):
    """Listado de búsquedas: filtros, orden, paginación y cantidad fija de consultas."""
    def setUp(self):
        super().setUp()
        self.b = Position.objects.create(title="Administrativo contable", client="Finanzas", status="pausada",
                                         closing_date=hoy() + datetime.timedelta(days=5))
        self.c = Position.objects.create(title="Chofer", status="cerrada", closing_date=hoy() + datetime.timedelta(days=1))
        self.entrar(self.consulta)

    def lista(self, **params):
        r = self.client.get(reverse("recruitment:position_list"), params)
        self.assertEqual(r.status_code, 200)
        return r

    def test_buscador_por_texto_y_cliente(self):
        r = self.lista(q="contable")
        self.assertContains(r, "Administrativo contable")
        self.assertNotContains(r, "Chofer")
        self.assertContains(self.lista(q="finanzas"), "Administrativo contable")

    def test_filtro_por_estado_y_estado_invalido_se_ignora(self):
        self.assertNotContains(self.lista(status="cerrada"), "Administrativo contable")
        self.assertContains(self.lista(status="cualquiera"), "Administrativo contable")

    def test_orden_por_fechas_deja_las_nulas_al_final(self):
        r = self.lista(sort="closing")
        titulos = [p.title for p in r.context["positions"]]
        self.assertEqual(titulos, ["Chofer", "Administrativo contable", "Técnico de laboratorio"])
        titulos = [p.title for p in self.lista(sort="-closing").context["positions"]]
        self.assertEqual(titulos[-1], "Técnico de laboratorio")

    def test_orden_fuera_de_la_lista_blanca_no_rompe(self):
        self.assertEqual(self.client.get(reverse("recruitment:position_list"), {"sort": "owner__password"}).status_code, 200)
        self.assertEqual(self.client.get(reverse("recruitment:position_list"), {"sort": "-;drop"}).status_code, 200)

    def test_paginacion(self):
        for i in range(30):
            Position.objects.create(title=f"Masiva {i:02d}")
        r = self.lista()
        self.assertEqual(len(r.context["positions"]), 25)
        self.assertContains(r, "Página 1 de 2")
        self.assertEqual(len(self.lista(p=2).context["positions"]), 8)

    def test_sin_n_mas_1(self):
        """La cantidad de consultas no crece con la cantidad de búsquedas (sin consultas por fila)."""
        for i in range(10):
            Position.objects.create(title=f"Extra {i}")
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.lista()                      # calienta cachés de sesión/permisos
        with CaptureQueriesContext(connection) as c1:
            self.lista()
        for i in range(10):
            Position.objects.create(title=f"Otra {i}")
        with CaptureQueriesContext(connection) as c2:
            self.lista()
        self.assertEqual(len(c1), len(c2))

    def test_sin_permiso_403(self):
        self.entrar(self.otro)
        self.assertEqual(self.client.get(reverse("recruitment:position_list")).status_code, 403)


class EliminarYReemplazarCvTests(Base):
    """Eliminar postulantes y reemplazar CV: permisos y borrado de archivos recién al confirmar la transacción."""
    def url_borrar(self):
        return reverse("recruitment:candidate_delete", args=[self.cand.pk])

    def test_permiso_delete_candidate_es_necesario(self):
        for u in (self.consulta, self.reclutador, self.otro):
            self.entrar(u)
            self.assertEqual(self.client.get(self.url_borrar()).status_code, 403, u.username)
            self.assertEqual(self.client.post(self.url_borrar()).status_code, 403, u.username)
        self.assertTrue(Candidate.objects.filter(pk=self.cand.pk).exists())

    def test_sin_sesion_redirige(self):
        self.assertEqual(self.client.post(self.url_borrar()).status_code, 302)
        self.assertTrue(Candidate.objects.filter(pk=self.cand.pk).exists())

    def test_get_muestra_confirmacion_y_no_borra(self):
        self.entrar(self.admin)
        r = self.client.get(self.url_borrar())
        self.assertContains(r, "no se puede deshacer")
        self.assertTrue(Candidate.objects.filter(pk=self.cand.pk).exists())

    def test_con_permiso_borra_registro_y_archivo_despues_del_commit(self):
        u = usuario("borrador", "view_candidate", "delete_candidate")
        self.entrar(u)
        ruta = self.cand.cv_file.path
        self.assertTrue(os.path.exists(ruta))
        with self.captureOnCommitCallbacks(execute=False) as cbs:
            r = self.client.post(self.url_borrar())
        self.assertRedirects(r, reverse("recruitment:candidate_list"))
        self.assertFalse(Candidate.objects.filter(pk=self.cand.pk).exists())
        self.assertFalse(Application.objects.filter(pk=self.app.pk).exists())
        self.assertTrue(os.path.exists(ruta), "el archivo no debe borrarse antes del commit")
        for cb in cbs:
            cb()
        self.assertFalse(os.path.exists(ruta))

    def test_superusuario_borra(self):
        self.entrar(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url_borrar())
        self.assertFalse(Candidate.objects.filter(pk=self.cand.pk).exists())

    def test_el_boton_eliminar_solo_con_permiso_y_sin_js_con_datos(self):
        self.cand.first_name = "');alert(1);//"
        self.cand.save()
        self.entrar(self.reclutador)
        self.assertNotContains(self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])), self.url_borrar())
        self.entrar(self.admin)
        html = self.client.get(reverse("recruitment:candidate_detail", args=[self.cand.pk])).content.decode()
        self.assertIn(self.url_borrar(), html)
        self.assertNotIn("onsubmit=\"return confirm('¿Eliminar", html)
        self.assertNotIn("confirm('" + "');alert", html)

    def test_reemplazar_cv_valida_y_borra_el_viejo_al_confirmar(self):
        self.entrar(self.reclutador)
        url = reverse("recruitment:candidate_replace_cv", args=[self.cand.pk])
        viejo = self.cand.cv_file.path
        # falso: se rechaza y no cambia nada
        self.client.post(url, {"cv_file": SimpleUploadedFile("x.pdf", b"MZ ejecutable")})
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.cv_file.path, viejo)
        # extension no permitida
        self.client.post(url, {"cv_file": SimpleUploadedFile("x.exe", b"%PDF-1")})
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.cv_file.path, viejo)
        # valido
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(url, {"cv_file": SimpleUploadedFile("nuevo.pdf", PDF + b" v2")})
        self.assertEqual(r.status_code, 302)
        self.cand.refresh_from_db()
        self.assertNotEqual(self.cand.cv_file.path, viejo)
        self.assertTrue(os.path.exists(self.cand.cv_file.path))
        self.assertFalse(os.path.exists(viejo))

    def test_reemplazar_cv_exige_permiso_de_reclutador(self):
        self.entrar(self.consulta)
        r = self.client.post(reverse("recruitment:candidate_replace_cv", args=[self.cand.pk]),
                             {"cv_file": SimpleUploadedFile("n.pdf", PDF)})
        self.assertEqual(r.status_code, 403)

    def test_editar_con_otro_cv_borra_el_anterior(self):
        self.entrar(self.reclutador)
        viejo = self.cand.cv_file.path
        with self.captureOnCommitCallbacks(execute=True):
            r = self.client.post(reverse("recruitment:candidate_edit", args=[self.cand.pk]), {
                "first_name": "Ana", "last_name": "Prueba", "email": "ana@example.com",
                "cv_file": SimpleUploadedFile("otro.pdf", PDF + b" v3")})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(os.path.exists(viejo))

    def test_cv_faltante_en_disco_da_404(self):
        os.remove(self.cand.cv_file.path)
        self.entrar(self.consulta)
        self.assertEqual(self.client.get(reverse("recruitment:candidate_cv", args=[self.cand.pk])).status_code, 404)


class PortalMejoradoTests(Base):
    """Portal público: apagado, campo trampa, solo búsquedas vigentes y sin llamar a la IA."""
    def datos(self, **extra):
        d = {"first_name": "Carla", "last_name": "Portal", "email": "carla@example.com",
             "consent": "on", "cv_file": SimpleUploadedFile("cv.pdf", PDF)}
        d.update(extra)
        return d

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()

    def test_portal_deshabilitado_da_404(self):
        with _override(PORTAL_ENABLED=False):
            self.assertEqual(self.client.get(reverse("recruitment:portal_apply")).status_code, 404)
            self.assertEqual(self.client.post(reverse("recruitment:portal_apply"), self.datos()).status_code, 404)
            self.assertEqual(self.client.get(reverse("recruitment:portal_thanks")).status_code, 404)
        self.assertFalse(Candidate.objects.filter(email="carla@example.com").exists())
        self.entrar(self.reclutador)
        with _override(PORTAL_ENABLED=False):
            self.assertNotContains(self.client.get(reverse("recruitment:position_list")), "Portal de empleo")

    def test_por_defecto_esta_habilitado(self):
        self.assertEqual(self.client.get(reverse("recruitment:portal_apply")).status_code, 200)

    def test_honeypot_lleno_se_descarta_en_silencio(self):
        """Un bot que llena el campo trampa ve la página de gracias, pero no se guarda nada."""
        r = self.client.post(reverse("recruitment:portal_apply"), self.datos(**{HONEYPOT: "http://spam"}), follow=True)
        self.assertContains(r, "Recibimos tu CV")
        self.assertFalse(Candidate.objects.filter(email="carla@example.com").exists())

    def test_honeypot_vacio_guarda_y_el_campo_esta_en_la_pagina(self):
        html = self.client.get(reverse("recruitment:portal_apply")).content.decode()
        self.assertIn(f'name="{HONEYPOT}"', html)
        self.client.post(reverse("recruitment:portal_apply"), self.datos(**{HONEYPOT: ""}))
        self.assertTrue(Candidate.objects.filter(email="carla@example.com").exists())

    def test_solo_busquedas_abiertas_y_vigentes_sin_cliente(self):
        Position.objects.create(title="Vigente sin cierre", client="CLIENTE-SECRETO-1")
        Position.objects.create(title="Vigente hasta hoy", client="CLIENTE-SECRETO-2", closing_date=hoy())
        Position.objects.create(title="Vencida", client="CLIENTE-SECRETO-3", closing_date=hoy() - datetime.timedelta(days=1))
        Position.objects.create(title="Pausada", status="pausada")
        Position.objects.create(title="Cerrada", status="cerrada")
        html = self.client.get(reverse("recruitment:portal_apply")).content.decode()
        self.assertIn("Vigente sin cierre", html)
        self.assertIn("Vigente hasta hoy", html)
        for t in ("Vencida", "Pausada", "Cerrada"):
            self.assertNotIn(t, html)
        self.assertNotIn("CLIENTE-SECRETO", html)

    def test_no_se_puede_postular_a_una_vencida(self):
        v = Position.objects.create(title="Vencida", closing_date=hoy() - datetime.timedelta(days=1))
        self.client.post(reverse("recruitment:portal_apply"), self.datos(position=v.pk))
        self.assertFalse(Candidate.objects.filter(email="carla@example.com").exists())

    def test_noindex_sin_cdn_y_sin_menu_interno(self):
        html = self.client.get(reverse("recruitment:portal_apply")).content.decode()
        self.assertIn('<meta name="robots" content="noindex">', html)
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)
        self.assertNotIn("Reclutamiento", html)

    def test_el_portal_no_llama_al_agente(self):
        with mock.patch("recruitment.services.parse_cv") as parse, \
                mock.patch("recruitment.services.enrich_from_cv") as enrich:
            self.client.post(reverse("recruitment:portal_apply"), self.datos())
        parse.assert_not_called()
        enrich.assert_not_called()
        self.assertTrue(Candidate.objects.filter(email="carla@example.com").exists())


class LectorDeCvTests(Base):
    DATOS = {"first_name": "Zeta", "last_name": "Otro", "phone": "11 4444", "location": "Rosario",
             "linkedin": "javascript:alert(1)", "current_title": "Técnica", "years_experience": 4,
             "skills": "soldadura", "education": "Secundario", "summary": "Resumen", "cv_text": "texto leido"}

    def url(self):
        return reverse("recruitment:candidate_parse_cv", args=[self.cand.pk])

    def test_enrich_devuelve_tupla_y_completa_solo_vacios(self):
        from .services import enrich_from_cv
        with mock.patch("recruitment.services.parse_cv", return_value=dict(self.DATOS)):
            ok, msg = enrich_from_cv(self.cand)
        self.assertTrue(ok)
        self.assertIsInstance(msg, str)
        self.cand.refresh_from_db()
        self.assertEqual(self.cand.first_name, "Ana")            # no pisa lo cargado
        self.assertEqual(self.cand.phone, "11 4444")
        self.assertEqual(self.cand.linkedin, "")                 # linkedin invalido descartado
        self.assertEqual(self.cand.cv_text, "texto leido")

    def test_enrich_propaga_el_mensaje_del_error(self):
        from .services import CVAgentError, enrich_from_cv
        with mock.patch("recruitment.services.parse_cv", side_effect=CVAgentError("Ollama no responde")):
            ok, msg = enrich_from_cv(self.cand)
        self.assertEqual((ok, msg), (False, "Ollama no responde"))

    def test_enrich_sin_cv(self):
        from .services import enrich_from_cv
        sin = Candidate.objects.create(first_name="S", last_name="C", email="sc@example.com")
        self.assertFalse(enrich_from_cv(sin)[0])

    def test_boton_visible_solo_con_agente_cv_y_reclutador(self):
        det = reverse("recruitment:candidate_detail", args=[self.cand.pk])
        self.entrar(self.reclutador)
        with mock.patch("recruitment.views.agente_habilitado", return_value=True):
            self.assertContains(self.client.get(det), "Leer CV con IA")
        with mock.patch("recruitment.views.agente_habilitado", return_value=False):
            self.assertNotContains(self.client.get(det), "Leer CV con IA")
        self.entrar(self.consulta)
        with mock.patch("recruitment.views.agente_habilitado", return_value=True):
            self.assertNotContains(self.client.get(det), "Leer CV con IA")

    def test_la_vista_muestra_el_mensaje_real(self):
        from .services import CVAgentError
        self.entrar(self.reclutador)
        with mock.patch("recruitment.views.agente_habilitado", return_value=True), \
                mock.patch("recruitment.services.parse_cv", side_effect=CVAgentError("Tiempo de espera agotado")):
            r = self.client.post(self.url(), follow=True)
        self.assertContains(r, "Tiempo de espera agotado")
        with mock.patch("recruitment.views.agente_habilitado", return_value=True), \
                mock.patch("recruitment.services.parse_cv", return_value=dict(self.DATOS)):
            r = self.client.post(self.url(), follow=True)
        self.assertContains(r, "CV leído")

    def test_permisos_y_metodo(self):
        self.entrar(self.consulta)
        self.assertEqual(self.client.post(self.url()).status_code, 403)
        self.entrar(self.reclutador)
        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_agente_deshabilitado_no_llama_al_parser(self):
        self.entrar(self.reclutador)
        with mock.patch("recruitment.views.agente_habilitado", return_value=False), \
                mock.patch("recruitment.services.parse_cv") as parse:
            r = self.client.post(self.url(), follow=True)
        parse.assert_not_called()
        self.assertContains(r, "no está habilitado")


class TextoLibreEnPostgresTests(Base):
    """PostgreSQL rechaza NUL y los textos más largos que el campo (SQLite no): nada de eso puede dar 500 ni dejar la etapa a medias."""

    def test_buscadores_con_nul(self):
        self.entrar(self.reclutador)
        for nombre in ("recruitment:candidate_list", "recruitment:position_list"):
            for q in ("\x00", "ana\x00"):
                with self.subTest(nombre=nombre, q=q):
                    self.assertEqual(self.client.get(reverse(nombre), {"q": q}).status_code, 200)
        r = self.client.get(reverse("recruitment:candidate_list"), {"q": "an\x00a"})
        self.assertContains(r, "Prueba")

    def test_comentario_largo_y_con_nul_se_recorta_y_limpia(self):
        self.entrar(self.reclutador)
        r = self.client.post(reverse("recruitment:application_move", args=[self.app.pk]),
                             {"to_stage": "en_revision", "comment": "x" * 500 + "\x00"})
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "en_revision")
        log = StageLog.objects.get(application=self.app)
        self.assertEqual(log.comment, "x" * 300)

    def test_comentario_con_nul(self):
        self.entrar(self.reclutador)
        self.client.post(reverse("recruitment:application_move", args=[self.app.pk]),
                         {"to_stage": "en_revision", "comment": "a\x00b"})
        self.assertEqual(StageLog.objects.get(application=self.app).comment, "ab")

    def test_si_falla_el_historial_la_etapa_no_se_mueve(self):
        """Si no se puede escribir el historial, la transacción se revierte y la etapa queda como estaba."""
        from unittest import mock
        self.entrar(self.reclutador)
        with mock.patch.object(StageLog.objects, "create", side_effect=RuntimeError("falla")):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("recruitment:application_move", args=[self.app.pk]), {"to_stage": "en_revision"})
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("recruitment:update_stage_ajax", args=[self.app.pk]), {"new_stage": "en_revision"})
        self.app.refresh_from_db()
        self.assertEqual(self.app.stage, "nuevo")


class EliminarBusquedaTests(Base):
    """Eliminar búsquedas: permiso delete_position, confirmación por GET y borrado en cascada de postulaciones (no de postulantes)."""
    def url_borrar(self):
        return reverse("recruitment:position_delete", args=[self.puesto.pk])

    def test_sin_permiso_403_y_no_borra(self):
        for u in (self.consulta, self.reclutador, self.otro):
            self.entrar(u)
            self.assertEqual(self.client.get(self.url_borrar()).status_code, 403, u.username)
            self.assertEqual(self.client.post(self.url_borrar()).status_code, 403, u.username)
        self.assertTrue(Position.objects.filter(pk=self.puesto.pk).exists())

    def test_sin_sesion_redirige(self):
        self.assertEqual(self.client.post(self.url_borrar()).status_code, 302)
        self.assertTrue(Position.objects.filter(pk=self.puesto.pk).exists())

    def test_get_confirma_con_lo_que_se_borra(self):
        self.entrar(self.admin)
        r = self.client.get(self.url_borrar())
        self.assertContains(r, "no se puede deshacer")
        self.assertContains(r, "1 postulación")
        self.assertTrue(Position.objects.filter(pk=self.puesto.pk).exists())

    def test_superusuario_borra_busqueda_y_postulaciones_pero_no_postulantes(self):
        StageLog.objects.create(application=self.app, from_stage="nuevo", to_stage="entrevista_1", changed_by=self.admin)
        self.entrar(self.admin)
        r = self.client.post(self.url_borrar())
        self.assertRedirects(r, reverse("recruitment:position_list"))
        self.assertFalse(Position.objects.filter(pk=self.puesto.pk).exists())
        self.assertFalse(Application.objects.filter(pk=self.app.pk).exists())
        self.assertFalse(StageLog.objects.exists())
        self.assertTrue(Candidate.objects.filter(pk=self.cand.pk).exists())

    def test_con_permiso_delete_position_borra(self):
        self.entrar(usuario("borra_busq", "view_candidate", "add_candidate", "delete_position"))
        self.client.post(self.url_borrar())
        self.assertFalse(Position.objects.filter(pk=self.puesto.pk).exists())

    def test_boton_solo_con_permiso(self):
        detalle = reverse("recruitment:position_detail", args=[self.puesto.pk])
        self.entrar(self.reclutador)
        self.assertNotContains(self.client.get(detalle), self.url_borrar())
        self.entrar(self.admin)
        self.assertContains(self.client.get(detalle), self.url_borrar())
