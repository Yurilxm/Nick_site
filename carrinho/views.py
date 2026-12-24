from decimal import Decimal
from django.shortcuts import get_object_or_404, redirect, render
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from django.contrib.auth.decorators import login_required
from django.conf import settings
from app.models import UserProfile
from produtos.models import Produto, GrupoOpcao, Opcao
from .models import ItemCarrinho
from .services import obter_carrinho
from carrinho.services.melhor_envio_service import calcular_frete_melhor_envio
from carrinho.services.endereco_service import validar_endereco
from pedidos.services.cupom_service import (
    SESSAO_CUPOM, buscar_cupom, calcular_desconto, cupom_da_sessao, motivo_recusa, remover_da_sessao,
)
from django_ratelimit.decorators import ratelimit
import json
import logging
from site_nick.client_ip import obter_ip

logger = logging.getLogger('carrinho.views')


# ============================================================
# HELPERS
# ============================================================

def calcular_total_produtos(carrinho):
    return sum(
        (item.subtotal for item in carrinho.itens.all()),
        Decimal("0.00")
    )


def traduzir_opcoes(itens):
    for item in itens:
        opcoes_traduzidas = []
        for chave, valor in item.opcoes.items():
            if chave == "personalizacao":
                opcoes_traduzidas.append({"grupo": "Personalização", "valores": [valor]})
                continue
            try:
                grupo = GrupoOpcao.objects.get(id=int(chave))
                if isinstance(valor, list):
                    opcoes = Opcao.objects.filter(id__in=valor)
                    nomes = [op.nome for op in opcoes]
                else:
                    nomes = [valor]
                opcoes_traduzidas.append({"grupo": grupo.nome, "valores": nomes})
            except (GrupoOpcao.DoesNotExist, ValueError):
                continue
        item.opcoes_formatadas = opcoes_traduzidas


MAX_TEXTO_OPCAO = 500


def assinatura_carrinho(carrinho):
    """Identifica o conteúdo cotado: se o carrinho mudar, o frete precisa ser refeito."""
    return ",".join(
        f"{produto}x{qtd}"
        for produto, qtd in carrinho.itens.order_by("produto_id", "id").values_list("produto_id", "quantidade")
    )


def registrar_frete(request, carrinho, cep, opcoes, opcao=None):
    """
    Grava na sessão a cotação feita pelo servidor e a opção escolhida (padrão: a
    mais barata). O valor cobrado sai sempre daqui, nunca do navegador.
    """
    opcao = opcao or opcoes[0]
    assinatura = assinatura_carrinho(carrinho)
    request.session["frete_cotacao"] = {"cep": cep, "carrinho": assinatura, "opcoes": opcoes}
    request.session["frete"] = {
        "cep": cep,
        "valor": str(opcao["preco"]),
        "tipo": opcao["nome"],
        "prazo": opcao["prazo"],
        "transportadora": opcao["transportadora"],
        "carrinho": assinatura,
    }
    return request.session["frete"]


def validar_e_limpar_frete(request, carrinho):
    """
    Função CENTRAL de validação do frete na sessão.
    Limpa session["frete"] se qualquer condição inválida detectada:
      - tipo_entrega == "retirada"
      - carrinho vazio
      - frete sem CEP
      - CEP do frete diverge do endereço salvo
      - carrinho mudou depois da cotação
    """
    if request.session.get("tipo_entrega") == "retirada":
        request.session.pop("frete", None)
        return

    frete = request.session.get("frete")

    if not carrinho.itens.exists():
        request.session.pop("frete", None)
        return

    if not frete:
        return

    if frete.get("carrinho") != assinatura_carrinho(carrinho):
        request.session.pop("frete", None)
        return

    cep_frete = frete.get("cep", "").replace("-", "").strip()
    if not cep_frete or len(cep_frete) != 8:
        request.session.pop("frete", None)
        return

    endereco_sessao = request.session.get("endereco", {})
    cep_endereco = endereco_sessao.get("cep", "").replace("-", "").strip() if endereco_sessao else ""
    if cep_endereco and cep_endereco != cep_frete:
        request.session.pop("frete", None)


# ============================================================
# VIEWS
# ============================================================

