from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models, transaction
from django.utils import timezone
import logging
import uuid

logger = logging.getLogger(__name__)

User = settings.AUTH_USER_MODEL

# Pedido que não vale mais: libera estoque e cupom.
STATUS_ENCERRADO = ("cancelado", "expirado")


class Cupom(models.Model):
    codigo = models.CharField(
        max_length=30, unique=True, verbose_name="código",
        validators=[RegexValidator(r"^[A-Z0-9]+$", "Use apenas letras sem acento e números.")],
    )
    percentual = models.DecimalField(
        max_digits=4, decimal_places=2, verbose_name="desconto (%)",
        validators=[MinValueValidator(Decimal("0.01")), MaxValueValidator(Decimal("90"))],
        help_text="Aplicado sobre os produtos. O frete não recebe desconto.",
    )
    primeira_compra = models.BooleanField(
        default=False, verbose_name="só na primeira compra",
        help_text="Recusa contas que já tenham um pedido pago. Todo cupom vale uma vez por conta.",
    )
    ativo = models.BooleanField(default=True)
    valido_ate = models.DateTimeField(
        null=True, blank=True, verbose_name="válido até", help_text="Vazio = sem data para acabar."
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["codigo"]
        verbose_name = "cupom"
        verbose_name_plural = "cupons"

    def __str__(self):
        return self.codigo

    @staticmethod
    def normalizar(codigo):
        return "".join((codigo or "").split()).upper()[:30]

    @property
    def vigente(self):
        return self.ativo and (self.valido_ate is None or self.valido_ate > timezone.now())


class Pedido(models.Model):

    STATUS_CHOICES = [
        ("criado", "Criado"),
        ("aguardando_pagamento", "Aguardando pagamento"),
        ("pago", "Pago"),
        ("em_producao", "Em produção"),
        ("cancelado", "Cancelado"),
        ("expirado", "Expirado"),
        ("enviado", "Enviado"),
        ("entregue", "Entregue"),
    ]

    TIPO_ENTREGA_CHOICES = [
        ("entrega", "Entrega"),
        ("retirada", "Retirada na loja"),
    ]

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    # Valor final: produtos - desconto + frete (sem os 5% do Pix, que ficam em Pagamento.valor)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    cupom = models.ForeignKey(Cupom, on_delete=models.PROTECT, null=True, blank=True, related_name="pedidos")
    desconto = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("0.00"), db_default=Decimal("0.00"),
        verbose_name="desconto do cupom",
    )

    # Endereço de entrega (opcional para retirada)
    cep_entrega = models.CharField(max_length=9, blank=True)
    rua = models.CharField(max_length=200, blank=True)
    numero = models.CharField(max_length=20, blank=True)
    bairro = models.CharField(max_length=100, blank=True)
    cidade = models.CharField(max_length=100, blank=True)
    estado = models.CharField(max_length=2, blank=True)
    complemento = models.CharField(max_length=200, blank=True)
    cpf = models.CharField(max_length=14, blank=True, null=True)
    nome_cliente = models.CharField(max_length=200, blank=True, verbose_name="Nome completo")

    # Campos para retirada
    tipo_entrega = models.CharField(
        max_length=20,
        choices=TIPO_ENTREGA_CHOICES,
        default="entrega",
        verbose_name="Tipo de entrega",
    )
    whatsapp_retirada = models.CharField(
        max_length=20,
        blank=True,
        verbose_name="WhatsApp para retirada",
    )

    status = models.CharField(
        max_length=30,
        choices=STATUS_CHOICES,
        default="criado"
    )

    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Garantia final contra uso duplo; cancelar ou expirar o pedido libera o cupom.
            models.UniqueConstraint(
                fields=["usuario", "cupom"],
                condition=~models.Q(status__in=STATUS_ENCERRADO),
                name="cupom_uma_vez_por_conta",
            ),
        ]

    def clean(self):
        # O admin não valida a restrição acima porque usuário e cupom são somente leitura.
        if self.status not in STATUS_ENCERRADO and self.cupom_em_outro_pedido():
            raise ValidationError("O cupom deste pedido já foi usado em outro pedido do mesmo cliente.")

    def cupom_em_outro_pedido(self):
        if not self.cupom_id or not self.usuario_id:
            return False
        return Pedido.objects.filter(usuario_id=self.usuario_id, cupom_id=self.cupom_id).exclude(
            pk=self.pk).exclude(status__in=STATUS_ENCERRADO).exists()

    def save(self, *args, **kwargs):
        from pedidos.services.email_service import (
            enviar_email_pedido_confirmado,
            enviar_email_pedido_enviado,
        )

        anterior = None
        if self.pk is not None:
            anterior = Pedido.objects.filter(pk=self.pk).values_list("status", flat=True).first()

        super().save(*args, **kwargs)

        enviar = {
            "pago": enviar_email_pedido_confirmado,
            "enviado": enviar_email_pedido_enviado,
        }.get(self.status)
        if enviar and anterior and anterior != self.status and self.usuario and self.usuario.email:
            # Só depois do commit: um SMTP lento não segura o banco, e não sai
            # e-mail de uma mudança que acabou desfeita.
            transaction.on_commit(lambda: self._enviar_email(enviar))

    def _enviar_email(self, funcao):
        # Falha de e-mail não pode desfazer a mudança de status. Só o tipo do erro vai
        # para o log: a mensagem do SMTP costuma conter o endereço do cliente.
        try:
            funcao(self)
        except Exception as e:
            logger.error(f"Falha ao enviar e-mail do pedido {self.pk}: {type(e).__name__}")

    @property
    def total_produtos(self):
        return sum(item.subtotal for item in self.itens.all())

    @property
    def valor_frete(self):
        return self.total - self.total_produtos + self.desconto

    @property
    def valor_cobrado(self):
        """O que foi enviado ao Mercado Pago (no Pix, já com os 5%)."""
        valores = [p.valor for p in self.pagamentos.all() if p.valor is not None and p.status != "recusado"]
        return valores[-1] if valores else self.total

    @property
    def desconto_pix(self):
        return self.total - self.valor_cobrado

    @property
    def total_geral(self):
        return self.total

    @property
    def is_retirada(self):
        return self.tipo_entrega == "retirada"

    def __str__(self):
        tipo = "🏪 Retirada" if self.is_retirada else "📦 Entrega"
        return f"Pedido {self.id} - {self.status} ({tipo})"


