"""Administración de usuarios y grupos endurecida (reemplaza al UserAdmin / GroupAdmin de Django).

Reglas para quien NO es superusuario (típicamente alguien de RRHH con permiso `auth.change_user`):
  * no ve, no edita, no borra ni le cambia la clave a un superusuario;
  * no puede marcar a nadie como superusuario;
  * no puede asignarse a sí mismo permisos ni grupos (ni cambiar los de un grupo al que pertenece);
  * solo puede dar permisos que él mismo tiene, y solo grupos cuyos permisos él también tiene;
  * al editar a otra persona no le pierde los permisos/grupos que él no puede dar (se conservan tal cual).
Reglas para todos:
  * no se puede desactivar, borrar ni quitarle la condición de superusuario al último superusuario activo;
  * las claves nuevas pasan por AUTH_PASSWORD_VALIDATORS (lo hacen los formularios de alta y de cambio de clave de Django;
    hay pruebas que lo verifican).

Idea de fondo: quien administra usuarios no puede, por esta vía, ganar más poder del que ya tiene (escalada de
privilegios) ni dejar el sistema sin ningún superusuario. Se logra de tres maneras: filtrando qué usuarios y grupos se ven
(`get_queryset`, `has_*_permission`), limitando las opciones de los formularios (`get_form`) y validando al guardar (`clean`).
Las pruebas están en accounts/tests.py.
"""
from django import forms
from django.contrib import admin, messages
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError

User = get_user_model()


def permisos_propios(usuario):
    """Permisos que `usuario` tiene (directos o por grupo). Un superusuario tiene todos."""
    if usuario.is_superuser:
        return Permission.objects.all()
    pks = set(Permission.objects.filter(user=usuario).values_list('pk', flat=True))
    pks |= set(Permission.objects.filter(group__user=usuario).values_list('pk', flat=True))
    return Permission.objects.filter(pk__in=pks)


def grupos_otorgables(usuario):
    """Grupos cuyos permisos son todos permisos que `usuario` tiene."""
    if usuario.is_superuser:
        return Group.objects.all()
    ajenos = Permission.objects.exclude(pk__in=permisos_propios(usuario).values('pk'))
    return Group.objects.exclude(pk__in=Group.objects.filter(permissions__in=ajenos).values('pk'))


def hay_otro_superusuario_activo(excluyendo_pks):
    """True si existe algún superusuario activo fuera de los `excluyendo_pks` (los que se están por tocar)."""
    return User.objects.filter(is_superuser=True, is_active=True).exclude(pk__in=list(excluyendo_pks)).exists()


def es_ultimo_superusuario_activo(usuario):
    """True si `usuario` es superusuario activo y no queda ningún otro: tocarlo dejaría el sistema sin administrador."""
    return bool(usuario and usuario.pk and usuario.is_superuser and usuario.is_active
                and not hay_otro_superusuario_activo([usuario.pk]))


def _conservar_ajenos(editor, instancia, relacion, otorgables_qs, nuevos, modelo):
    """Lo que el editor eligió + lo que la persona ya tenía y el editor no puede dar (para no quitárselo sin querer).

    El formulario solo le muestra al editor los permisos/grupos que él puede dar (`otorgables_qs`). Si se guardara solo lo
    elegido, al editar a alguien se le borrarían en silencio los que el editor no veía. `relacion` es el nombre del campo
    many-to-many de la instancia ('user_permissions', 'groups' o 'permissions') y `modelo` el modelo de esos objetos.
    """
    pks = set(nuevos.values_list('pk', flat=True)) if hasattr(nuevos, 'values_list') else {o.pk for o in nuevos}
    if instancia is not None and instancia.pk:
        pks |= set(getattr(instancia, relacion).exclude(pk__in=otorgables_qs.values('pk')).values_list('pk', flat=True))
    return modelo.objects.filter(pk__in=pks)


# Se reemplaza el admin de usuarios y el de grupos que trae Django por las versiones endurecidas de más abajo.
admin.site.unregister(User)


