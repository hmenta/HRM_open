import django.db.models.deletion
from django.db import migrations, models

MOTIVOS = [('Enfermedad', False), ('Atención de familiar', False), ('Examen / estudio', False), ('Mudanza', False),
           ('Trámite personal', False), ('Otros', True)]


def cargar_motivos(apps, schema_editor):
    """Carga la lista inicial de motivos. No toca las novedades que ya existen (quedan sin motivo)."""
    Motivo = apps.get_model('employees', 'NoveltyReason')
    for nombre, pide_detalle in MOTIVOS:
        if not Motivo.objects.filter(name__iexact=nombre).exists():
            Motivo.objects.create(name=nombre, requires_detail=pide_detalle)


class Migration(migrations.Migration):

    dependencies = [
        ('employees', '0023_feriados'),
    ]

    operations = [
        migrations.CreateModel(
            name='NoveltyReason',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100, unique=True, verbose_name='Motivo')),
                ('active', models.BooleanField(default=True, help_text='Los motivos inactivos no se ofrecen para cargas nuevas, pero las novedades viejas los conservan.', verbose_name='Activo')),
                ('requires_detail', models.BooleanField(default=False, help_text='Por ejemplo «Otros»: obliga a escribir el detalle de la novedad.', verbose_name='Pide detalle')),
            ],
            options={
                'verbose_name': 'Motivo de novedad',
                'verbose_name_plural': 'Motivos de novedad',
                'ordering': ['name'],
            },
        ),
        migrations.AddField(
            model_name='attendancerecord',
            name='reason',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='records', to='employees.noveltyreason', verbose_name='Motivo'),
        ),
        migrations.AddField(
            model_name='attendancerecord',
            name='reason_detail',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Detalle del motivo'),
        ),
        migrations.RunPython(cargar_motivos, migrations.RunPython.noop),
    ]
