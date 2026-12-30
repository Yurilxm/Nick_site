import json
import hmac
import hashlib
import logging
from django.http import HttpResponse
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.db import transaction
from pedidos.models import Pagamento
from pedidos.services.status_pagamento_service import aplicar_status_mercadopago

logger = logging.getLogger(__name__)


def _get_mercadopago_sdk():
    """
    Inicializa o SDK do Mercado Pago de forma preguiçosa (lazy).
    Evita falhas na importação do módulo quando a variável de ambiente
    não está definida (ex.: testes, desenvolvimento sem credenciais).
    """
    access_token = getattr(settings, "MERCADO_PAGO_ACCESS_TOKEN", None)
    if not access_token:
        logger.warning("MERCADO_PAGO_ACCESS_TOKEN não configurado; webhook não poderá consultar pagamentos.")
        return None
    import mercadopago
    return mercadopago.SDK(access_token)


def _validar_assinatura(request):
    """
    Valida a assinatura HMAC-SHA256 do webhook do MercadoPago.

    O uso de @csrf_exempt neste endpoint é intencional e seguro:
    webhooks são chamadas server-to-server — o servidor do MercadoPago
    não possui nem envia token CSRF. A proteção equivalente é feita aqui
    via validação de assinatura HMAC, conforme documentação oficial:
    https://www.mercadopago.com.br/developers/pt/docs/your-integrations/notifications/webhooks

    Qualquer requisição com assinatura inválida ou ausente retorna HTTP 400.
    """
    secret = getattr(settings, "MERCADO_PAGO_WEBHOOK_SECRET", None)
    if not secret:
        logger.warning("MERCADO_PAGO_WEBHOOK_SECRET não configurado; rejeitando webhook.")
        return False

    x_signature = request.headers.get("x-signature", "")
    x_request_id = request.headers.get("x-request-id", "")
    data_id = request.GET.get("data.id", "")

    # Header no formato "ts=....,v1=...."
    partes = dict(
        parte.strip().split("=", 1) for parte in x_signature.split(",") if "=" in parte
    )
    ts = partes.get("ts", "")
    hash_recebido = partes.get("v1", "")

    if not (hash_recebido and ts and data_id):
        logger.warning("Webhook sem ts/v1 em x-signature ou sem data.id; rejeitando.")
        return False

    # Manifest da documentação: id (minúsculo), request-id (se enviado) e ts.
    manifest = f"id:{data_id.lower()};"
    if x_request_id:
        manifest += f"request-id:{x_request_id};"
    manifest += f"ts:{ts};"

    expected = hmac.new(
        secret.encode("utf-8"),
        manifest.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected.encode(), hash_recebido.encode())


# @csrf_exempt é necessário: webhooks são chamadas server-to-server sem token CSRF.
# A segurança é garantida pela validação HMAC em _validar_assinatura().
@csrf_exempt
@require_POST
def webhook_mercadopago(request):
    if not _validar_assinatura(request):
        logger.warning("Webhook Mercado Pago: assinatura inválida ou ausente.")
        return HttpResponse(status=400)

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        logger.warning("Webhook Mercado Pago: body JSON inválido.")
        return HttpResponse(status=400)

    # Prefere o id da URL, que é o coberto pela assinatura.
    corpo = data.get("data") if isinstance(data, dict) else None
    payment_id = request.GET.get("data.id") or (corpo.get("id") if isinstance(corpo, dict) else None)

    if not payment_id:
        logger.warning("Webhook Mercado Pago: payment_id ausente no payload.")
        return HttpResponse(status=400)

    sdk = _get_mercadopago_sdk()
    if sdk is None:
        # Sem SDK configurado, não conseguimos confirmar o pagamento
        # Retornamos 200 para não fazer o MP reenviar indefinidamente,
        # mas logamos o erro para investigação manual.
        logger.error(f"Webhook Mercado Pago: SDK não disponível; payment_id={payment_id} não processado.")
        return HttpResponse(status=200)

    # Busca o pagamento no Mercado Pago para obter status atualizado
    try:
        payment_info = sdk.payment().get(payment_id)
        resposta = payment_info["response"]
        status_mp = resposta["status"]
        http = payment_info.get("status", 200)
    except Exception as e:
        logger.exception(f"Erro ao consultar pagamento {payment_id} no Mercado Pago: {e}")
        return HttpResponse(status=500)

    # O SDK não lança exceção em erro HTTP. Responder 200 faria o Mercado Pago não
    # reenviar o aviso. No 404 (ex.: simulação do painel) não há o que reenviar.
    if http >= 400 and http != 404:
        logger.error(f"Webhook Mercado Pago: consulta ao pagamento {payment_id} respondeu HTTP {http}")
        return HttpResponse(status=500)

    # Idempotência: busca nosso registro de pagamento pelo transaction_id
    # Usa select_for_update para evitar race condition entre webhooks simultâneos
    try:
        with transaction.atomic():
            pagamento = Pagamento.objects.select_for_update().filter(
                transaction_id=payment_id
            ).first()

            if not pagamento:
                if status_mp == "approved":
                    # Cobrança feita cuja resposta se perdeu: alguém precisa conferir ou estornar.
                    referencia = str(resposta.get("external_reference") or "")
                    logger.error(
                        f"Webhook Mercado Pago: pagamento aprovado sem registro local, "
                        f"pedido={referencia if referencia.isdigit() else '?'}, payment_id={payment_id}"
                    )
                else:
                    logger.warning(f"Webhook Mercado Pago: pagamento não encontrado localmente (payment_id={payment_id})")
                return HttpResponse(status=200)

            # Processa a mudança de status
            aplicar_status_mercadopago(pagamento, status_mp)

    except Exception as e:
        logger.exception(f"Erro ao processar webhook do pagamento {payment_id}: {e}")
        return HttpResponse(status=500)

    return HttpResponse(status=200)
