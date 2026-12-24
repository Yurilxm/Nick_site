"""Segundo fator (TOTP) para a equipe. Clientes não são afetados."""
import logging

import segno
from django.conf import settings
from django.http import JsonResponse
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.cache import never_cache
from django_otp import login as otp_login, match_token, user_has_device
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice
from django_ratelimit.decorators import ratelimit

from site_nick.client_ip import obter_ip

logger = logging.getLogger('app.security')

QTD_CODIGOS_RESERVA = 8


class ExigirMFAMiddleware:
    """
    Barra a equipe nas áreas administrativas até confirmar o segundo fator. Cobre
    também /pedidos/admin/, pois a equipe pode entrar pela tela de login da loja.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.ADMIN_MFA and self._precisa_confirmar(request):
            if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                return JsonResponse({'erro': 'Segundo fator necessário.'}, status=403)
            return redirect(f"{reverse('admin_mfa')}?{urlencode({'next': request.get_full_path()})}")
        return self.get_response(request)

    @staticmethod
    def _precisa_confirmar(request):
        if not request.path.startswith((reverse('admin:index'), '/pedidos/admin/')):
            return False
        if request.path in (reverse('admin_mfa'), reverse('admin:logout')):
            return False
        return request.user.is_authenticated and request.user.is_staff and not request.user.is_verified()


def _destino(request):
    url = request.POST.get('next') or request.GET.get('next') or ''
    if url_has_allowed_host_and_scheme(url, {request.get_host()}, require_https=request.is_secure()):
        return url
    return reverse('admin:index')


def _criar_codigos_reserva(user):
    device, _ = StaticDevice.objects.get_or_create(user=user, name='reserva')
    device.token_set.all().delete()
    codigos = [StaticToken.random_token() for _ in range(QTD_CODIGOS_RESERVA)]
    StaticToken.objects.bulk_create(StaticToken(device=device, token=c) for c in codigos)
    return codigos


@never_cache
@ratelimit(key='user_or_ip', rate='10/m', method='POST', block=True)
def mfa_view(request):
    user = request.user
    if not user.is_authenticated or not user.is_staff:
        return redirect_to_login(request.get_full_path(), reverse('admin:login'))

    destino = _destino(request)
    if user.is_verified():
        return redirect(destino)

    # Quem já tem dispositivo nunca volta à tela de cadastro: senão, bastaria a
    # senha para registrar um celular novo e pular o segundo fator.
    cadastrando = not user_has_device(user)
    codigo = request.POST.get('codigo', '').strip().replace(' ', '')
    contexto = {'next': destino, 'cadastrando': cadastrando}

    if cadastrando:
        device, _ = TOTPDevice.objects.get_or_create(user=user, name='admin', confirmed=False)
    if request.method == 'POST':
        if cadastrando:
            valido = device.verify_is_allowed()[0] and device.verify_token(codigo)
        else:
            device = match_token(user, codigo)
            valido = device is not None

        if valido:
            if cadastrando:
                device.confirmed = True
                device.save(update_fields=['confirmed'])
            otp_login(request, device)
            logger.warning(f'MFA confirmado: user={user.pk}, cadastro={cadastrando}, ip={obter_ip(request)}')
            if cadastrando:
                return render(request, 'admin/mfa.html', {**contexto, 'codigos': _criar_codigos_reserva(user)})
            return redirect(destino)

        logger.warning(f'MFA recusado: user={user.pk}, ip={obter_ip(request)}')
        contexto['erro'] = 'Código inválido. Aguarde alguns segundos e tente com um código novo.'

    if cadastrando:
        contexto['qr'] = segno.make(device.config_url).svg_data_uri(scale=5)
        contexto['chave'] = device.config_url.split('secret=')[1].split('&')[0]
    return render(request, 'admin/mfa.html', contexto)
