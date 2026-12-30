import hashlib
import json
import secrets
from datetime import timedelta
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required, permission_required
from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.models import Q
from django.utils import timezone
from carrinho.services import obter_carrinho
from carrinho.services.melhor_envio_service import calcular_frete_melhor_envio
from carrinho.views import registrar_frete, validar_e_limpar_frete
from site_nick.client_ip import obter_ip
from carrinho.models import Carrinho
from .models import Pagamento, Pedido
from pedidos.services.pedido_service import cancelar_pedido_sem_pagamento, criar_pedido, liberar_estoque_pedido
from pedidos.services.pagamento_service import (
    criar_pagamento_pix,
    criar_pagamento_boleto,
    criar_pagamento_cartao,
    valor_no_pix,
)
from pedidos.services.antifraude_service import validar_pedido_com_motivo
from pedidos.services.parcelamento_service import obter_parcelas
from pedidos.services.pagamento_expiracao_service import expirar_pix_vencidos, liberar_cupom_reservado
from pedidos.services.cupom_service import (
    SESSAO_CUPOM,
    CupomInvalido,
    calcular_desconto,
    cupom_da_sessao,
    remover_da_sessao,
)
import logging
from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import csrf_exempt
from app.models import UserProfile
from django.contrib.admin.views.decorators import staff_member_required
from django_ratelimit.decorators import ratelimit


logger = logging.getLogger('pedidos.views')


CHECKOUT_LOCK_DURACAO = timedelta(seconds=60)
PIX_SESSION_KEY = "pix_pendente"


def _checkout_lock_acquire(carrinho) -> bool:
    """
    Impede dois pagamentos simultâneos do mesmo carrinho (duplo clique, duas abas).
    Um UPDATE condicional no banco é atômico entre workers; a sessão não serve,
    porque só é gravada no fim da resposta. Expira sozinho se o processo morrer.
    """
    agora = timezone.now()
    return Carrinho.objects.filter(pk=carrinho.pk).filter(
        Q(checkout_em__isnull=True) | Q(checkout_em__lt=agora - CHECKOUT_LOCK_DURACAO)
    ).update(checkout_em=agora) == 1


def _checkout_lock_release(carrinho):
    Carrinho.objects.filter(pk=carrinho.pk).update(checkout_em=None)


def _impressao_compra(request, carrinho, frete, cupom, desconto):
    """Resumo do que está sendo comprado, para reconhecer um reenvio do mesmo pedido."""
    itens = [
        [i.produto_id, i.quantidade, str(i.produto.preco), i.opcoes]
        for i in carrinho.itens.select_related("produto").order_by("id")
    ]
    dados = [itens, frete.get("valor"), request.session.get("tipo_entrega"),
             request.session.get("endereco"), request.session.get("whatsapp_retirada"),
             cupom.codigo if cupom else None, str(desconto)]
    return hashlib.sha256(json.dumps(dados, sort_keys=True).encode()).hexdigest()


def _pix_reaproveitavel(request, impressao):
    """PIX ainda válido desta mesma compra: recarregar a página não gera outro pedido."""
    pendente = request.session.get(PIX_SESSION_KEY) or {}
    if pendente.get("impressao") != impressao:
        return None
    return Pagamento.objects.select_related("pedido").filter(
        pk=pendente.get("pagamento_id"), metodo="pix", status="pendente",
        pedido__usuario=request.user, pedido__status="aguardando_pagamento",
        pix_expira_em__gt=timezone.now() + timedelta(minutes=5),
    ).first()


def _render_pix(request, pagamento_obj):
    return render(request, "pedidos/pagamentos/pix.html", {
        "pedido": pagamento_obj.pedido,
        "pagamento": pagamento_obj,
        "etapa": 3,
    })


def formatar_cpf_para_exibicao(cpf):
    if not cpf:
        return ''
    cpf_limpo = ''.join(filter(str.isdigit, str(cpf)))
    if len(cpf_limpo) == 11:
        return f"{cpf_limpo[:3]}.{cpf_limpo[3:6]}.{cpf_limpo[6:9]}-{cpf_limpo[9:]}"
    return cpf


