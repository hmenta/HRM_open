"""Inicio de sesión con freno a los intentos de adivinar la clave.

Los intentos fallidos se cuentan en la caché de Django (en memoria del proceso, ver entrypoint.sh: por eso gunicorn corre con un
solo proceso) y se bloquea por usuario+IP y, con un umbral más alto, solo por IP. Los límites salen de LOGIN_MAX_INTENTOS y
LOGIN_BLOQUEO_SEG en hrm_open/settings.py. Cuando se bloquea se responde 429 con la misma pantalla de ingreso.
"""
from django.conf import settings
from django.contrib.auth.views import LoginView
from django.core.cache import cache


def ip_cliente(request):
    """IP real de quien consulta. El servidor web (nginx) agrega la IP que ve al final de X-Forwarded-For;
    se toma esa última, no la primera, porque la primera la puede inventar el cliente."""
    reenviada = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if reenviada:
        return reenviada.split(',')[-1].strip()[:45]
    return request.META.get('REMOTE_ADDR', '')[:45]


def _sumar(clave, segundos):
    """Suma 1 al contador de la caché. Si todavía no existe lo crea en 1 y le da `segundos` de vida (la duración del bloqueo)."""
    try:
        cache.incr(clave)
    except ValueError:
        cache.set(clave, 1, segundos)


class LoginSeguro(LoginView):
    """Pantalla de ingreso (también la usa el admin de Django, ver hrm_open/urls.py) con bloqueo temporal por intentos fallidos."""
    template_name = 'accounts/login.html'
    # Sin "redirect_authenticated_user": una persona sin permisos de administración que entra a /admin/ volvería
    # a esta pantalla con next=/admin/ y quedaría en un bucle de redirecciones.
    redirect_authenticated_user = False

    def _claves(self, request):
        """Claves de caché de los dos contadores: uno por IP+usuario (en minúsculas, para que «Ana» y «ana» cuenten igual) y uno solo por IP."""
        usuario = (request.POST.get('username') or '').strip().lower()[:150]
        ip = ip_cliente(request)
        return f'rrhh-login:{ip}:{usuario}', f'rrhh-login-ip:{ip}'

    def post(self, request, *args, **kwargs):
        """Antes de comprobar la clave, corta con 429 si el usuario superó el límite (o la IP, que admite 4 veces más porque puede ser una red compartida)."""
        por_usuario, por_ip = self._claves(request)
        if (cache.get(por_usuario, 0) >= settings.LOGIN_MAX_INTENTOS
                or cache.get(por_ip, 0) >= settings.LOGIN_MAX_INTENTOS * 4):
            minutos = max(1, settings.LOGIN_BLOQUEO_SEG // 60)
            contexto = self.get_context_data(form=self.get_form(), bloqueado=minutos)
            return self.render_to_response(contexto, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        """Clave o usuario incorrectos: cuenta el intento fallido en los dos contadores."""
        por_usuario, por_ip = self._claves(self.request)
        _sumar(por_usuario, settings.LOGIN_BLOQUEO_SEG)
        _sumar(por_ip, settings.LOGIN_BLOQUEO_SEG)
        return super().form_invalid(form)

    def form_valid(self, form):
        """Ingreso correcto: se borra el contador de ese usuario (el de la IP se deja vencer solo)."""
        cache.delete(self._claves(self.request)[0])
        return super().form_valid(form)
