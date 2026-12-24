from django.db import models
from django.utils.text import slugify
from django.urls import reverse
from django.core.validators import FileExtensionValidator
from django.db import transaction


class Produto(models.Model):
    nome = models.CharField(max_length=150)

    selo = models.CharField(
        max_length=50,
        blank=True,
        help_text="Ex: Novo, Promoção, Lançamento, Últimas unidades"
    )

    slug = models.SlugField(
        unique=True, blank=True, max_length=160, editable=False, db_index=True
    )

    descricao = models.TextField(blank=True)
    preco = models.DecimalField(max_digits=10, decimal_places=2)

    # Estoque: quando controlar_estoque=False (padrão), o produto é "sob encomenda"
    # e não há limite de quantidade. Quando True, o campo estoque define o limite.
    controlar_estoque = models.BooleanField(
        default=False,
        verbose_name="Controlar estoque",
        help_text="Se desmarcado, o produto é 'sob encomenda' (sem limite de unidades). "
                  "Se marcado, o campo 'Estoque' define a quantidade disponível."
    )
    estoque = models.PositiveIntegerField(
        default=0,
        verbose_name="Estoque",
        help_text="Quantidade disponível (só é usado quando 'Controlar estoque' está marcado)."
    )

    peso = models.DecimalField(
        max_digits=6,
        decimal_places=3,
        default=0.3,
        help_text="Peso em kg (ex: 0.300)"
    )

    altura = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=10,
        help_text="Altura em cm"
    )

    largura = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=10,
        help_text="Largura em cm"
    )

    comprimento = models.DecimalField(
        max_digits=5,
        decimal_places=1,
        default=10,
        help_text="Comprimento em cm"
    )

    imagem = models.ImageField(
        upload_to="produtos/",
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])]
    )

    permite_personalizacao = models.BooleanField(default=False)

    ativo = models.BooleanField(default=True)

    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    categoria = models.ManyToManyField(
        "Categoria",
        related_name="produtos",
        blank=True,
    )

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Cadastrar produtos"
        verbose_name_plural = "Cadastrar produtos"

    def __str__(self):
        return self.nome

    def imagens_hover(self):
        return self.imagens.filter(tipo="hover")

    def tem_hover(self):
        return self.imagens.filter(tipo="hover").exists()

    def imagens_detalhe(self):
        return self.imagens.filter(tipo="detalhe")

    @property
    def preco_pix(self):
        from decimal import Decimal
        return round(self.preco * Decimal("0.95"), 2)

    @property
    def preco_parcela_2x(self):
        from decimal import Decimal
        return round(self.preco / 2, 2)

    @property
    def tem_estoque_disponivel(self):
        """
        Retorna True se o produto pode ser vendido (tem estoque ou é sob encomenda).
        Para produtos com controle de estoque, verifica se estoque > 0.
        Para produtos sob encomenda, sempre retorna True.
        """
        if not self.controlar_estoque:
            return True
        return self.estoque > 0

    @property
    def estoque_disponivel(self):
        """
        Retorna a quantidade disponível para venda.
        Para produtos sob encomenda, retorna um número grande (sem limite prático).
        """
        if not self.controlar_estoque:
            return 999999  # "infinito" para fins de exibição/validação
        return self.estoque

    def reservar_estoque(self, quantidade: int) -> bool:
        """
        Tenta reservar 'quantidade' unidades do estoque de forma atômica.
        Usa select_for_update para evitar race conditions.
        Retorna True se a reserva foi bem-sucedida, False se estoque insuficiente.
        Só faz reserva se controlar_estoque=True.
        """
        if not self.controlar_estoque:
            return True  # sob encomenda: sempre "disponível"

        if quantidade <= 0:
            return False

        try:
            with transaction.atomic():
                # Bloqueia a linha do produto para atualização
                produto_bloqueado = Produto.objects.select_for_update().get(pk=self.pk)

                if produto_bloqueado.estoque >= quantidade:
                    produto_bloqueado.estoque -= quantidade
                    produto_bloqueado.save(update_fields=["estoque", "atualizado_em"])
                    # Atualiza a instância local também
                    self.estoque = produto_bloqueado.estoque
                    return True
                return False
        except Produto.DoesNotExist:
            return False

    def liberar_estoque(self, quantidade: int) -> bool:
        """
        Devolve 'quantidade' unidades ao estoque (ex.: cancelamento de pedido).
        Usa select_for_update para consistência.
        """
        if not self.controlar_estoque:
            return True

        if quantidade <= 0:
            return False

        try:
            with transaction.atomic():
                produto_bloqueado = Produto.objects.select_for_update().get(pk=self.pk)
                produto_bloqueado.estoque += quantidade
                produto_bloqueado.save(update_fields=["estoque", "atualizado_em"])
                self.estoque = produto_bloqueado.estoque
                return True
        except Produto.DoesNotExist:
            return False

    def save(self, *args, **kwargs):
        if not self.slug:
            slug_base = slugify(self.nome)
            slug = slug_base
            contador = 1

            # Usa transação para evitar race condition na geração do slug
            # Tenta salvar; se houver conflito de unique, incrementa e tenta novamente
            max_tentativas = 10
            for _ in range(max_tentativas):
                if not Produto.objects.filter(slug=slug).exists():
                    self.slug = slug
                    break
                contador += 1
                slug = f"{slug_base}-{contador}"
            else:
                # Fallback improvável: adiciona timestamp
                import time
                self.slug = f"{slug_base}-{int(time.time())}"

        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("detalhe_produto", kwargs={"produto_id": self.id, "slug": self.slug})


