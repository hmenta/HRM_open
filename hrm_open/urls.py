"""Mapa principal de URL del sistema de RRHH «Chronon RH».

Acá solo se enganchan las piezas: el ingreso (accounts), el admin de Django, la entrega protegida de
archivos subidos, y las URL de cada app (recruitment, core y employees). El prefijo público del módulo
(por ejemplo /rrhh/) no va en estas rutas: lo agrega FORCE_SCRIPT_NAME en hrm_open/settings.py.
"""
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from accounts.views import LoginSeguro
from employees.views import media_view

# Textos del encabezado y la portada del panel de administración de Django.
admin.site.site_header = 'Recursos Humanos · Administración'
admin.site.site_title = 'RRHH Cronon'
admin.site.index_title = 'Administración'

# El orden importa: Django toma la primera ruta que coincide. Las de 'admin/login/' y 'admin/' van en ese orden
# para que el ingreso del admin se desvíe antes de que lo atienda el admin de Django.
urlpatterns = [
    # El ingreso al panel de administración pasa por la misma pantalla de ingreso (con freno a los intentos de clave)
    path('admin/login/', RedirectView.as_view(pattern_name='login', query_string=True)),
    path('admin/', admin.site.urls),

    # Autenticación
    path('accounts/login/', LoginSeguro.as_view(), name='login'),
    path('accounts/logout/', auth_views.LogoutView.as_view(), name='logout'),

    # Archivos subidos: solo con sesión iniciada (no se publican como archivos estáticos)
    path('media/<path:path>', media_view, name='media'),

    # Reclutamiento (búsquedas, postulantes y tablero de selección)
    path('recruitment/', include('recruitment.urls')),

    # Descripción y valuación de puestos (todos con sesión) y Compensaciones (permiso compensaciones.ver_compensaciones)
    path('puestos/', include('puestos.urls')),
    path('compensaciones/', include('compensaciones.urls')),

    # Reportes (permiso core.view_reports)
    path('', include('core.urls')),

    # El resto de las pantallas está en la app 'employees'
    path('', include('employees.urls')),
]
