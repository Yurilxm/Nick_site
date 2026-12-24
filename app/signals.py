import logging

from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from site_nick.client_ip import obter_ip

logger = logging.getLogger('app.security')


@receiver(user_login_failed)
def registrar_falha_login(sender, request=None, **kwargs):
    """Registra falhas da loja e do /admin/ sem gravar o e-mail nem a senha digitados."""
    ip = obter_ip(request) if request else 'desconhecido'
    path = request.path if request else '-'
    logger.warning(f'Falha de login: ip={ip}, path={path}')


@receiver(user_logged_in)
def registrar_login_equipe(sender, request, user, **kwargs):
    if user.is_staff:
        logger.warning(f'Login de equipe: user={user.pk}, ip={obter_ip(request)}')
