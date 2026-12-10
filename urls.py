from django.contrib import admin
from django.urls import path, include

from django.conf import settings
from django.conf.urls.static import static

from employees.views import (
    dashboard_view, 
    employee_list_view, 
    employee_create_view, 
    employee_update_view, 
    employee_detail_view,  # <-- Importar vista
)

from accounts.views import (user_list_view)

from django.contrib.auth import views as auth_views
from django.urls import path
from . import views

app_name = 'accounts'

urlpatterns = [
    path('admin/', admin.site.urls),

    # Todas las rutas de autenticación y recupero viven en accounts/urls.py bajo /accounts/
    path('accounts/', include('accounts.urls')),

    # Rutas principales del sistema
    path('', dashboard_view, name='dashboard'),
    path('employees/', employee_list_view, name='employee_list'),
    path('employees/nuevo/', employee_create_view, name='employee_create'),
    path('employees/editar/<int:pk>/', employee_update_view, name='employee_update'),
    path('employees/ver/<int:pk>/', employee_detail_view, name='employee_detail'),
    path('recruitment/', include('recruitment.urls')),
]

# ... Otras rutas y configuraciones ...

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)