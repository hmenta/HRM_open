"""URL de los reportes (pantalla y descarga en Excel). Se incluyen desde hrm_open/urls.py."""
from django.urls import path

from . import views

urlpatterns = [
    path('reportes/', views.reportes_view, name='reports'),
    path('reportes/excel/', views.reportes_excel_view, name='reports_export'),
]
