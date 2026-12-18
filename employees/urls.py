"""Rutas de la app «employees» (el proyecto las incluye en su urls.py).

Se agrupan por tema: legajos y sus secciones, novedades/viáticos, certificados de ausencia, importación desde CSV y
carga masiva de recibos. Los `name=` son los que usan las plantillas con {% url %}.
"""
from django.urls import path

from puestos import views_legajo

from . import import_views, recibos_views, views

urlpatterns = [
    path('', views.dashboard_view, name='dashboard'),

    # Legajos
    path('employees/', views.employee_list_view, name='employee_list'),
    path('employees/exportar/', views.employee_export_view, name='employee_export'),
    path('employees/nuevo/', views.employee_create_view, name='employee_create'),
    path('employees/editar/<int:pk>/', views.employee_update_view, name='employee_update'),
    path('employee/<int:pk>/', views.employee_detail_view, name='employee_detail'),
    path('employee/<int:pk>/reingreso/', views.employee_rehire_view, name='employee_rehire'),
    # Competencias del legajo: único POST (asignar/cambiar puesto y guardar evaluaciones); la pantalla es la sección «competencias»
    path('employee/<int:pk>/competencias/guardar/', views_legajo.guardar, name='employee_competencias_guardar'),
    # Secciones de la ficha (misma vista que el detalle; el <slug> elige la pestaña): familia, formacion, documentos, recibos, asistencia, licencias, viaticos, casos, puestos,
    # reservado, sistema, competencias
    path('employee/<int:pk>/<slug:seccion>/', views.employee_detail_view, name='employee_section'),

    # Novedades de asistencia y viáticos (todo el personal)
    path('novedades/', views.attendance_list_view, name='attendance_list'),
    path('novedades/cargar/', views.novedades_cargar_view, name='attendance_load'),
    path('novedades/cargar/fila/', views.novedades_cargar_fila_view, name='attendance_load_row'),
    path('viaticos/', views.expense_list_view, name='expense_list'),

    # Certificados de ausencia
    path('absences/', views.absence_list_view, name='absence_list'),
    path('absences/create/', views.absence_create_view, name='absence_create'),
    path('absences/<int:pk>/editar/', views.absence_update_view, name='absence_update'),
    path('absences/<int:pk>/borrar/', views.absence_delete_view, name='absence_delete'),

    # Importación de datos desde CSV (flujo: subir -> asignar columnas -> revisar -> aplicar -> resultado)
    path('importar/', import_views.importar_inicio, name='import_home'),
    path('importar/subir/', import_views.importar_subir, name='import_upload'),
    path('importar/plantilla/<str:kind>.csv', import_views.importar_plantilla, name='import_template'),
    path('importar/<uuid:pk>/columnas/', import_views.importar_columnas, name='import_columns'),
    path('importar/<uuid:pk>/revisar/', import_views.importar_revisar, name='import_review'),
    path('importar/<uuid:pk>/aplicar/', import_views.importar_aplicar, name='import_apply'),
    path('importar/<uuid:pk>/resultado/', import_views.importar_resultado, name='import_result'),
    path('importar/<uuid:pk>/errores.csv', import_views.importar_errores_csv, name='import_errors'),
    path('importar/<uuid:pk>/cancelar/', import_views.importar_cancelar, name='import_cancel'),

    # Carga masiva de recibos de sueldo (employees.add_payslip + employees.view_payslips)
    # Flujo: subir -> revisar a quién se asigna cada archivo -> confirmar -> aplicar -> resultado
    path('recibos/cargar/', recibos_views.carga_inicio, name='payslip_load_home'),
    path('recibos/cargar/subir/', recibos_views.carga_subir, name='payslip_load_upload'),
    path('recibos/cargar/<uuid:pk>/revisar/', recibos_views.carga_revisar, name='payslip_load_review'),
    path('recibos/cargar/<uuid:pk>/confirmar/', recibos_views.carga_confirmar, name='payslip_load_confirm'),
    path('recibos/cargar/<uuid:pk>/aplicar/', recibos_views.carga_aplicar, name='payslip_load_apply'),
    path('recibos/cargar/<uuid:pk>/resultado/', recibos_views.carga_resultado, name='payslip_load_result'),
    path('recibos/cargar/<uuid:pk>/cancelar/', recibos_views.carga_cancelar, name='payslip_load_cancel'),
]
