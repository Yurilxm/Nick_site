from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction
from pedidos.models import Pedido, PedidoItem


def criar_pedido(usuario, carrinho, frete, endereco, cpf=None):
    """
    Cria um pedido validando todos os itens do carrinho.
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

    total = total_produtos + valor_frete

    # ✅ RESERVA ESTOQUE E CRIA PEDIDO EM TRANSAÇÃO ATÔMICA
    # Usa select_for_update nos produtos com controle de estoque para evitar race conditions
    try:
        with transaction.atomic():
            # Bloqueia produtos com controle de estoque que estão no carrinho
            produtos_com_estoque = []
            for item in itens:
                if item.produto.controlar_estoque:
                    # Bloqueia a linha do produto para atualização
                    produto_bloqueado = item.produto.__class__.objects.select_for_update().get(pk=item.produto.pk)
                    if produto_bloqueado.estoque < item.quantidade:
                        raise ValidationError(
                            f"Estoque insuficiente para {produto_bloqueado.nome}. "
                            f"Disponível: {produto_bloqueado.estoque}, solicitado: {item.quantidade}"
                        )
                    produtos_com_estoque.append((produto_bloqueado, item.quantidade))

            # ✅ CRIA O PEDIDO
            pedido = Pedido.objects.create(
                usuario=usuario,
                nome_cliente=endereco.get("nome", ""),
                total=total,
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
        raise ValidationError(f"Erro ao criar pedido: {str(e)}")

    return pedido


def liberar_estoque_pedido(pedido):
    """
    Libera o estoque reservado por um pedido (ex.: cancelamento).
    Deve ser chamado dentro de uma transação se necessário.
    """
    from produtos.models import Produto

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