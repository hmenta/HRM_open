"""URLs del módulo Compensaciones (confidencial). Ver cualquier pantalla exige `compensaciones.ver_compensaciones`; las de edición,
además `compensaciones.editar_compensaciones` (decoradores en compensaciones/permisos.py). Sin permiso: 403."""
from django.urls import path

from . import views

app_name = 'compensaciones'

urlpatterns = [
    path('', views.inicio, name='inicio'),
    path('factores/', views.factores, name='factores'),
    path('ranking/', views.ranking, name='ranking'),
    path('bitacora/', views.bitacora, name='bitacora'),
    path('grado/<int:numero>/editar/', views.grado_editar, name='grado_editar'),
    path('parametros/editar/', views.parametros_editar, name='parametros_editar'),
    path('factores/editar/', views.factores_editar, name='factores_editar'),
]
