"""Pruebas del admin de usuarios y grupos endurecido (accounts/admin.py).

Cubre: ocultar y proteger superusuarios, evitar la escalada de privilegios, no dejar el sistema sin superusuario,
validación de claves y reglas de grupos. Se usa el cliente de pruebas de Django contra las URL del admin.
Correr:  python manage.py test accounts
"""
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from django.urls import reverse

CLAVE = 'Clave-de-prueba-9271'


def perm(app, codename):
    """Permiso de Django por app y codename (por ejemplo ('auth', 'change_user'))."""
    return Permission.objects.get(content_type__app_label=app, codename=codename)


def datos_usuario(u, **extra):
    """Lo que manda el formulario de edición del administrador para `u` (sin tocar nada), más lo que se pase."""
    d = {'username': u.username, 'first_name': u.first_name, 'last_name': u.last_name, 'email': u.email,
         'date_joined_0': '2020-01-01', 'date_joined_1': '00:00:00'}
    if u.is_active:
        d['is_active'] = 'on'
    if u.is_staff:
        d['is_staff'] = 'on'
    if u.is_superuser:
        d['is_superuser'] = 'on'
    d.update(extra)
    return d


class AdminUsuariosBase(TestCase):
    """Base: un superusuario (root), un usuario de RRHH con permisos de administrar usuarios y grupos (rrhh) y un usuario común (otro)."""
    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser('root', 'root@x.com', CLAVE)
        cls.rrhh = User.objects.create_user('rrhh', password=CLAVE, is_staff=True)
        for codename in ('view_user', 'add_user', 'change_user', 'delete_user', 'view_group', 'change_group', 'add_group'):
            cls.rrhh.user_permissions.add(perm('auth', codename))
        cls.rrhh.user_permissions.add(perm('employees', 'add_employee'), perm('employees', 'view_employee'))
        cls.otro = User.objects.create_user('otro', password=CLAVE, is_staff=True)

    def cambiar(self, quien, **extra):
        """Envía el formulario de edición de `quien` al admin, con los cambios en `extra`. Devuelve la respuesta."""
        return self.client.post(reverse('admin:auth_user_change', args=[quien.pk]), datos_usuario(quien, **extra))


class VerYTocarSuperusuariosTests(AdminUsuariosBase):
    """Quien no es superusuario no puede ver, editar ni borrar superusuarios (ni con la acción masiva)."""
    def test_no_superusuario_no_ve_superusuarios(self):
        self.client.force_login(self.rrhh)
        r = self.client.get(reverse('admin:auth_user_changelist'))
        self.assertContains(r, 'otro')
        self.assertNotContains(r, 'root@x.com')
        self.assertNotContains(r, '>root<')

    def test_no_puede_abrir_ni_editar_a_un_superusuario(self):
        self.client.force_login(self.rrhh)
        url = reverse('admin:auth_user_change', args=[self.root.pk])
        self.assertEqual(self.client.get(url).status_code, 302)                # "no existe" para él
        r = self.cambiar(self.root, first_name='Hackeado')
        self.assertEqual(r.status_code, 302)
        self.root.refresh_from_db()
        self.assertEqual(self.root.first_name, '')

    def test_no_puede_cambiarle_la_clave_a_un_superusuario(self):
        self.client.force_login(self.rrhh)
        url = reverse('admin:auth_user_password_change', args=[self.root.pk])
        r = self.client.post(url, {'password1': 'Otra-clave-segura-5531', 'password2': 'Otra-clave-segura-5531'})
        self.assertIn(r.status_code, (302, 403, 404))
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password(CLAVE))

    def test_no_puede_borrar_a_un_superusuario(self):
        otro_root = User.objects.create_superuser('root2', 'r2@x.com', CLAVE)
        self.client.force_login(self.rrhh)
        r = self.client.post(reverse('admin:auth_user_delete', args=[otro_root.pk]), {'post': 'yes'})
        self.assertIn(r.status_code, (302, 403))
        self.assertTrue(User.objects.filter(pk=otro_root.pk).exists())

    def test_no_puede_borrar_superusuarios_con_la_accion_masiva(self):
        otro_root = User.objects.create_superuser('root2', 'r2@x.com', CLAVE)
        self.client.force_login(self.rrhh)
        self.client.post(reverse('admin:auth_user_changelist'), {'action': 'delete_selected', '_selected_action': [otro_root.pk], 'post': 'yes'})
        self.assertTrue(User.objects.filter(pk=otro_root.pk).exists())

    def test_si_puede_editar_a_un_usuario_comun(self):
        self.client.force_login(self.rrhh)
        self.assertEqual(self.cambiar(self.otro, first_name='Ana').status_code, 302)
        self.otro.refresh_from_db()
        self.assertEqual(self.otro.first_name, 'Ana')

    def test_el_superusuario_ve_y_edita_todo(self):
        self.client.force_login(self.root)
        self.assertContains(self.client.get(reverse('admin:auth_user_changelist')), 'root@x.com')
        self.assertEqual(self.client.get(reverse('admin:auth_user_change', args=[self.root.pk])).status_code, 200)


