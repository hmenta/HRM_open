from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from accounts.views import LoginSeguro
from employees.views import media_view

admin.site.site_header = 'Recursos Humanos · Administración'
admin.site.site_title = 'RRHH Cronon'
admin.site.index_title = 'Administración'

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

    # Reportes (permiso core.view_reports)
    path('', include('core.urls')),

    # El resto de las pantallas está en la app 'employees'
    path('', include('employees.urls')),
]