@admin.register(User)
class UserAdminSeguro(UserAdmin):
    """Admin de usuarios con las reglas del encabezado del módulo. Para un superusuario se comporta como el de Django."""

    # --- qué usuarios se ven -------------------------------------------------------------
    def get_queryset(self, request):
        """Listado de usuarios visibles para el editor (sin superusuarios ni gente con permisos que él no tiene)."""
        consulta = super().get_queryset(request)
        if request.user.is_superuser:
            return consulta
        # Tampoco se ve a quien tiene algún permiso que el editor no tiene: si pudiera editarlo (o cambiarle la clave)
        # podría entrar con esa cuenta y usar sus permisos. El propio usuario siempre se ve.
        ajenos = Permission.objects.exclude(pk__in=permisos_propios(request.user).values('pk'))
        # Usuarios con algún permiso ajeno, directo o por grupo (union evita duplicados y arma una sola consulta).
        con_ajenos = User.objects.filter(user_permissions__in=ajenos).values('pk').union(
            User.objects.filter(groups__permissions__in=ajenos).values('pk'))
        return (consulta.filter(is_superuser=False)
                .exclude(pk__in=[p['pk'] for p in con_ajenos if p['pk'] != request.user.pk]))

    def _toca_superusuario(self, request, obj):
        """Objeto fuera del alcance del editor: un superusuario, o alguien con permisos que el editor no tiene."""
        if obj is None or request.user.is_superuser or obj.pk == request.user.pk:
            return False
        if obj.is_superuser:
            return True
        propios = permisos_propios(request.user).values('pk')
        return (obj.user_permissions.exclude(pk__in=propios).exists()
                or Permission.objects.filter(group__user=obj).exclude(pk__in=propios).exists())

    # Ver, editar y borrar usan la misma regla: si el usuario está fuera del alcance del editor, se le niega.
    def has_view_permission(self, request, obj=None):
        return super().has_view_permission(request, obj) and not self._toca_superusuario(request, obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._toca_superusuario(request, obj)

    def has_delete_permission(self, request, obj=None):
        # Además de la regla común, nunca se borra al último superusuario activo.
        if not super().has_delete_permission(request, obj) or self._toca_superusuario(request, obj):
            return False
        return not es_ultimo_superusuario_activo(obj)

    # --- campos que no se pueden tocar ---------------------------------------------------
    def get_readonly_fields(self, request, obj=None):
        """Quien no es superusuario no toca `is_superuser`, y sobre su propia cuenta tampoco permisos ni grupos."""
        solo_lectura = list(super().get_readonly_fields(request, obj))
        if not request.user.is_superuser:
            solo_lectura.append('is_superuser')
            if obj is not None and obj.pk == request.user.pk:
                solo_lectura += ['groups', 'user_permissions']
        return solo_lectura

    def get_form(self, request, obj=None, **kwargs):
        """Devuelve el formulario de Django envuelto en una subclase que aplica las restricciones al editor.

        `obj` es el usuario que se edita (None si es un alta); `editor` es quien está logueado. Se arma la clase en cada
        pedido para que quede cerrada sobre esos dos valores.
        """
        base = super().get_form(request, obj, **kwargs)
        editor = request.user

        class FormSeguro(base):
            def __init__(self, *args, **kw):
                super().__init__(*args, **kw)
                # Se anota acá, antes de que `clean` modifique nada, si la persona era superusuario activo.
                self._era_superusuario_activo = bool(obj is not None and obj.pk and obj.is_superuser and obj.is_active)
                if not editor.is_superuser:
                    # Solo se ofrecen permisos y grupos que el editor puede dar.
                    if 'user_permissions' in self.fields:
                        self.fields['user_permissions'].queryset = permisos_propios(editor).select_related('content_type')
                    if 'groups' in self.fields:
                        self.fields['groups'].queryset = grupos_otorgables(editor)

            # Al limpiar permisos y grupos se agregan los que la persona ya tenía y el editor no puede dar.
            def clean_user_permissions(self):
                nuevos = self.cleaned_data['user_permissions']
                if editor.is_superuser:
                    return nuevos
                return _conservar_ajenos(editor, obj, 'user_permissions', permisos_propios(editor), nuevos, Permission)

            def clean_groups(self):
                nuevos = self.cleaned_data['groups']
                if editor.is_superuser:
                    return nuevos
                return _conservar_ajenos(editor, obj, 'groups', grupos_otorgables(editor), nuevos, Group)

            def clean(self):
                datos = super().clean()
                # Regla del último superusuario: no se lo puede desactivar ni sacarle la condición de superusuario.
                if self._era_superusuario_activo:
                    sigue_activo = datos.get('is_active', True)
                    sigue_super = datos.get('is_superuser', True)
                    if (not sigue_activo or not sigue_super) and not hay_otro_superusuario_activo([obj.pk]):
                        raise ValidationError('Es el último superusuario activo: no se lo puede desactivar ni dejar sin la condición '
                                              'de superusuario. Primero hay que haber otro superusuario activo.')
                return datos

        return FormSeguro

    # --- borrado -------------------------------------------------------------------------
    def _deja_sin_superusuarios(self, pks):
        """True si borrar los usuarios `pks` eliminaría a todos los superusuarios activos que quedan."""
        activos = set(User.objects.filter(pk__in=list(pks), is_superuser=True, is_active=True).values_list('pk', flat=True))
        return bool(activos) and not hay_otro_superusuario_activo(activos)

    # El borrado individual y el masivo ("acciones" del listado) tienen cada uno su control: ninguno puede vaciar los superusuarios.
    def delete_model(self, request, obj):
        if self._deja_sin_superusuarios([obj.pk]):
            self.message_user(request, 'No se puede borrar al último superusuario activo.', messages.ERROR)
            return
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        if self._deja_sin_superusuarios(queryset.values_list('pk', flat=True)):
            self.message_user(request, 'No se borró nada: entre los usuarios elegidos está el último superusuario activo.', messages.ERROR)
            return
        super().delete_queryset(request, queryset)


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdminSeguro(GroupAdmin):
    """Un grupo es un paquete de permisos: sin estas reglas se podría escalar privilegios editándolo."""

    def _es_mi_grupo(self, request, obj):
        """True si el editor (no superusuario) pertenece al grupo `obj`: no puede editarlo ni borrarlo."""
        return (obj is not None and not request.user.is_superuser
                and request.user.groups.filter(pk=obj.pk).exists())

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._es_mi_grupo(request, obj)

    def _tiene_permisos_ajenos(self, request, obj):
        """True si el grupo `obj` incluye permisos que el editor (no superusuario) no tiene."""
        return (obj is not None and not request.user.is_superuser
                and obj.permissions.exclude(pk__in=permisos_propios(request.user).values('pk')).exists())

    def has_delete_permission(self, request, obj=None):
        return (super().has_delete_permission(request, obj) and not self._es_mi_grupo(request, obj)
                and not self._tiene_permisos_ajenos(request, obj))

    def delete_queryset(self, request, queryset):
        if not request.user.is_superuser and any(self._tiene_permisos_ajenos(request, g) or self._es_mi_grupo(request, g)
                                                 for g in queryset):
            self.message_user(request, 'No se borró nada: entre los grupos elegidos hay alguno con permisos que no tenés '
                                       'o al que pertenecés.', messages.ERROR)
            return
        super().delete_queryset(request, queryset)

    def get_form(self, request, obj=None, **kwargs):
        """Igual que en el admin de usuarios: el editor solo ve permisos propios y no pierde, sin querer, los que no puede dar."""
        base = super().get_form(request, obj, **kwargs)
        editor = request.user

        class FormSeguro(base):
            def __init__(self, *args, **kw):
                super().__init__(*args, **kw)
                if not editor.is_superuser and 'permissions' in self.fields:
                    self.fields['permissions'].queryset = permisos_propios(editor).select_related('content_type')

            def clean_permissions(self):
                nuevos = self.cleaned_data['permissions']
                if editor.is_superuser:
                    return nuevos
                return _conservar_ajenos(editor, obj, 'permissions', permisos_propios(editor), nuevos, Permission)

        return FormSeguro
