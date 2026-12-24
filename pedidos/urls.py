from django.urls import path
from .views import (parcelas_cartao, pedido_confirmado, pagamento, meus_pedidos, verificar_pagamento, pedido_detalhe, salvar_endereco, health_check, live_orders, tarefa_expirar_pix)
from .webhooks.mercadopago_webhook import webhook_mercadopago
from .pdf import gerar_ficha_pdf

app_name = "pedidos"

urlpatterns = [
    path("pagamento/", pagamento, name="pagamento"),
    path("admin/pedido/<int:pedido_id>/pdf/", gerar_ficha_pdf, name="pedido_pdf"),
    path("webhook/mercadopago/", webhook_mercadopago, name="webhook_mercadopago"),
    path("pedido-confirmado/<int:pedido_id>/", pedido_confirmado, name="pedido_confirmado"),
    path("parcelas-cartao/", parcelas_cartao, name="parcelas_cartao"),
    path("meus-pedidos/", meus_pedidos, name="meus_pedidos"),
    path("verificar-pagamento/<int:pedido_id>/", verificar_pagamento, name="verificar_pagamento"),
    path("pedido/<int:pedido_id>/", pedido_detalhe, name="pedido_detalhe"),
    path("carrinho/salvar-endereco/", salvar_endereco, name="salvar_endereco"),
    # Health check / Keep-alive (público)
    path("health/", health_check, name="health_check"),
    path("tarefas/expirar-pix/", tarefa_expirar_pix, name="tarefa_expirar_pix"),
    # Live Orders Dashboard (apenas staff)
    path("admin/live-orders/", live_orders, name="live_orders"),
]