def _salvar_dados_no_profile(user, endereco, cpf_limpo=None, telefone=None):
    """
    Persiste endereço, CPF e telefone no UserProfile após a compra.
    Regras:
      - Só salva campos válidos (não vazio)
      - Não sobrescreve campos existentes com vazios
    """
    try:
        profile, _ = UserProfile.objects.get_or_create(user=user)

        campos_endereco = [
            "nome_completo", "cep", "rua", "numero",
            "complemento", "bairro", "cidade", "estado",
        ]
        for campo in campos_endereco:
            valor_novo = (endereco.get(campo) or "").strip()
            if valor_novo:
                setattr(profile, campo, valor_novo)

        if cpf_limpo and len(cpf_limpo) == 11:
            profile.cpf = cpf_limpo

        # Salva telefone/WhatsApp se fornecido
        if telefone:
            telefone_limpo = ''.join(filter(str.isdigit, telefone))
            if len(telefone_limpo) >= 10:
                profile.telefone = telefone_limpo

        profile.save()
    except Exception:
        logger.exception(f"Erro ao salvar dados no profile do usuário {user.id}")


@login_required
@ratelimit(key='user', rate='20/m', method='POST', block=True)
def pagamento(request):
    carrinho = obter_carrinho(request)

    if not carrinho.itens.exists():
        return redirect("carrinho:ver_carrinho")

    validar_e_limpar_frete(request, carrinho)

    tipo_entrega = request.session.get("tipo_entrega", "entrega")
    is_retirada = tipo_entrega == "retirada"

    itens = carrinho.itens.select_related("produto")
    total_produtos = sum(item.subtotal for item in itens)

    endereco = request.session.get("endereco") or {}

    if is_retirada:
        request.session.pop("frete", None)
        frete = None
    else:
        if endereco.get("cep") and not request.session.get("frete"):
            opcoes = calcular_frete_melhor_envio(endereco["cep"], itens)
            if opcoes:
                registrar_frete(request, carrinho, endereco["cep"], opcoes)
        frete = request.session.get("frete")

    valor_frete = Decimal(frete["valor"]) if frete and not is_retirada else Decimal("0.00")
    tinha_cupom = SESSAO_CUPOM in request.session
    cupom = cupom_da_sessao(request)
    if tinha_cupom and not cupom and request.method == "POST":
        # O valor na tela do cliente mudou: ele precisa ver o novo antes de pagar.
        return redirect("pedidos:pagamento")
    desconto_cupom = calcular_desconto(cupom, total_produtos)
    total_geral = total_produtos - desconto_cupom + valor_frete

    total_com_desconto = valor_no_pix(total_geral)
    desconto_pix = total_geral - total_com_desconto

    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    cpf_formatado = formatar_cpf_para_exibicao(profile.cpf)

    if request.method == "POST":
        # Proteção contra cliques duplos / submissões repetidas
        if not _checkout_lock_acquire(carrinho):
            logger.warning(f'Checkout bloqueado (duplo clique): user={request.user.id}, ip={obter_ip(request)}')
            return JsonResponse({
                "status": "erro",
                "mensagem": "Uma solicitação de pagamento já está em processamento. Aguarde um momento."
            }, status=429)

        try:
            metodo = request.POST.get("metodo")
            frete_sessao = request.session.get("frete") or {}
            endereco = request.session.get("endereco", {})
            whatsapp_retirada = request.session.get("whatsapp_retirada", "")

            # Para entrega, valida endereço. Para retirada, pula.
            if not is_retirada:
                if not endereco or not endereco.get("cep") or not endereco.get("rua"):
                    return redirect("carrinho:finalizar_compra")

                from carrinho.services.endereco_service import validar_endereco
                eh_valido, erros = validar_endereco(endereco)
                if not eh_valido:
                    return JsonResponse({"status": "erro", "mensagens": erros}, status=400)

                # Sem cotação válida o pedido sairia com frete zero.
                if not frete_sessao.get("valor"):
                    return JsonResponse({
                        "status": "erro",
                        "mensagem": "Não foi possível calcular o frete. Volte ao carrinho e tente novamente."
                    }, status=400)

            cpf = request.POST.get("cpf") or request.POST.get("cpf-boleto") or ""
            cpf_limpo = ''.join(filter(str.isdigit, cpf))

            if metodo in ["cartao", "boleto"]:
                if not cpf_limpo or len(cpf_limpo) != 11:
                    return JsonResponse({"status": "erro", "mensagem": "CPF inválido."}, status=400)
            else:
                cpf_limpo = None

            if metodo not in ("pix", "boleto", "cartao"):
                return JsonResponse({"status": "erro", "mensagem": "Forma de pagamento inválida."}, status=400)

            impressao = _impressao_compra(request, carrinho, frete_sessao, cupom, desconto_cupom)
            if metodo == "pix":
                existente = _pix_reaproveitavel(request, impressao)
                if existente:
                    return _render_pix(request, existente)

            if cupom:
                ja_pago = liberar_cupom_reservado(request.user, cupom)
                if ja_pago:
                    remover_da_sessao(request)
                    messages.info(request, "Seu pedido anterior já estava pago. Nenhuma nova cobrança foi feita.")
                    return redirect("pedidos:pedido_confirmado", pedido_id=ja_pago.id)

            pedido = None
            try:
                pedido = criar_pedido(
                    usuario=request.user,
                    carrinho=carrinho,
                    frete=frete_sessao if not is_retirada else {},
                    endereco=endereco,
                    cpf=cpf_limpo,
                    cupom=cupom,
                )
                pedido.status = "aguardando_pagamento"

                # Salva tipo de entrega e WhatsApp no pedido
                pedido.tipo_entrega = tipo_entrega
                pedido.whatsapp_retirada = whatsapp_retirada
                pedido.save()

                valido, motivo = validar_pedido_com_motivo(pedido)
                if not valido:
                    # Libera estoque reservado se antifraude bloquear
                    liberar_estoque_pedido(pedido)
                    pedido.status = "cancelado"
                    pedido.save()
                    request.session.pop("resumo_checkout", None)
                    logger.warning(f'Antifraude bloqueou pedido: user={request.user.id}, motivo={motivo}')
                    return JsonResponse({
                        "status": "erro",
                        "mensagem": "Pedido não passou na validação de segurança."
                    }, status=400)

                if metodo == "pix":
                    pagamento_obj = criar_pagamento_pix(pedido, valor=valor_no_pix(pedido.total))
                    _salvar_dados_no_profile(request.user, endereco, telefone=whatsapp_retirada)
                    request.session.pop("resumo_checkout", None)
                    # O frete fica na sessão: sem ele, recarregar viraria outra compra.
                    request.session[PIX_SESSION_KEY] = {"pagamento_id": pagamento_obj.id, "impressao": impressao}
                    logger.info(f'Pedido PIX criado: pedido={pedido.id}, user={request.user.id}')
                    return _render_pix(request, pagamento_obj)

                if metodo == "boleto":
                    pagamento_obj = criar_pagamento_boleto(pedido)
                    _salvar_dados_no_profile(request.user, endereco, cpf_limpo, telefone=whatsapp_retirada)
                    request.session.pop("resumo_checkout", None)
                    request.session.pop("frete", None)
                    logger.info(f'Pedido Boleto criado: pedido={pedido.id}, user={request.user.id}')
                    return redirect(pagamento_obj.boleto_url)

                if metodo == "cartao":
                    token = request.POST.get("card_token")
                    parcelas = request.POST.get("parcelas", "1")
                    bandeira = request.POST.get("card_bandeira", "visa")
                    pagamento_obj = criar_pagamento_cartao(pedido, token, parcelas, bandeira)

                    if pagamento_obj.status in ("aprovado", "pendente"):
                        aprovado = pagamento_obj.status == "aprovado"
                        if aprovado and pedido.status != "pago":
                            pedido.status = "pago"
                            pedido.save()  # o save() já envia o e-mail de confirmação

                        _salvar_dados_no_profile(request.user, endereco, cpf_limpo, telefone=whatsapp_retirada)
                        carrinho.itens.all().delete()
                        request.session.pop("resumo_checkout", None)
                        request.session.pop("frete", None)
                        request.session.pop("tipo_entrega", None)
                        request.session.pop("whatsapp_retirada", None)
                        remover_da_sessao(request)
                        logger.info(f'Pagamento cartão {pagamento_obj.status}: pedido={pedido.id}, user={request.user.id}')
                        if aprovado:
                            return redirect("pedidos:pedido_confirmado", pedido_id=pedido.id)
                        # Em análise: voltar ao pagamento com o carrinho cheio levaria a pagar duas vezes.
                        messages.info(request, "Seu pagamento está em análise. Não é preciso pagar de novo: "
                                               "acompanhe o pedido por aqui.")
                        return redirect("pedidos:pedido_detalhe", pedido_id=pedido.id)

                    cancelar_pedido_sem_pagamento(pedido)
                    return redirect("pedidos:pagamento")

            except CupomInvalido as e:
                logger.info(f"Cupom recusado no pagamento: user={request.user.id}")
                remover_da_sessao(request, e.messages[0])
                return redirect("pedidos:pagamento")
            except ValidationError as e:
                return JsonResponse({"status": "erro", "mensagem": str(e)}, status=400)
            except Exception:
                logger.exception(f"Erro inesperado ao processar pedido: user={request.user.id}")
                # Sem cobrança criada, o estoque não pode ficar preso.
                if pedido is not None and not pedido.pagamentos.exists():
                    cancelar_pedido_sem_pagamento(pedido)
                return JsonResponse({"status": "erro", "mensagem": "Erro interno. Tente novamente mais tarde."}, status=500)
        finally:
            # Sempre libera o lock ao final
            _checkout_lock_release(carrinho)

    # GET
    return render(request, "pedidos/pagamento.html", {
        "total_produtos":      total_produtos,
        "frete":               frete if not is_retirada else None,
        "total_geral":         total_geral,
        "cupom":               cupom,
        "desconto_cupom":      desconto_cupom,
        "desconto_pix":        desconto_pix,
        "total_com_desconto":  total_com_desconto,
        "mp_public_key":       settings.MERCADO_PAGO_PUBLIC_KEY,
        "etapa":               3,
        "cpf":                 cpf_formatado,
        "is_retirada":         is_retirada,
    })


