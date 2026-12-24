import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from pedidos.models import Pagamento, Pedido
from pedidos.services.pagamento_service import gateway
from pedidos.services.pedido_service import cancelar_pedido_sem_pagamento
from pedidos.services.status_pagamento_service import AGUARDANDO, aplicar_status_mercadopago

logger = logging.getLogger(__name__)

# Tempo para o aviso de um pagamento feito no último minuto chegar.
TOLERANCIA = timedelta(minutes=5)


def encerrar_pagamento(pagamento, status_cancelado):
    """Cancela no Mercado Pago uma cobrança ainda não paga e aplica o resultado no pedido."""
    status = gateway.consultar_status(pagamento.transaction_id)
    if status == "pending":
        status = gateway.cancelar(pagamento.transaction_id)
    if status == "approved":
        aplicar_status_mercadopago(pagamento, status)
        return "pagos"
    if status in ("cancelled", "rejected", "refunded", "charged_back"):
        aplicar_status_mercadopago(pagamento, "cancelled", status_cancelado=status_cancelado)
        return "expirados"
    return "adiados"


def liberar_cupom_reservado(usuario, cupom):
    """
    Cliente gerou um Pix com cupom e mudou de ideia (outra forma de pagamento, outro
    carrinho): cancela a cobrança anterior para o cupom valer só na nova, nunca nas duas.
    Se a anterior já tinha sido paga, devolve esse pedido.
    """
    reservados = Pedido.objects.filter(usuario=usuario, cupom=cupom, status__in=AGUARDANDO)
    for pedido in reservados:
        pendentes = list(pedido.pagamentos.filter(status="pendente"))
        if not pendentes:
            cancelar_pedido_sem_pagamento(pedido)
        for pagamento in pendentes:
            try:
                if encerrar_pagamento(pagamento, "cancelado") == "pagos":
                    return pedido
            except Exception:
                # Continua reservado; criar_pedido() recusa o cupom com uma mensagem clara.
                logger.exception(f"Falha ao encerrar pagamento {pagamento.pk} para liberar o cupom")
    return None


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
            resultado[encerrar_pagamento(pagamento, "expirado")] += 1
        except Exception:
            logger.exception(f"Falha ao expirar pagamento {pagamento.pk}")
            resultado["adiados"] += 1
    return resultado
