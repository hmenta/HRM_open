from django.urls import path
from django.contrib.auth import views as auth_views
from . import views

app_name = 'accounts'

urlpatterns = [
    path('users/', views.user_list_view, name='user_list'),
    path('users/nuevo/', views.user_create_view, name='user_create'),
    path('users/editar/<int:pk>/', views.user_update_view, name='user_update'),
    path('users/<int:pk>/toggle-activo/', views.user_toggle_active_view, name='user_toggle_active'),

    path(
        'login/',
        auth_views.LoginView.as_view(template_name='accounts/login.html'),
        name='login',
    ),
    path(
        'logout/',
        auth_views.LogoutView.as_view(),
        name='logout',
    ),

    # 1. Solicitar recupero por correo -> /accounts/password-reset/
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

    # 2. Aviso de correo enviado -> /accounts/password-reset/done/
    path(
        'password-reset/done/',
        auth_views.PasswordResetDoneView.as_view(
            template_name='accounts/password_reset_done.html',
        ),
        name='password_reset_done',
    ),

    # 3. Cambio de contraseña desde el enlace -> /accounts/reset/<uidb64>/<token>/
    path(
        'reset/<uidb64>/<token>/',
        auth_views.PasswordResetConfirmView.as_view(
            template_name='accounts/password_reset_confirm.html',
            success_url='/reset/done/',
        ),
        name='password_reset_confirm',
    ),

    # 4. Contraseña cambiada con éxito -> /accounts/reset/done/
    path(
        'reset/done/',
        auth_views.PasswordResetCompleteView.as_view(
            template_name='accounts/password_reset_complete.html',
        ),
        name='password_reset_complete',
    ),
]
