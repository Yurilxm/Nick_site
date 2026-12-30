"""Verificações próprias do `manage.py check --deploy`."""
from django.conf import settings
from django.core.checks import Tags, Warning, register


@register(Tags.security, deploy=True)
def webhook_com_segredo(app_configs, **kwargs):
    if settings.ENVIRONMENT == "production" and not settings.MERCADO_PAGO_WEBHOOK_SECRET:
        return [Warning(
            "MERCADO_PAGO_WEBHOOK_SECRET vazio: todo aviso de pagamento será recusado.",
            hint="Copie a assinatura secreta do painel do Mercado Pago para o ambiente do servidor.",
            id="pedidos.W001",
        )]
    return []