@login_required
def pedido_confirmado(request, pedido_id):
    pedido = get_object_or_404(Pedido, id=pedido_id, usuario=request.user)
    return render(request, "pedidos/pedido_confirmado.html", {"pedido": pedido, "etapa": 4})


@login_required
def verificar_pagamento(request, pedido_id):
    pedido = get_object_or_404(Pedido, id=pedido_id, usuario=request.user)
    return JsonResponse({"pago": pedido.status == "pago"})


@ratelimit(key='ip', rate='60/m', block=True)
def parcelas_cartao(request):
    valor = request.GET.get("valor", 0)
    bandeira = request.GET.get("bandeira", "")
    parcelas = obter_parcelas(valor, bandeira)
    return JsonResponse(parcelas, safe=False)


@login_required
def meus_pedidos(request):
    pedidos = (
        Pedido.objects
        .filter(usuario=request.user)
        .order_by("-criado_em")
        .prefetch_related("itens", "itens__produto", "itens__produto__imagens", "pagamentos")
    )
    return render(request, "pedidos/meus_pedidos.html", {"pedidos": pedidos})


@login_required
def pedido_detalhe(request, pedido_id):
    pedido = get_object_or_404(Pedido, id=pedido_id, usuario=request.user)
    return render(request, "pedidos/pedido_detalhe.html", {"pedido": pedido})