class PedidoItem(models.Model):

    pedido = models.ForeignKey(
        Pedido,
        related_name="itens",
        on_delete=models.CASCADE
    )

    produto = models.ForeignKey(
        "produtos.Produto",
        on_delete=models.PROTECT
    )

    quantidade = models.PositiveIntegerField()

    preco_unitario = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    opcoes = models.JSONField(
        blank=True,
        null=True
    )

    @property
    def subtotal(self):
        if self.preco_unitario is None or self.quantidade is None:
            return 0
        return self.preco_unitario * self.quantidade

    def __str__(self):
        return f"{self.quantidade}x {self.produto.nome}"


class Pagamento(models.Model):

    METODO_CHOICES = [
        ("pix", "Pix"),
        ("cartao", "Cartão"),
        ("boleto", "Boleto"),
    ]

    STATUS_CHOICES = [
        ("pendente", "Pendente"),
        ("aprovado", "Aprovado"),
        ("recusado", "Recusado"),
    ]

    pedido = models.ForeignKey(
        Pedido,
        related_name="pagamentos",
        on_delete=models.CASCADE
    )

    metodo = models.CharField(
        max_length=20,
        choices=METODO_CHOICES
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pendente"
    )

    # Vazio em pagamentos anteriores a este campo
    valor = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    transaction_id = models.CharField(
        max_length=200,
        unique=True,
        blank=True,
        null=True
    )

    idempotency_key = models.UUIDField(
        default=uuid.uuid4,
        unique=True
    )

    qr_code = models.TextField(blank=True)
    qr_code_base64 = models.TextField(blank=True)
    boleto_url = models.TextField(blank=True)

    criado_em = models.DateTimeField(auto_now_add=True)

    pix_expira_em = models.DateTimeField(
        null=True,
        blank=True
    )

    def __str__(self):
        return f"Pagamento {self.id} - Pedido {self.pedido.id}"