class GrupoOpcao(models.Model):

    TIPO_CHOICES = (
        ("radio", "Radio"),
        ("select", "Select"),
        ("checkbox", "Checkbox"),
        ("texto", "Campo de Texto"),
    )

    produto = models.ForeignKey(
        Produto,
        on_delete=models.CASCADE,
        related_name="grupos_opcoes"
    )

    nome = models.CharField(max_length=100)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES)
    obrigatorio = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ordem"]

    def __str__(self):
        return f"{self.nome} - {self.produto.nome}"


class Opcao(models.Model):
    grupo = models.ForeignKey(
        GrupoOpcao,
        on_delete=models.CASCADE,
        related_name="opcoes"
    )

    nome = models.CharField(max_length=100)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ordem"]

    def __str__(self):
        return f"{self.nome} ({self.grupo.nome})"


class Categoria(models.Model):
    nome = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(max_length=60, unique=True, blank=True)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name_plural = "Categorias"
        ordering = ["ordem"]

    def __str__(self):
        return self.nome

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.nome)
        super().save(*args, **kwargs)


class ProdutoImagem(models.Model):

    TIPO_CHOICES = (
        ("hover", "Imagem de hover"),
        ("detalhe", "Imagem de detalhe"),
    )

    produto = models.ForeignKey(
        Produto, on_delete=models.CASCADE, related_name="imagens"
    )

    imagem = models.ImageField(
        upload_to="produtos/galeria/",
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])]
    )
    tipo = models.CharField(max_length=10, choices=TIPO_CHOICES, default="detalhe")
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["ordem"]
        verbose_name = "Imagem do Produto"
        verbose_name_plural = "Imagens do Produto"
        constraints = [
            models.UniqueConstraint(
                fields=["produto"],
                condition=models.Q(tipo="hover"),
                name="unique_hover_image_por_produto",
            )
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.produto.nome}"


class ConfiguracaoSobre(models.Model):
    foto_equipe = models.ImageField(
        upload_to="sobre/",
        blank=True,
        null=True,
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])],
        help_text="Foto da equipe/loja exibida na seção 'Nossa história'"
    )

    class Meta:
        verbose_name = "Imagem da equipe/loja no Sobre"
        verbose_name_plural = "Imagem da equipe/loja no Sobre"

    def __str__(self):
        return "Configuração da Página Sobre"

    def save(self, *args, **kwargs):
        # Garante que só existe um registro
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Avaliacao(models.Model):
    nome = models.CharField(max_length=100)
    comentario = models.TextField()
    estrelas = models.PositiveIntegerField(default=5)

    foto = models.ImageField(
        upload_to="avaliacoes/",
        blank=True,
        null=True,
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])]
    )

    aprovado = models.BooleanField(default=False)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Avaliação"
        verbose_name_plural = "Avaliações"

    def __str__(self):
        return f"{self.nome} ({self.estrelas}★)"


class ImagemSobre(models.Model):
    imagem = models.ImageField(
        upload_to="sobre/",
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])]
    )
    ordem = models.PositiveIntegerField(default=0)
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-criado_em"]
        verbose_name = "Imagem dos produtos na mão dos clientes na página Sobre"
        verbose_name_plural = "Imagens dos produtos na mão dos clientes na página Sobre"

    def __str__(self):
        return f"Imagem Sobre #{self.id}"


class BannerCelular(models.Model):
    """Arte própria para celular de um banner da home. Sem ela, vale a arte padrão."""

    POSICOES = [
        (1, "Banner 1 (boas-vindas)"),
        (2, "Banner 2 (cupom)"),
        (3, "Banner 3 (Pix e cartão)"),
    ]

    posicao = models.PositiveSmallIntegerField(choices=POSICOES, unique=True, verbose_name="banner")
    imagem = models.ImageField(
        upload_to="banners/",
        max_length=500,
        validators=[FileExtensionValidator(allowed_extensions=['jpg', 'jpeg', 'png', 'webp'])],
        help_text="Imagem quadrada, 1080 x 1080 px (mínimo 750 x 750), até 2 MB.",
    )
    ativo = models.BooleanField(default=True, help_text="Desmarque para voltar à arte padrão.")

    class Meta:
        ordering = ["posicao"]
        verbose_name = "Banner da home para celular"
        verbose_name_plural = "Banners da home para celular"

    def __str__(self):
        return self.get_posicao_display()
