from django.contrib import admin
from django.urls import path, include

from employees.views import (
    dashboard_view,
    employee_list_view,
    employee_create_view,
    employee_update_view,
    employee_detail_view,
)
from recruitment.views import portal_apply, portal_thanks

from django.contrib.auth import views as auth_views

from accounts.views import (
    user_list_view,
    user_create_view,
    user_update_view,
    user_toggle_active_view,
)
from core.media_views import (
    absence_document_view,
    company_logo_view,
    employee_document_view,
    employee_photo_view,
)

urlpatterns = [
    path('admin/', admin.site.urls),

    # Autenticación
    path('accounts/login/', auth_views.LoginView.as_view(template_name='accounts/login.html'), name='login'),
    path('accounts/logout/', auth_views.LogoutView.as_view(), name='logout'),

    path(
        'password-reset/',
        auth_views.PasswordResetView.as_view(
            template_name='accounts/password_reset_form.html',
            email_template_name='accounts/password_reset_email.html',
            subject_template_name='accounts/password_reset_subject.txt',
            success_url='/password-reset/done/',
        ),
        name='password_reset',
    ),
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(
            template_name='accounts/password_reset_done.html',
        ),
        name='password_reset_done',
    ),
    path(
        'reset/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='accounts/password_reset_confirm.html',
            success_url='/reset/done/',
        ),
        name='password_reset_confirm',
    ),
    path(
        'reset/done/',
        auth_views.PasswordResetCompleteView.as_view(
            template_name='accounts/password_reset_complete.html',
        ),
        name='password_reset_complete',
    ),

    path('', dashboard_view, name='dashboard'),

    path('users/', user_list_view, name='user_list'),
    path('users/nuevo/', user_create_view, name='user_create'),
    path('users/editar/<int:pk>/', user_update_view, name='user_update'),
    path('users/<int:pk>/toggle-activo/', user_toggle_active_view, name='user_toggle_active'),

    path('employees/', employee_list_view, name='employee_list'),
    path('employees/nuevo/', employee_create_view, name='employee_create'),
    path('employees/editar/<int:pk>/', employee_update_view, name='employee_update'),
    path('employees/ver/<int:pk>/', employee_detail_view, name='employee_detail'),

    path('recruitment/', include('recruitment.urls')),

    # Portal público de candidatos (frontend separado del HRM)
    path('empleo/', portal_apply, name='empleo_apply'),
    path('empleo/gracias/', portal_thanks, name='empleo_thanks'),

    path('', include('accounts.urls')),
    path('', include('core.urls')),
    path('', include('employees.urls')),

    # Archivos MEDIA protegidos (no exponer /media/ en crudo)
    path('files/logo/', company_logo_view, name='company_logo'),
    path('files/employees/<int:pk>/photo/', employee_photo_view, name='employee_photo'),
    path('files/documents/<int:pk>/', employee_document_view, name='employee_document'),
    path('files/absences/documents/<int:pk>/', absence_document_view, name='absence_document'),
]
