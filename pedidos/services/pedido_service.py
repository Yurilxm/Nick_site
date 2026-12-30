from collections import Counter
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from pedidos.models import Pedido, PedidoItem
from pedidos.services.cupom_service import calcular_desconto, conferir_reserva
from produtos.models import Produto
import logging

logger = logging.getLogger(__name__)


def criar_pedido(usuario, carrinho, frete, endereco, cpf=None, cupom=None):
    """
    Cria um pedido validando todos os itens do carrinho.
    O desconto do cupom é calculado aqui, com os preços atuais dos produtos.
    Reserva estoque de forma atômica para produtos com controle de estoque.
    """

    # ✅ VALIDA ITENS DO CARRINHO
    itens = carrinho.itens.select_related("produto")

    if not itens.exists():
        raise ValidationError("Carrinho vazio")

    # ✅ VERIFICA SE PRODUTO AINDA EXISTE, PREÇO E ESTOQUE
    total_produtos = Decimal("0.00")

    # Primeira passada: validações sem bloqueio
    for item in itens:
        if item.quantidade < 1:
            raise ValidationError(f"Quantidade inválida para {item.produto.nome}")

        # Verifica se produto ainda está ativo
        if not item.produto.ativo:
            raise ValidationError(f"Produto {item.produto.nome} não está mais disponível")

        # ✅ VERIFICA SE PRECO ATUAL BATE COM O QUE FOI ADICIONADO
        if item.preco_unitario != item.produto.preco:
            # Atualiza para o preço atual
            item.preco_unitario = item.produto.preco
            item.save(update_fields=["preco_unitario"])

        total_produtos += item.subtotal

    # ✅ VALIDA FRETE
    valor_frete = Decimal(frete["valor"]) if frete and frete.get("valor") else Decimal("0")

    if valor_frete < 0:
        raise ValidationError("Frete não pode ser negativo")

    if valor_frete > Decimal("500.00"):
        raise ValidationError("Frete muito alto, possível fraude")

    # ✅ RESERVA ESTOQUE E CRIA PEDIDO EM TRANSAÇÃO ATÔMICA
    # Usa select_for_update nos produtos com controle de estoque para evitar race conditions
    try:
        with transaction.atomic():
            if cupom:
                cupom = conferir_reserva(cupom, usuario)
            desconto = calcular_desconto(cupom, total_produtos)

            # Bloqueia produtos com controle de estoque que estão no carrinho
            # Soma por produto: personalizações diferentes ocupam linhas separadas do
            # carrinho, e conferir cada linha sozinha venderia mais do que existe.
            quantidades = Counter()
            for item in itens:
                if item.produto.controlar_estoque:
                    quantidades[item.produto_id] += item.quantidade

            produtos_com_estoque = []
            # Ordem fixa: dois pedidos com os mesmos produtos não travam um ao outro.
            for produto_id, quantidade in sorted(quantidades.items()):
                produto_bloqueado = Produto.objects.select_for_update().get(pk=produto_id)
                if produto_bloqueado.estoque < quantidade:
                    raise ValidationError(
                        f"Estoque insuficiente para {produto_bloqueado.nome}. "
                        f"Disponível: {produto_bloqueado.estoque}, solicitado: {quantidade}"
                    )
                produtos_com_estoque.append((produto_bloqueado, quantidade))

            # ✅ CRIA O PEDIDO
            pedido = Pedido.objects.create(
                usuario=usuario,
                nome_cliente=endereco.get("nome_completo") or endereco.get("nome") or "",
                total=total_produtos - desconto + valor_frete,
                cupom=cupom,
                desconto=desconto,
                cep_entrega=endereco.get("cep", ""),
                rua=endereco.get("rua", ""),
                numero=endereco.get("numero", ""),
                complemento=endereco.get("complemento", ""),
                bairro=endereco.get("bairro", ""),
                cidade=endereco.get("cidade", ""),
                estado=endereco.get("estado", ""),
                cpf=cpf,
                status="criado"
            )

            for item in itens:
                PedidoItem.objects.create(
                    pedido=pedido,
                    produto=item.produto,
                    quantidade=item.quantidade,
                    preco_unitario=item.preco_unitario,
                    opcoes=item.opcoes or {}
                )

            # ✅ BAIXA O ESTOQUE DOS PRODUTOS COM CONTROLE
            for produto_bloqueado, quantidade in produtos_com_estoque:
                produto_bloqueado.estoque -= quantidade
                produto_bloqueado.save(update_fields=["estoque", "atualizado_em"])

    except ValidationError:
        raise
    except Exception as e:
        # O detalhe vai só para o log: a mensagem do banco não deve chegar ao cliente.
        logger.exception("Erro ao gravar pedido")
        raise ValidationError("Não foi possível criar o pedido. Tente novamente.") from e

    return pedido


def cancelar_pedido_sem_pagamento(pedido):
    """Cancela uma única vez um pedido não pago e devolve o estoque reservado."""
    with transaction.atomic():
        atual = Pedido.objects.select_for_update().get(pk=pedido.pk)
        if atual.status not in ("criado", "aguardando_pagamento"):
            return False
        liberar_estoque_pedido(atual)
        atual.status = "cancelado"
        atual.save(update_fields=["status"])
    pedido.status = "cancelado"
    return True


def reservar_estoque_novamente(pedido):
    """
    Baixa outra vez o estoque de um pedido pago após expirar. Se já foi vendido,
    zera e avisa: o cliente pagou, então a equipe precisa repor ou estornar.
    """
    for item in pedido.itens.all():
        produto = Produto.objects.select_for_update().get(pk=item.produto_id)
        if not produto.controlar_estoque:
            continue
        if produto.estoque < item.quantidade:
            logger.error(f"Pedido {pedido.id} pago após expirar sem estoque do produto {produto.id}")
        produto.estoque = max(produto.estoque - item.quantidade, 0)
        produto.save(update_fields=["estoque", "atualizado_em"])


def liberar_estoque_pedido(pedido):
    """
    Libera o estoque reservado por um pedido (ex.: cancelamento).
    Deve ser chamado dentro de uma transação se necessário.
    """
    for item in pedido.itens.select_related("produto"):
        if item.produto.controlar_estoque:
            try:
                with transaction.atomic():
                    produto_bloqueado = Produto.objects.select_for_update().get(pk=item.produto.pk)
                    produto_bloqueado.estoque += item.quantidade
                    produto_bloqueado.save(update_fields=["estoque", "atualizado_em"])
            except Produto.DoesNotExist:
                # Produto foi deletado; ignora
                pass
