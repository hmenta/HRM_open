"""Los puestos ya asignados (desde Competencias) entran al registro de cambios y pasan al texto del legajo."""
from django.db import migrations


def cargar(apps, schema_editor):
    PuestoAsignado = apps.get_model('puestos', 'PuestoAsignado')
    CambioPuesto = apps.get_model('puestos', 'CambioPuesto')
    Employee = apps.get_model('employees', 'Employee')
    db = schema_editor.connection.alias
    for a in PuestoAsignado.objects.using(db).select_related('puesto', 'employee', 'actualizado_por'):
        if CambioPuesto.objects.using(db).filter(employee_id=a.employee_id).exists():
            continue
        texto = a.puesto.nombre[:100]
        escrito = a.employee.position or ''
        u = a.actualizado_por
        CambioPuesto.objects.using(db).create(
            employee_id=a.employee_id, tipo='alta', nuevo_id=a.puesto_id, nuevo_nombre=a.puesto.nombre, desde=a.desde,
            anterior_nombre=escrito if escrito != texto else '', origen='Competencias', registrado=a.actualizado, usuario=u,
            usuario_nombre=(f'{u.first_name} {u.last_name}'.strip() or u.username)[:150] if u else '')
        Employee.objects.using(db).filter(pk=a.employee_id).update(position=texto)


class Migration(migrations.Migration):

    dependencies = [('puestos', '0002_cambios_de_puesto')]

    operations = [migrations.RunPython(cargar, migrations.RunPython.noop)]
