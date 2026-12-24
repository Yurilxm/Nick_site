"""Único lugar que traduz o status do Mercado Pago para pagamento, pedido e estoque."""
import logging

from django.db import transaction

from carrinho.models import Carrinho
from pedidos.models import STATUS_ENCERRADO as ENCERRADO, Pagamento, Pedido
from pedidos.services.pedido_service import (
    cancelar_pedido_sem_pagamento,
    liberar_estoque_pedido,
    reservar_estoque_novamente,
)

logger = logging.getLogger(__name__)

ESTORNADO = ("cancelled", "refunded", "charged_back", "chback_pending")
AGUARDANDO = ("criado", "aguardando_pagamento")


@transaction.atomic
def aplicar_status_mercadopago(pagamento, status_mp, status_cancelado="cancelado"):
    """
    Aplica um status consultado no Mercado Pago. Repetir a chamada não tem efeito.
    Retorna True se algo mudou.
    """
    pagamento = Pagamento.objects.select_for_update().get(pk=pagamento.pk)
    pedido = Pedido.objects.select_for_update().get(pk=pagamento.pedido_id)

    if status_mp == "approved":
        if pagamento.status == "aprovado":
            return False
        _mudar_pagamento(pagamento, "aprovado")
        if pedido.status in ENCERRADO:
            # Pagou depois de expirar: o dinheiro entrou, então o pedido volta a valer.
            reservar_estoque_novamente(pedido)
            if pedido.cupom_em_outro_pedido():
                # O cupom liberado já foi usado de novo. O pagamento não pode ser recusado por isso.
                logger.warning(f"Pedido {pedido.id} pago após expirar com cupom já usado em outro pedido")
                pedido.cupom = None
        if pedido.status in AGUARDANDO + ENCERRADO:
            pedido.status = "pago"
            pedido.save(update_fields=["status", "cupom"])
            carrinho = Carrinho.objects.filter(usuario=pedido.usuario_id, ativo=True).first() if pedido.usuario_id else None
            if carrinho:
                carrinho.itens.all().delete()
        logger.info(f"Pedido {pedido.id} pago")
        return True

    if status_mp == "rejected":
        if pagamento.status != "pendente":
            return False
        _mudar_pagamento(pagamento, "recusado")
        cancelar_pedido_sem_pagamento(pedido)
        return True

    if status_mp in ESTORNADO:
        if pagamento.status == "recusado":
            return False
        _mudar_pagamento(pagamento, "recusado")
        if pedido.status not in ENCERRADO:
            liberar_estoque_pedido(pedido)
            pedido.status = status_cancelado
            pedido.save(update_fields=["status"])
        logger.warning(f"Pedido {pedido.id} {pedido.status} (Mercado Pago: {status_mp}); estoque liberado")
        return True

    return False  # pending, in_process, in_mediation: aguarda


def _mudar_pagamento(pagamento, status):
    pagamento.status = status
    pagamento.save(update_fields=["status"])
