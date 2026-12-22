"""Asignar, cambiar o quitar el puesto de un colaborador: el ÚNICO lugar que lo hace.

Lo usan «Editar legajo», Competencias, el reingreso, la importación de legajos, el borrado de un puesto y /admin/. Cada llamada que
cambia algo deja una fila en `CambioPuesto` (el registro que se ve en «Historial de puestos») y copia el nombre del puesto en
`Employee.position`, que es el texto que muestran y buscan los listados, el Excel y la ficha.
"""
from django import forms
from django.db import transaction
from django.utils import timezone

from employees.models import Employee

from .models import CambioPuesto, Puesto, PuestoAsignado

LARGO_TEXTO = Employee._meta.get_field('position').max_length


class PuestoField(forms.ModelChoiceField):
    """Lista desplegable con los puestos del módulo Puestos, por nombre. Los que faltan describir se aclaran."""

    def __init__(self, **kwargs):
        kwargs.setdefault('queryset', Puesto.objects.order_by('nombre'))
        kwargs.setdefault('label', 'Puesto')
        kwargs.setdefault('widget', forms.Select(attrs={'class': 'form-select'}))
        kwargs.setdefault('error_messages', {'required': 'Elegí un puesto.', 'invalid_choice': 'Ese puesto no existe.'})
        super().__init__(**kwargs)

    def label_from_instance(self, puesto):
        area = f' · {puesto.area}' if puesto.area else ''
        return f'{puesto.nombre}{area}{" (pendiente de descripción)" if puesto.estado == Puesto.Estado.PENDIENTE else ""}'


def puesto_asignado(employee):
    """El PuestoAsignado del legajo o None (también para un legajo que todavía no se guardó)."""
    if not employee.pk:
        return None
    return PuestoAsignado.objects.select_related('puesto').filter(employee=employee).first()


def error_de_fecha(desde, ingreso):
    """Texto del problema de la fecha «desde», o '' si está bien. Puede ser futura solo si la persona todavía no ingresó."""
    if not desde:
        return ''
    if ingreso and desde < ingreso:
        return f'No puede ser anterior a la fecha de ingreso ({ingreso:%d/%m/%Y}).'
    if desde > max(timezone.localdate(), ingreso or timezone.localdate()):
        return 'No puede ser una fecha futura.'
    return ''


def falta_la_fecha(actual, puesto, desde):
    """La fecha es opcional la primera vez que se carga el puesto (puede no saberse). Al cambiar de puesto, o si ya había una, es
    obligatoria: así no se borra sin querer."""
    return bool(actual and puesto and not desde and (actual.puesto_id != puesto.pk or actual.desde))


@transaction.atomic
def asignar(employee, puesto, desde=None, usuario=None, origen=''):
    """Deja a `employee` en `puesto` desde `desde` (o sin puesto, si es None) y lo registra. Devuelve el CambioPuesto, o None si no
    había nada para cambiar. No valida la fecha: eso lo hace cada formulario."""
    Employee.objects.select_for_update().only('pk').get(pk=employee.pk)      # dos personas a la vez: de a una
    actual = puesto_asignado(employee)
    Tipo = CambioPuesto.Tipo
    if puesto is None:
        if actual is None:
            return None
        tipo, desde = Tipo.QUITA, None
    elif actual is None:
        tipo = Tipo.ALTA
    elif actual.puesto_id != puesto.pk:
        tipo = Tipo.CAMBIO
    elif actual.desde != desde:
        tipo = Tipo.FECHA
    else:
        return None
    texto = puesto.nombre[:LARGO_TEXTO] if puesto else ''
    # Sin puesto asignado puede haber uno escrito a mano (de antes de que se eligiera de la lista): queda como el anterior.
    escrito = Employee.objects.values_list('position', flat=True).get(pk=employee.pk) or ''
    cambio = CambioPuesto.objects.create(
        employee=employee, tipo=tipo, origen=origen,
        anterior=actual.puesto if actual else None, desde_anterior=actual.desde if actual else None,
        anterior_nombre=actual.puesto.nombre if actual else (escrito if escrito != texto else ''),
        nuevo=puesto, nuevo_nombre=puesto.nombre if puesto else '', desde=desde,
        usuario=usuario, usuario_nombre=(usuario.get_full_name() or usuario.get_username())[:150] if usuario else '')
    if puesto is None:
        actual.delete()
    else:
        PuestoAsignado.objects.update_or_create(employee=employee, defaults={
            'puesto': puesto, 'desde': desde, 'actualizado_por': usuario})
    Employee.objects.filter(pk=employee.pk).update(position=texto)
    employee.position = texto
    employee._state.fields_cache.pop('puesto_asignado', None)
    return cambio


@transaction.atomic
def borrar_puesto(puesto, usuario=None):
    """Borra el puesto dejando registrado, en cada legajo que lo tenía, que quedó sin puesto."""
    for asignacion in puesto.asignaciones.select_related('employee'):
        asignar(asignacion.employee, None, usuario=usuario, origen='Se borró el puesto')
    puesto.delete()