@require_POST
@ratelimit(key='ip', rate='60/m', block=True)
def adicionar_ao_carrinho(request, produto_id):
    carrinho = obter_carrinho(request)
    produto = get_object_or_404(Produto, id=produto_id)

    try:
        quantidade = int(request.POST.get("quantidade", 1))
        if quantidade < 1:
            quantidade = 1
        # Limite razoável para evitar abuso
        elif quantidade > 99:
            quantidade = 99
    except (ValueError, TypeError):
        quantidade = 1

    personalizacao = request.POST.get("personalizacao", "").strip()
    opcoes_escolhidas = {}

    for key in request.POST:
        if key.startswith("grupo_"):
            grupo_id = key.replace("grupo_", "")
            valores = request.POST.getlist(key)
            if len(valores) == 1:
                valor = valores[0].strip()
                if valor.isdigit():
                    opcoes_escolhidas[grupo_id] = [valor]
                elif valor:
                    opcoes_escolhidas[grupo_id] = valor
            elif valores:
                opcoes_escolhidas[grupo_id] = valores

    textos = [personalizacao]
    for valor in opcoes_escolhidas.values():
        textos.extend(valor if isinstance(valor, list) else [valor])
    if len(opcoes_escolhidas) > 50 or len(textos) > 200 or any(len(t) > MAX_TEXTO_OPCAO for t in textos):
        return JsonResponse({"status": "erro", "mensagem": "Personalização muito longa."}, status=400)

    if personalizacao:
        opcoes_escolhidas["personalizacao"] = personalizacao

    item = ItemCarrinho.objects.filter(
        carrinho=carrinho, produto=produto, opcoes=opcoes_escolhidas
    ).first()

    if item:
        item.quantidade = min(item.quantidade + quantidade, 99)
        item.save()
    else:
        ItemCarrinho.objects.create(
            carrinho=carrinho,
            produto=produto,
            preco_unitario=produto.preco,
            quantidade=quantidade,
            opcoes=opcoes_escolhidas
        )

    logger.info(f'Item adicionado ao carrinho: produto={produto_id}, qtd={quantidade}, ip={obter_ip(request)}')

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"status": "ok"})
    return redirect("carrinho:ver_carrinho")


@require_POST
@ratelimit(key='user_or_ip', rate='60/m', block=True)
def remover_do_carrinho(request, item_id):
    carrinho = obter_carrinho(request)
    item = get_object_or_404(ItemCarrinho, id=item_id, carrinho=carrinho)
    item.delete()
    validar_e_limpar_frete(request, carrinho)
    total = calcular_total_produtos(carrinho)

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({
            "quantidade_total": sum(i.quantidade for i in carrinho.itens.all()),
            "total": float(total),
            "carrinho_vazio": not carrinho.itens.exists(),
        })
    return redirect("carrinho:ver_carrinho")


@ratelimit(key='user_or_ip', rate='120/m', block=True)
def ver_carrinho(request):
    carrinho = obter_carrinho(request)
    itens = carrinho.itens.select_related("produto")
    validar_e_limpar_frete(request, carrinho)
    traduzir_opcoes(itens)

    total_produtos = calcular_total_produtos(carrinho)
    frete = request.session.get("frete")
    valor_frete = Decimal(frete["valor"]) if frete else Decimal("0.00")
    cupom = cupom_da_sessao(request)
    desconto_cupom = calcular_desconto(cupom, total_produtos)
    total_geral = total_produtos - desconto_cupom + valor_frete

    return render(request, "carrinho/carrinho.html", {
        "cupom": cupom,
        "desconto_cupom": desconto_cupom,
        "carrinho": carrinho,
        "itens": itens,
        "total_produtos": total_produtos,
        "frete": frete,
        "total_geral": total_geral,
    })


@require_POST
@ratelimit(key='user_or_ip', rate='10/m', block=True)
def aplicar_cupom(request):
    """Recebe só o código; o desconto da resposta é calculado aqui e serve apenas para a tela."""
    carrinho = obter_carrinho(request)
    if not carrinho.itens.exists():
        return JsonResponse({"status": "erro", "mensagem": "Carrinho vazio."}, status=400)

    cupom = buscar_cupom(request.POST.get("codigo", ""))
    motivo = motivo_recusa(cupom, request.user)
    if motivo:
        return JsonResponse({"status": "erro", "mensagem": motivo}, status=400)

    request.session[SESSAO_CUPOM] = cupom.codigo
    mensagem = "Cupom aplicado."
    if cupom.primeira_compra and not request.user.is_authenticated:
        mensagem = "Cupom aplicado. A primeira compra será conferida quando você entrar na sua conta."
    return JsonResponse({
        "status": "ok",
        "mensagem": mensagem,
        "codigo": cupom.codigo,
        "desconto": str(calcular_desconto(cupom, calcular_total_produtos(carrinho))),
    })


@require_POST
@ratelimit(key='user_or_ip', rate='30/m', block=True)
def remover_cupom(request):
    remover_da_sessao(request)
    return JsonResponse({"status": "ok", "mensagem": "Cupom removido.", "codigo": "", "desconto": "0.00"})