class UsuarioConMasPermisosTests(AdminUsuariosBase):
    """Quien no es superusuario no puede tocar a alguien con permisos que él no tiene (le cambiaría la clave y entraría)."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.jefe = User.objects.create_user('jefe', password=CLAVE, is_staff=True)
        cls.jefe.user_permissions.add(perm('employees', 'view_payslips'))
        cls.grupo = Group.objects.create(name='Con recibos')
        cls.grupo.permissions.add(perm('employees', 'view_sensitive'))
        cls.por_grupo = User.objects.create_user('porgrupo', password=CLAVE)
        cls.por_grupo.groups.add(cls.grupo)

    def test_no_lo_ve_en_la_lista(self):
        self.client.force_login(self.rrhh)
        r = self.client.get(reverse('admin:auth_user_changelist'))
        self.assertContains(r, 'otro')
        self.assertNotContains(r, '>jefe<')
        self.assertNotContains(r, '>porgrupo<')

    def test_no_le_puede_cambiar_la_clave(self):
        self.client.force_login(self.rrhh)
        for u in (self.jefe, self.por_grupo):
            url = reverse('admin:auth_user_password_change', args=[u.pk])
            r = self.client.post(url, {'password1': 'Otra-clave-segura-5531', 'password2': 'Otra-clave-segura-5531'})
            self.assertIn(r.status_code, (302, 403, 404))
            u.refresh_from_db()
            self.assertTrue(u.check_password(CLAVE))

    def test_no_lo_puede_editar(self):
        self.client.force_login(self.rrhh)
        self.cambiar(self.jefe, first_name='Hackeado')
        self.jefe.refresh_from_db()
        self.assertEqual(self.jefe.first_name, '')

    def test_si_tiene_esos_permisos_si_puede(self):
        self.rrhh.user_permissions.add(perm('employees', 'view_payslips'))
        self.client.force_login(self.rrhh)
        self.assertEqual(self.cambiar(self.jefe, first_name='Ana').status_code, 302)
        self.jefe.refresh_from_db()
        self.assertEqual(self.jefe.first_name, 'Ana')

    def test_se_ve_a_si_mismo(self):
        """Aunque tenga permisos que el editor no tiene, el propio usuario siempre se ve en la lista (excepción de get_queryset)."""
        self.client.force_login(self.rrhh)
        url = reverse('admin:auth_user_change', args=[self.rrhh.pk])
        self.assertEqual(self.client.get(url).status_code, 200)


class EscaladaDePrivilegiosTests(AdminUsuariosBase):
    """Evitar que alguien se dé o dé más poder del que tiene: superusuario, permisos y grupos."""
    def test_no_puede_marcar_superusuario_a_otro(self):
        self.client.force_login(self.rrhh)
        self.cambiar(self.otro, is_superuser='on')
        self.otro.refresh_from_db()
        self.assertFalse(self.otro.is_superuser)

    def test_no_puede_marcarse_superusuario_a_si_mismo(self):
        self.client.force_login(self.rrhh)
        self.cambiar(self.rrhh, is_superuser='on')
        self.rrhh.refresh_from_db()
        self.assertFalse(self.rrhh.is_superuser)

    def test_el_campo_superusuario_es_de_solo_lectura(self):
        self.client.force_login(self.rrhh)
        r = self.client.get(reverse('admin:auth_user_change', args=[self.otro.pk]))
        self.assertNotContains(r, 'name="is_superuser"')
        self.client.force_login(self.root)
        r = self.client.get(reverse('admin:auth_user_change', args=[self.otro.pk]))
        self.assertContains(r, 'name="is_superuser"')

    def test_no_puede_asignarse_permisos_ni_grupos_a_si_mismo(self):
        g = Group.objects.create(name='Chico')
        g.permissions.add(perm('employees', 'add_employee'))
        self.client.force_login(self.rrhh)
        antes = set(self.rrhh.user_permissions.values_list('pk', flat=True))
        self.cambiar(self.rrhh, user_permissions=[perm('employees', 'view_employee').pk], groups=[g.pk])
        self.assertEqual(set(self.rrhh.user_permissions.values_list('pk', flat=True)), antes)
        self.assertFalse(self.rrhh.groups.exists())
        r = self.client.get(reverse('admin:auth_user_change', args=[self.rrhh.pk]))
        self.assertNotContains(r, 'name="user_permissions"')
        self.assertNotContains(r, 'name="groups"')

    def test_puede_dar_permisos_que_tiene(self):
        self.client.force_login(self.rrhh)
        self.cambiar(self.otro, user_permissions=[perm('employees', 'add_employee').pk])
        self.assertTrue(User.objects.get(pk=self.otro.pk).has_perm('employees.add_employee'))

    def test_no_puede_dar_permisos_que_no_tiene(self):
        self.client.force_login(self.rrhh)
        r = self.cambiar(self.otro, user_permissions=[perm('employees', 'add_employee').pk, perm('employees', 'export_data').pk])
        self.assertEqual(r.status_code, 200)                       # el formulario se rechaza
        self.assertFalse(User.objects.get(pk=self.otro.pk).user_permissions.exists())
        self.cambiar(self.otro, user_permissions=[perm('auth', 'change_user').pk])
        self.assertTrue(User.objects.get(pk=self.otro.pk).has_perm('auth.change_user'))   # este sí lo tiene
        self.assertFalse(User.objects.get(pk=self.otro.pk).has_perm('employees.export_data'))

    def test_no_puede_dar_un_grupo_con_permisos_que_no_tiene(self):
        grande = Group.objects.create(name='Grande')
        grande.permissions.add(perm('employees', 'add_employee'), perm('employees', 'view_sensitive'))
        chico = Group.objects.create(name='Chico')
        chico.permissions.add(perm('employees', 'add_employee'))
        self.client.force_login(self.rrhh)
        self.assertEqual(self.cambiar(self.otro, groups=[grande.pk]).status_code, 200)
        self.assertFalse(self.otro.groups.exists())
        self.cambiar(self.otro, groups=[chico.pk])
        self.assertEqual(list(self.otro.groups.all()), [chico])

    def test_a_alguien_con_permisos_que_el_editor_no_tiene_no_lo_puede_editar(self):
        # Antes se conservaban sus permisos ajenos; ahora directamente queda fuera de su alcance (ver UsuarioConMasPermisosTests).
        self.otro.user_permissions.add(perm('employees', 'export_data'))
        grande = Group.objects.create(name='Grande')
        grande.permissions.add(perm('employees', 'view_payslips'))
        self.otro.groups.add(grande)
        self.client.force_login(self.rrhh)
        self.cambiar(self.otro, user_permissions=[perm('employees', 'add_employee').pk], groups=[])
        otro = User.objects.get(pk=self.otro.pk)
        self.assertEqual({p.codename for p in otro.user_permissions.all()}, {'export_data'})
        self.assertEqual(list(otro.groups.all()), [grande])

    def test_superusuario_si_puede_dar_cualquier_cosa(self):
        self.client.force_login(self.root)
        self.cambiar(self.otro, is_superuser='on', user_permissions=[perm('employees', 'export_data').pk])
        otro = User.objects.get(pk=self.otro.pk)
        self.assertTrue(otro.is_superuser)


class UltimoSuperusuarioTests(AdminUsuariosBase):
    """El sistema nunca se queda sin un superusuario activo (desactivar, quitar la condición o borrar)."""
    def test_no_se_puede_desactivar_al_ultimo(self):
        self.client.force_login(self.root)
        datos = datos_usuario(self.root)
        datos.pop('is_active')
        r = self.client.post(reverse('admin:auth_user_change', args=[self.root.pk]), datos)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'último superusuario activo')
        self.assertTrue(User.objects.get(pk=self.root.pk).is_active)

    def test_no_se_le_puede_quitar_la_condicion_al_ultimo(self):
        self.client.force_login(self.root)
        datos = datos_usuario(self.root)
        datos.pop('is_superuser')
        self.client.post(reverse('admin:auth_user_change', args=[self.root.pk]), datos)
        self.assertTrue(User.objects.get(pk=self.root.pk).is_superuser)

    def test_no_se_puede_borrar_al_ultimo(self):
        self.client.force_login(self.root)
        self.client.post(reverse('admin:auth_user_delete', args=[self.root.pk]), {'post': 'yes'})
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())
        self.client.post(reverse('admin:auth_user_changelist'), {'action': 'delete_selected', '_selected_action': [self.root.pk], 'post': 'yes'})
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())

    def test_con_otro_superusuario_activo_si_se_puede(self):
        segundo = User.objects.create_superuser('root2', 'r2@x.com', CLAVE)
        self.client.force_login(self.root)
        datos = datos_usuario(segundo)
        datos.pop('is_active')
        self.client.post(reverse('admin:auth_user_change', args=[segundo.pk]), datos)
        self.assertFalse(User.objects.get(pk=segundo.pk).is_active)
        # ahora root es el último: ya no se lo puede desactivar
        datos = datos_usuario(self.root)
        datos.pop('is_active')
        self.client.post(reverse('admin:auth_user_change', args=[self.root.pk]), datos)
        self.assertTrue(User.objects.get(pk=self.root.pk).is_active)

    def test_los_superusuarios_inactivos_no_cuentan(self):
        User.objects.create_superuser('viejo', 'v@x.com', CLAVE, is_active=False)
        self.client.force_login(self.root)
        self.client.post(reverse('admin:auth_user_delete', args=[self.root.pk]), {'post': 'yes'})
        self.assertTrue(User.objects.filter(pk=self.root.pk).exists())


class ClavesTests(AdminUsuariosBase):
    """Las claves del alta y del cambio de clave del admin pasan por AUTH_PASSWORD_VALIDATORS."""
    def test_alta_con_clave_debil_se_rechaza(self):
        self.client.force_login(self.rrhh)
        for debil in ('123', 'password', '1234567890', 'corta'):
            r = self.client.post(reverse('admin:auth_user_add'), {'username': 'nuevo', 'password1': debil, 'password2': debil})
            self.assertEqual(r.status_code, 200, debil)
            self.assertFalse(User.objects.filter(username='nuevo').exists(), debil)

    def test_alta_con_clave_buena(self):
        self.client.force_login(self.rrhh)
        r = self.client.post(reverse('admin:auth_user_add'), {'username': 'nuevo', 'password1': 'Esta-clave-es-larga-77', 'password2': 'Esta-clave-es-larga-77'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.get(username='nuevo').check_password('Esta-clave-es-larga-77'))

    def test_cambio_de_clave_debil_se_rechaza(self):
        self.client.force_login(self.rrhh)
        url = reverse('admin:auth_user_password_change', args=[self.otro.pk])
        r = self.client.post(url, {'password1': '12345678', 'password2': '12345678'})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(User.objects.get(pk=self.otro.pk).check_password(CLAVE))
        r = self.client.post(url, {'password1': 'Clave-nueva-larga-4410', 'password2': 'Clave-nueva-larga-4410'})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(User.objects.get(pk=self.otro.pk).check_password('Clave-nueva-larga-4410'))

    def test_clave_parecida_al_usuario_se_rechaza(self):
        self.client.force_login(self.root)
        largo = User.objects.create_user('usuariolargo', password=CLAVE)
        url = reverse('admin:auth_user_password_change', args=[largo.pk])
        r = self.client.post(url, {'password1': 'usuariolargo1', 'password2': 'usuariolargo1'})
        self.assertEqual(r.status_code, 200)


class GruposTests(AdminUsuariosBase):
    """Reglas del admin de grupos: no se agregan permisos ajenos ni se edita un grupo propio."""
    def test_no_puede_agregar_permisos_que_no_tiene_a_un_grupo(self):
        g = Group.objects.create(name='Equipo')
        self.client.force_login(self.rrhh)
        r = self.client.post(reverse('admin:auth_group_change', args=[g.pk]),
                             {'name': 'Equipo', 'permissions': [perm('employees', 'export_data').pk]})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(g.permissions.exists())
        self.client.post(reverse('admin:auth_group_change', args=[g.pk]), {'name': 'Equipo', 'permissions': [perm('employees', 'add_employee').pk]})
        self.assertEqual([p.codename for p in g.permissions.all()], ['add_employee'])

    def test_no_puede_editar_un_grupo_al_que_pertenece(self):
        g = Group.objects.create(name='Mio')
        self.rrhh.groups.add(g)
        self.client.force_login(self.rrhh)
        self.client.post(reverse('admin:auth_group_change', args=[g.pk]), {'name': 'Mio', 'permissions': [perm('employees', 'add_employee').pk]})
        self.assertFalse(g.permissions.exists())

    def test_editar_un_grupo_conserva_los_permisos_que_no_puede_dar(self):
        g = Group.objects.create(name='Equipo')
        g.permissions.add(perm('employees', 'export_data'))
        self.client.force_login(self.rrhh)
        self.client.post(reverse('admin:auth_group_change', args=[g.pk]), {'name': 'Equipo', 'permissions': [perm('employees', 'add_employee').pk]})
        self.assertEqual({p.codename for p in g.permissions.all()}, {'export_data', 'add_employee'})


class BorrarGruposAjenosTests(AdminUsuariosBase):
    """Borrado de grupos: solo si el editor tiene todos sus permisos y no pertenece a él."""
    def test_no_borra_un_grupo_con_permisos_que_no_tiene(self):
        self.rrhh.user_permissions.add(perm('auth', 'delete_group'))
        grande = Group.objects.create(name='Con recibos')
        grande.permissions.add(perm('employees', 'view_payslips'))
        self.client.force_login(self.rrhh)
        self.client.post(reverse('admin:auth_group_delete', args=[grande.pk]), {'post': 'yes'})
        self.client.post(reverse('admin:auth_group_changelist'),
                         {'action': 'delete_selected', '_selected_action': [grande.pk], 'post': 'yes'})
        self.assertTrue(Group.objects.filter(pk=grande.pk).exists())

    def test_si_borra_un_grupo_con_permisos_que_tiene(self):
        self.rrhh.user_permissions.add(perm('auth', 'delete_group'))
        chico = Group.objects.create(name='Solo ver legajos')
        chico.permissions.add(perm('employees', 'view_employee'))
        self.client.force_login(self.rrhh)
        self.client.post(reverse('admin:auth_group_delete', args=[chico.pk]), {'post': 'yes'})
        self.assertFalse(Group.objects.filter(pk=chico.pk).exists())
