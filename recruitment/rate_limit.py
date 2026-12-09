"""Rate limiting simple para el portal público (cache de Django)."""

from django.core.cache import cache


PORTAL_IP_LIMIT = 10          # postulaciones por IP
PORTAL_EMAIL_LIMIT = 5        # por email
PORTAL_WINDOW_SECONDS = 3600  # 1 hora


def _client_ip(request) -> str:
    forwarded = (request.META.get('HTTP_X_FORWARDED_FOR') or '').split(',')[0].strip()
    return forwarded or request.META.get('REMOTE_ADDR') or 'unknown'


def portal_is_rate_limited(request, email: str = '') -> tuple[bool, str]:
    """
    Devuelve (limited, message).
    Cuenta intentos POST exitosos/intentados por IP y por email.
    """
    ip = _client_ip(request)
    ip_key = f'rl:portal:ip:{ip}'
    ip_count = cache.get(ip_key, 0)
    if ip_count >= PORTAL_IP_LIMIT:
        return True, 'Demasiadas postulaciones desde esta red. Probá más tarde.'

    email_norm = (email or '').strip().lower()
    if email_norm:
        email_key = f'rl:portal:email:{email_norm}'
        email_count = cache.get(email_key, 0)
        if email_count >= PORTAL_EMAIL_LIMIT:
            return True, 'Este email ya envió demasiadas postulaciones. Probá más tarde.'

    return False, ''


def portal_hit(request, email: str = '') -> None:
    """Incrementa contadores tras un intento de postulación."""
    ip = _client_ip(request)
    ip_key = f'rl:portal:ip:{ip}'
    cache.set(ip_key, cache.get(ip_key, 0) + 1, PORTAL_WINDOW_SECONDS)

    email_norm = (email or '').strip().lower()
    if email_norm:
        email_key = f'rl:portal:email:{email_norm}'
        cache.set(email_key, cache.get(email_key, 0) + 1, PORTAL_WINDOW_SECONDS)