@require_POST
@ratelimit(key='user_or_ip', rate='30/m', block=True)
def limpar_frete(request):
    request.session.pop("frete", None)
    return JsonResponse({"status": "ok"})


@require_POST
@ratelimit(key='user_or_ip', rate='60/m', block=True)
def aumentar_quantidade(request, item_id):
    carrinho = obter_carrinho(request)
    item = get_object_or_404(ItemCarrinho, id=item_id, carrinho=carrinho)

    # Limite máximo de quantidade por item
    if item.quantidade >= 99:
        return JsonResponse({"status": "erro", "mensagem": "Quantidade máxima atingida."}, status=400)

    item.quantidade += 1
    item.save()

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        total = calcular_total_produtos(carrinho)
        return JsonResponse({
            "quantidade_item": item.quantidade,
            "subtotal_item": float(item.subtotal),
            "quantidade_total": sum(i.quantidade for i in carrinho.itens.all()),
            "total": float(total),
        })
    return redirect("carrinho:ver_carrinho")


@require_POST
@ratelimit(key='user_or_ip', rate='60/m', block=True)
def diminuir_quantidade(request, item_id):
    carrinho = obter_carrinho(request)
    item = get_object_or_404(ItemCarrinho, id=item_id, carrinho=carrinho)

    if item.quantidade > 1:
        item.quantidade -= 1
        item.save()
        removido = False
    else:
        item.delete()
        removido = True

    validar_e_limpar_frete(request, carrinho)

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        total = calcular_total_produtos(carrinho)
        return JsonResponse({
            "removido": removido,
            "item_id": item_id,
            "quantidade_item": item.quantidade if not removido else 0,
            "subtotal_item": float(item.subtotal) if not removido else 0,
            "quantidade_total": sum(i.quantidade for i in carrinho.itens.all()),
            "total": float(total),
        })
    return redirect("carrinho:ver_carrinho")


@ratelimit(key='user_or_ip', rate='120/m', block=True)
def mini_carrinho_json(request):
    carrinho = obter_carrinho(request)
    itens = carrinho.itens.select_related("produto")
    traduzir_opcoes(itens)

    lista_itens = []
    for item in itens:
        opcao_principal = None
        if hasattr(item, "opcoes_formatadas") and item.opcoes_formatadas:
            opc = item.opcoes_formatadas[0]
            opcao_principal = f"{opc['grupo']}: {', '.join(opc['valores'])}"
        lista_itens.append({
            "id": item.id,
            "nome": item.produto.nome,
            "quantidade": item.quantidade,
            "preco": float(item.preco_unitario),
            "imagem": item.produto.imagem.url if item.produto.imagem else "",
            "url": item.produto.get_absolute_url(),
            "opcao": opcao_principal
        })

    return JsonResponse({
        "quantidade_total": sum(item.quantidade for item in itens),
        "total": float(calcular_total_produtos(carrinho)),
        "itens": lista_itens
    })


@require_POST
@ratelimit(key='ip', rate='20/m', block=True)
def calcular_frete(request):
    cep = request.POST.get("cep", "").replace("-", "").strip()
    carrinho = obter_carrinho(request)
    itens = carrinho.itens.select_related("produto")

    if len(cep) != 8 or not (cep.isascii() and cep.isdigit()):
        return JsonResponse({"status": "erro", "mensagem": "CEP inválido."})
    if not itens.exists():
        return JsonResponse({"status": "erro", "mensagem": "Carrinho vazio."})

    opcoes = calcular_frete_melhor_envio(cep, itens)
    if not opcoes:
        return JsonResponse({"status": "erro", "mensagem": "Não foi possível calcular o frete para este CEP."})

    registrar_frete(request, carrinho, cep, opcoes)
    logger.info(f'Frete calculado: ip={obter_ip(request)}')
    return JsonResponse({"status": "ok", "opcoes": opcoes, "frete": request.session["frete"]})


@require_POST
@ratelimit(key='user_or_ip', rate='30/m', block=True)
def selecionar_frete(request):
    # O navegador escolhe apenas o ID; preço e prazo vêm da cotação do servidor.
    try:
        opcao_id = str(json.loads(request.body)["id"])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"status": "erro", "mensagem": "Opção de frete inválida."}, status=400)

    carrinho = obter_carrinho(request)
    cotacao = request.session.get("frete_cotacao") or {}
    opcao = next((o for o in cotacao.get("opcoes", []) if str(o["id"]) == opcao_id), None)
    if not opcao or cotacao.get("carrinho") != assinatura_carrinho(carrinho):
        return JsonResponse({"status": "erro", "mensagem": "Calcule o frete novamente."}, status=400)

    registrar_frete(request, carrinho, cotacao["cep"], cotacao["opcoes"], opcao)
    return JsonResponse({"status": "ok"})


