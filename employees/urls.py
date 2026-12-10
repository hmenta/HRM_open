from django.urls import path

from . import views

urlpatterns = [
    # Nota: login/logout/admin viven solo en hrm_open.urls (evitar namespaces duplicados).
    path('absences/', views.absence_list_view, name='absence_list'),
    path('absences/create/', views.absence_create_view, name='absence_create'),
    path('export/employees/', views.export_employees_csv, name='export_employees_csv'),
    path('import/employees/', views.import_employees_csv, name='import_employees_csv'),
    path('import/employees/template/', views.download_employee_template, name='download_employee_template'),
    path('reports/', views.reports_view, name='reports'),
    path('payslips/', views.payslip_list_view, name='payslip_list'),
    path('payslips/cargar/', views.payslip_upload_view, name='payslip_upload'),
    path('payslips/carga-masiva/', views.payslip_bulk_upload_view, name='payslip_bulk_upload'),
    path('payslips/<int:pk>/ver/', views.payslip_view_file, name='payslip_view'),
    path('payslips/<int:pk>/descargar/', views.payslip_download, name='payslip_download'),
    path('payslips/<int:pk>/eliminar/', views.payslip_delete_view, name='payslip_delete'),

    # Rutas dinámicas (detalle alternativo por compatibilidad)
    path('employee/<int:pk>/', views.employee_detail_view, name='employee_detail_alt'),
    path('absences/<int:pk>/', views.absence_detail_view, name='absence_detail'),
    path('absences/<int:pk>/editar/', views.absence_update_view, name='absence_update'),
]