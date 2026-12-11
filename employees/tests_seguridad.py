"""Endurecimiento chico de seguridad (2026-12-10, cruzado con la rama security/hardening-ola1-3 de HRM_open)."""
import os
import subprocess
import sys
import tempfile

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from .tests_pantallas import cerrar

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CacheDeAdjuntosTests(TestCase):
    def test_documentos_del_legajo_no_quedan_en_la_cache(self):
        with tempfile.TemporaryDirectory() as media:
            os.makedirs(os.path.join(media, 'legajos', '23', 'licencias'))
            with open(os.path.join(media, 'legajos', '23', 'licencias', 'cert.pdf'), 'wb') as f:
                f.write(b'%PDF-1.4 prueba')
            os.makedirs(os.path.join(media, 'company'))
            with open(os.path.join(media, 'company', 'logo.png'), 'wb') as f:
                f.write(b'\x89PNG\r\n\x1a\n')
            with override_settings(MEDIA_ROOT=media):
                self.client.force_login(User.objects.create_superuser('root', 'r@x.com', 'x'))
                r = self.client.get('/media/legajos/23/licencias/cert.pdf')
                self.assertEqual(r.status_code, 200)
                self.assertIn('no-store', r['Cache-Control'])
                cerrar(r)
                r = self.client.get('/media/company/logo.png')
                self.assertIn('max-age=300', r['Cache-Control'])
                cerrar(r)

    def test_la_cookie_csrf_no_la_lee_javascript(self):
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)


class ConfiguracionInseguraTests(TestCase):
    """Con DEBUG apagado, la clave de ejemplo y ALLOWED_HOSTS=* no dejan arrancar."""

    def _check(self, **env):
        entorno = dict(os.environ, DEBUG='False', SECRET_KEY='x' * 60, ALLOWED_HOSTS='portal.cronon.local')
        entorno.update(env)
        # cargar la configuración como lo hace gunicorn al arrancar
        return subprocess.run([sys.executable, '-c', 'import hrm_open.settings'], cwd=BASE, env=entorno, capture_output=True, text=True)

    def test_configuracion_buena_arranca(self):
        self.assertEqual(self._check().returncode, 0)

    def test_clave_de_ejemplo_no_arranca(self):
        r = self._check(SECRET_KEY='generar-una-clave-larga-y-secreta')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('SECRET_KEY', r.stderr)

    def test_hosts_comodin_no_arranca(self):
        r = self._check(ALLOWED_HOSTS='*')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('ALLOWED_HOSTS', r.stderr)
