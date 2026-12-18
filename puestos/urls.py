"""URLs del módulo Puestos (descripción y valuación de puestos, diccionario de competencias).

Ver: cualquier usuario con sesión. Alta, edición, borrado e importación: permisos estándar de `puestos` (ver puestos/views.py).
Las rutas fijas van antes que las de `<pk>` para que no se confundan."""
from django.urls import path

from . import views

app_name = 'puestos'

urlpatterns = [
    path('', views.lista, name='lista'),
    path('nuevo/', views.nuevo, name='nuevo'),
    path('importar/', views.importar, name='importar'),
    path('competencias/', views.competencias, name='competencias'),
    path('competencias/<int:pk>/editar/', views.competencia_editar, name='competencia_editar'),
    path('<int:pk>/', views.detalle, name='detalle'),
    path('<int:pk>/editar/', views.editar, name='editar'),
    path('<int:pk>/borrar/', views.borrar, name='borrar'),
]
