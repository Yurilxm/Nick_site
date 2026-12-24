import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from pedidos.models import Pagamento
from pedidos.services.pagamento_service import gateway
from pedidos.services.status_pagamento_service import aplicar_status_mercadopago

logger = logging.getLogger(__name__)

# Tempo para o aviso de um pagamento feito no último minuto chegar.
TOLERANCIA = timedelta(minutes=5)


def expirar_pix_vencidos(limite=50):
    """
    Encerra PIX vencidos e devolve o estoque. Pode rodar quantas vezes for preciso.

    Consulta o Mercado Pago antes: se o cliente pagou e o webhook se perdeu, o pedido
    é confirmado em vez de expirado. Se a API falhar, nada muda até a próxima rodada.
    """
    agora = timezone.now()
    # PIX antigos não têm pix_expira_em: usa a data de criação.
    sem_data = agora - timedelta(minutes=settings.PIX_EXPIRACAO_MINUTOS) - TOLERANCIA
    vencidos = Pagamento.objects.filter(metodo="pix", status="pendente").filter(
        Q(pix_expira_em__lt=agora - TOLERANCIA) | Q(pix_expira_em__isnull=True, criado_em__lt=sem_data)
    ).order_by("id")[:limite]

    resultado = {"expirados": 0, "pagos": 0, "adiados": 0}
    for pagamento in vencidos:
        try:
            status = gateway.consultar_status(pagamento.transaction_id)
            if status == "pending":
                status = gateway.cancelar(pagamento.transaction_id)
            if status == "approved":
                aplicar_status_mercadopago(pagamento, status)
                resultado["pagos"] += 1
            elif status in ("cancelled", "rejected", "refunded", "charged_back"):
                aplicar_status_mercadopago(pagamento, "cancelled", status_cancelado="expirado")
                resultado["expirados"] += 1
            else:
                resultado["adiados"] += 1
        except Exception:
            logger.exception(f"Falha ao expirar pagamento {pagamento.pk}")
            resultado["adiados"] += 1
    return resultado
