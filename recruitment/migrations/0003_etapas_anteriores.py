from django.db import migrations

# La primera versión del módulo usaba las etapas «entrevista» y «descartado», que ya no existen.
EQUIVALENCIAS = {"entrevista": "entrevista_1", "descartado": "no_aplica"}


def convertir(apps, schema_editor):
    Application = apps.get_model("recruitment", "Application")
    StageLog = apps.get_model("recruitment", "StageLog")
    for viejo, nuevo in EQUIVALENCIAS.items():
        Application.objects.filter(stage=viejo).update(stage=nuevo)
        StageLog.objects.filter(to_stage=viejo).update(to_stage=nuevo)
        StageLog.objects.filter(from_stage=viejo).update(from_stage=nuevo)


class Migration(migrations.Migration):
    dependencies = [("recruitment", "0002_alter_application_stage_alter_stagelog_to_stage")]
    operations = [migrations.RunPython(convertir, migrations.RunPython.noop)]