@login_required
@ratelimit(key='user', rate='10/m', method='POST', block=True)
def finalizar_compra(request):
    carrinho = obter_carrinho(request)

    if not carrinho.itens.exists():
        return redirect("carrinho:ver_carrinho")

    itens = carrinho.itens.select_related("produto")
    traduzir_opcoes(itens)
    validar_e_limpar_frete(request, carrinho)
    total_produtos = calcular_total_produtos(carrinho)

    if request.method == "POST":
        tipo_entrega = "retirada" if request.POST.get("tipo_entrega") == "retirada" else "entrega"
        request.session["tipo_entrega"] = tipo_entrega

        if tipo_entrega == "retirada":
            nome = request.POST.get("nome_completo") or request.POST.get("nome_completo_retirada", "")
            whatsapp = ''.join(filter(str.isdigit, request.POST.get("whatsapp_retirada", "")))[:20]
            request.session.pop("frete", None)
            request.session["endereco"] = {
                "nome_completo": nome,
                "cep": "", "rua": "", "numero": "",
                "complemento": "", "bairro": "", "cidade": "", "estado": "",
            }
            request.session["whatsapp_retirada"] = whatsapp
        else:
            request.session["whatsapp_retirada"] = ""
            request.session["endereco"] = {
                "nome_completo": request.POST.get("nome_completo", ""),
                "cep":           request.POST.get("cep_entrega", ""),
                "rua":           request.POST.get("rua", ""),
                "numero":        request.POST.get("numero", ""),
                "complemento":   request.POST.get("complemento", ""),
                "bairro":        request.POST.get("bairro", ""),
                "cidade":        request.POST.get("cidade", ""),
                "estado":        request.POST.get("estado", ""),
            }
            validar_e_limpar_frete(request, carrinho)

        logger.info(f'Finalizar compra: user={request.user.id}, tipo={tipo_entrega}, ip={obter_ip(request)}')
        return redirect("pedidos:pagamento")

    # GET
    profile, _ = UserProfile.objects.get_or_create(user=request.user)
    endereco_sessao = request.session.get("endereco")
    endereco_profile = {
        "nome_completo": profile.nome_completo,
        "cep":           profile.cep,
        "rua":           profile.rua,
        "numero":        profile.numero,
        "complemento":   profile.complemento,
        "bairro":        profile.bairro,
        "cidade":        profile.cidade,
        "estado":        profile.estado,
    }

    # ── CORREÇÃO: antes, se o UserProfile estivesse vazio (comum em
    # clientes novos), o código apagava request.session["endereco"]
    # mesmo que ele tivesse acabado de ser preenchido — causando o CEP
    # "sumir" ao recarregar/voltar na etapa de confirmação. Agora a
    # sessão nunca é descartada por causa do estado do perfil; o perfil
    # só serve de fallback quando a sessão está realmente vazia.
    if endereco_sessao:
        endereco = {**endereco_profile, **endereco_sessao}
    elif any(endereco_profile.values()):
        endereco = endereco_profile
    else:
        endereco = {}

    if not isinstance(endereco, dict):
        endereco = {}

    tipo_entrega_sessao = request.session.get("tipo_entrega", "entrega")
    is_retirada = tipo_entrega_sessao == "retirada"

    if is_retirada:
        request.session.pop("frete", None)
        frete = None
    else:
        frete = request.session.get("frete")

        if not frete and endereco.get("cep"):
            opcoes = calcular_frete_melhor_envio(endereco["cep"], itens)
            if opcoes:
                frete = registrar_frete(request, carrinho, endereco["cep"], opcoes)

        if frete and not endereco.get("cep"):
            endereco = {**endereco, "cep": frete.get("cep", "")}

    valor_frete = Decimal(frete["valor"]) if frete else Decimal("0.00")
    cupom = cupom_da_sessao(request)
    desconto_cupom = calcular_desconto(cupom, total_produtos)
    total_geral = total_produtos - desconto_cupom + valor_frete

    whatsapp_salvo = request.session.get("whatsapp_retirada") or profile.telefone or ""

    return render(request, "carrinho/checkout.html", {
        "itens":               itens,
        "total_produtos":      total_produtos,
        "frete":               frete,
        "total_geral":         total_geral,
        "cupom":               cupom,
        "desconto_cupom":      desconto_cupom,
        "endereco":            endereco,
        "etapa":               2,
        "tipo_entrega_sessao": tipo_entrega_sessao,
        "is_retirada":         is_retirada,
        "whatsapp_salvo":      whatsapp_salvo,
        "loja_endereco":       settings.LOJA_ENDERECO,
    })