@login_required
def pedido_enviado(request, pedido_id):
    pedido = get_object_or_404(Pedido, id=pedido_id, usuario=request.user)
    return render(request, "pedidos/pedido_enviado.html", {"pedido": pedido})


@require_POST
@ratelimit(key='user_or_ip', rate='30/m', block=True)
def salvar_endereco(request):
    data = {
        "nome":        request.POST.get("nome"),
        "cep":         request.POST.get("cep_entrega"),
        "rua":         request.POST.get("rua"),
        "numero":      request.POST.get("numero"),
        "complemento": request.POST.get("complemento"),
        "bairro":      request.POST.get("bairro"),
        "cidade":      request.POST.get("cidade"),
        "estado":      request.POST.get("estado"),
    }
    request.session["endereco"] = data
    return JsonResponse({"status": "ok"})


# ================================================================
# HEALTH CHECK / KEEP-ALIVE
# ================================================================
@require_GET
@ratelimit(key='ip', rate='30/m', block=True)
def health_check(request):
    """
    Endpoint leve para health check e keep-alive do banco (Supabase/Render).
    Faz um SELECT 1 para verificar conectividade real com o banco.
    Não requer autenticação — público para permitir monitoramento externo.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        db_status = "ok"
    except Exception as e:
        logger.error(f"Health check DB falhou: {e}")
        db_status = "error"

    return JsonResponse({
        "status": "healthy" if db_status == "ok" else "degraded",
        "database": db_status,
        "timestamp": timezone.now().isoformat(),
    }, status=200 if db_status == "ok" else 503)


# Sem CSRF: chamada servidor a servidor (GitHub Actions), autenticada por token.
@csrf_exempt
@require_POST
@ratelimit(key='ip', rate='10/m', block=True)
def tarefa_expirar_pix(request):
    enviado = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not settings.TAREFAS_TOKEN:
        return HttpResponse(status=404)
    if not secrets.compare_digest(enviado.encode(), settings.TAREFAS_TOKEN.encode()):
        logging.getLogger("app.security").warning(f"Tarefa recusada: token inválido, ip={obter_ip(request)}")
        return HttpResponse(status=403)
    return JsonResponse(expirar_pix_vencidos(limite=10))


# ================================================================
# PAINEL DE PEDIDOS AO VIVO (Live Orders Dashboard)
# ================================================================
@staff_member_required
@permission_required('pedidos.view_pedido', raise_exception=True)
@require_GET
@ratelimit(key='user', rate='120/m', block=True)
def live_orders(request):
    """
    Endpoint JSON para atualização ao vivo de pedidos no painel admin.
    Retorna apenas pedidos relevantes (pago, em_producao, enviado, aguardando_pagamento).
    Ordenados por mais recentes primeiro.
    Protegido: apenas usuários staff (is_staff=True).
    Polling recomendado: a cada 15-30 segundos no frontend.
    """
    # Status que interessam para o painel ao vivo
    STATUS_RELEVANTES = [
        "pago",
        "em_producao",
        "enviado",
        "aguardando_pagamento",
    ]

    pedidos = (
        Pedido.objects
        .filter(status__in=STATUS_RELEVANTES)
        .select_related("usuario")
        .prefetch_related("itens__produto")
        .order_by("-criado_em", "-id")[:50]  # Limita a 50 mais recentes; -id como tiebreaker
    )

    data = []
    for p in pedidos:
        # Detecta se é pedido "novo" (pago nas últimas 5 min e ainda não visto)
        # O frontend pode comparar com timestamp da última verificação
        itens_info = []
        for item in p.itens.all():
            itens_info.append({
                "produto": item.produto.nome,
                "quantidade": item.quantidade,
                "subtotal": float(item.subtotal),
            })

        data.append({
            "id": p.id,
            "status": p.status,
            "status_display": p.get_status_display(),
            "cliente": p.usuario.username if p.usuario else "Anônimo",
            "cliente_nome": p.usuario.get_full_name() if p.usuario else "",
            "total": float(p.total),
            "tipo_entrega": p.tipo_entrega,
            "whatsapp_retirada": p.whatsapp_retirada,
            "criado_em": p.criado_em.isoformat() if p.criado_em else None,
            "itens": itens_info,
            "is_novo_pago": (
                p.status == "pago" and
                p.criado_em and
                (timezone.now() - p.criado_em).total_seconds() < 300  # 5 minutos
            ),
        })

    return JsonResponse({
        "pedidos": data,
        "count": len(data),
        "timestamp": timezone.now().isoformat(),
    })
