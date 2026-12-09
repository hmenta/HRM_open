"""Datos: marca qué tipos de novedad son licencias con certificado y qué significa cada uno (ausencia, llegada tarde,
retiro antes de hora), según cómo se usaron en el sistema anterior. Sin esto el formulario de certificados no ofrece tipos."""
from django.db import migrations


def configurar(apps, schema_editor):
    from employees.certificados import configurar_tipos
    configurar_tipos(apps.get_model('employees', 'LeaveType'), apps.get_model('employees', 'AttendanceRecord'))


class Migration(migrations.Migration):
    dependencies = [('employees', '0018_certificados_y_novedades')]
    operations = [migrations.RunPython(configurar, migrations.RunPython.noop)]
