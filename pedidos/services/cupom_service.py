"""Único lugar que decide se um cupom vale e quanto ele desconta.

A sessão guarda apenas o código. Percentual e desconto são sempre lidos e calculados
no servidor, e `criar_pedido()` confere tudo de novo antes de gravar.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q

from pedidos.models import STATUS_ENCERRADO, Cupom, Pedido

SESSAO_CUPOM = "cupom"
STATUS_COMPRADO = ("pago", "em_producao", "enviado", "entregue")


class CupomInvalido(ValidationError):
    """O cupom deixou de valer entre a tela e a criação do pedido."""


def calcular_desconto(cupom, total_produtos):
    """Desconto sobre os produtos; o frete nunca entra."""
    if not cupom:
        return Decimal("0.00")
    return (total_produtos * cupom.percentual / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def motivo_recusa(cupom, usuario):
    """
    Mensagem para o cliente, ou None se o cupom vale. Visitante passa pelas regras
    gerais aqui e pelas da conta depois do login, que é obrigatório para comprar.
    """
    if not cupom or not cupom.vigente:
        return "Cupom inválido ou expirado."
    if not usuario.is_authenticated:
        return None
    # O pagamento aprovado cobre pedido pago que a loja cancelou sem estornar.
    compras = Pedido.objects.filter(usuario=usuario).filter(
        Q(status__in=STATUS_COMPRADO) | Q(pagamentos__status="aprovado")
    )
    if cupom.primeira_compra and compras.exists():
        return "Este cupom vale somente para a primeira compra."
    if compras.filter(cupom=cupom).exists():
        return "Você já usou este cupom."
    return None


def buscar_cupom(codigo):
    return Cupom.objects.filter(codigo=Cupom.normalizar(codigo)).first()


def cupom_da_sessao(request):
    """Cupom aplicado, revalidado a cada tela. Se deixou de valer, sai e o cliente é avisado."""
    codigo = request.session.get(SESSAO_CUPOM)
    if not codigo:
        return None
    cupom = buscar_cupom(codigo)
    motivo = motivo_recusa(cupom, request.user)
    if motivo:
        remover_da_sessao(request, motivo)
        return None
    return cupom


def remover_da_sessao(request, motivo=None):
    if request.session.pop(SESSAO_CUPOM, None) and motivo:
        messages.warning(request, f"{motivo} O desconto foi retirado.")


def conferir_reserva(cupom, usuario):
    """Última conferência, dentro da transação do pedido. O banco também impede o uso duplo."""
    atual = Cupom.objects.filter(pk=cupom.pk).first()
    motivo = motivo_recusa(atual, usuario)
    if not motivo and Pedido.objects.filter(usuario=usuario, cupom=atual).exclude(status__in=STATUS_ENCERRADO).exists():
        motivo = "Este cupom está reservado em outro pedido seu que aguarda pagamento."
    if motivo:
        raise CupomInvalido(motivo)
    return atual
