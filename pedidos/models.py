from django.db import models, transaction
from django.conf import settings
import logging
import uuid

logger = logging.getLogger(__name__)

User = settings.AUTH_USER_MODEL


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

    total = models.DecimalField(max_digits=10, decimal_places=2)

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
        return self.total - self.total_produtos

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
