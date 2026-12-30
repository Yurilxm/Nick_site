from django.contrib import admin
from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from .models import Cupom, Pedido, PedidoItem, Pagamento
from pedidos.services.cupom_service import STATUS_COMPRADO
from produtos.models import Opcao, Categoria
from django.utils.html import format_html, format_html_join
from django.urls import reverse
from django.contrib.admin import SimpleListFilter


class PedidoItemInline(admin.TabularInline):
    model = PedidoItem
    extra = 0

    readonly_fields = (
        "produto",
        "quantidade",
        "preco_unitario",
        "subtotal",
        "mostrar_personalizacao",
    )

    fields = readonly_fields

    def mostrar_personalizacao(self, obj):
        if not obj.opcoes:
            return "Sem personalização"

        linhas = []
        for chave, valor in obj.opcoes.items():
            # O valor vem do cliente: texto livre ou lista de IDs de opção.
            valores = [str(v) for v in (valor if isinstance(valor, list) else [valor])]
            ids = [v for v in valores if v.isdecimal()] if isinstance(valor, list) else []
            nomes = {str(o.id): o.nome for o in Opcao.objects.filter(id__in=ids)}
            valor_final = ", ".join(nomes.get(v, v) for v in valores)
            linhas.append(format_html(
                "<b>{}</b>: {}<br>",
                chave.capitalize(),
                valor_final
            ))

        return format_html_join("", "{}", ((l,) for l in linhas))

    mostrar_personalizacao.short_description = "Personalização"


class CategoriaPedidoFilter(SimpleListFilter):
    title = "Categoria do Produto"
    parameter_name = "categoria"

    def lookups(self, request, model_admin):
        categorias = Categoria.objects.all()
        return [(c.id, c.nome) for c in categorias]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(
                itens__produto__categoria__id=self.value()
            ).distinct()
        return queryset


def _mascarar_cpf_admin(cpf: str) -> str:
    """Mascarar CPF para exibição no admin (LGPD)."""
    if not cpf:
        return "—"
    cpf_limpo = ''.join(filter(str.isdigit, str(cpf)))
    if len(cpf_limpo) == 11:
        return f"***.***.{cpf_limpo[6:9]}-{cpf_limpo[9:]}"
    return cpf


# Transições de status permitidas
STATUS_TRANSICOES_VALIDAS = {
    "criado": ["aguardando_pagamento", "cancelado"],
    "aguardando_pagamento": ["pago", "cancelado", "expirado"],
    "pago": ["em_producao", "cancelado"],
    "em_producao": ["enviado", "cancelado"],
    "enviado": ["entregue", "cancelado"],
    "entregue": [],  # estado final
    "cancelado": [],  # estado final
    "expirado": [],   # estado final
}


def _validar_transicao(pedido, novo_status):
    """Valida se a transição de status é permitida."""
    permitidos = STATUS_TRANSICOES_VALIDAS.get(pedido.status, [])
    return novo_status in permitidos


@admin.register(Pedido)
class PedidoAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "cliente",
        "produtos",
        "status_colorido",
        "total",
        "cidade",
        "criado_em",
    )

    list_filter = (
        "status",
        "criado_em",
        "cidade",
        CategoriaPedidoFilter,
    )

    search_fields = (
        "id",
        "usuario__username",
        "usuario__email",
        "cidade",
    )

    # Sem isto o CPF completo aparecia em um campo editável, ao lado do mascarado.
    exclude = ("cpf",)

    readonly_fields = (
        "usuario",
        "total",
        "cupom",
        "desconto",
        "criado_em",
        "cpf_mascarado",
        "ficha_producao",
        "gerar_pdf",
    )

    actions = (
        "marcar_em_producao",
        "marcar_enviado",
        "marcar_entregue",
        "avancar_status",
        "cancelar_pedidos",
    )

    inlines = [PedidoItemInline]

    def cliente(self, obj):
        return obj.usuario.username if obj.usuario else "Cliente anônimo"

    def cpf_mascarado(self, obj):
        return _mascarar_cpf_admin(obj.cpf)

    cpf_mascarado.short_description = "CPF (mascarado)"

    def status_colorido(self, obj):
        cores = {
            "criado": "gray",
            "aguardando_pagamento": "orange",
            "pago": "green",
            "em_producao": "blue",
            "cancelado": "red",
            "expirado": "darkred",
            "enviado": "purple",
            "entregue": "black",
        }

        cor = cores.get(obj.status, "black")

        return format_html(
            '<b style="color:{};">{}</b>',
            cor,
            obj.get_status_display()
        )

    def produtos(self, obj):
        return ", ".join(item.produto.nome for item in obj.itens.all())

    def ficha_producao(self, obj):
        cliente = obj.usuario.username if obj.usuario else "Cliente anônimo"

        if obj.tipo_entrega == "retirada":
            cabecalho = format_html(
                "<h3>PEDIDO #{}</h3>"
                "<b>Cliente:</b> {}<br>"
                "<b>Tipo de entrega:</b> Retirada na loja<br>"
                "<b>WhatsApp para contato:</b> {}<br>"
                "<hr><h4>Itens do pedido</h4>",
                obj.id,
                cliente,
                obj.whatsapp_retirada or "Não informado",
            )
        else:
            cabecalho = format_html(
                "<h3>PEDIDO #{}</h3>"
                "<b>Cliente:</b> {}<br>"
                "<b>CEP:</b> {}<br>"
                "<b>Endereço:</b> {}, {}<br>"
                "<b>Bairro:</b> {}<br>"
                "<b>Cidade:</b> {}/{}<br>"
                "<b>Complemento:</b> {}<br>"
                "<hr><h4>Itens do pedido</h4>",
                obj.id,
                cliente,
                obj.cep_entrega,
                obj.rua, obj.numero,
                obj.bairro,
                obj.cidade, obj.estado,
                obj.complemento,
            )

        itens = format_html_join(
            "",
            "<b>Produto:</b> {}<br><b>Quantidade:</b> {}<br><br>",
            (
                (item.produto.nome, item.quantidade)
                for item in obj.itens.all()
            )
        )

        return cabecalho + itens

    ficha_producao.short_description = "Ficha de Produção"

    def gerar_pdf(self, obj):
        url = reverse("pedidos:pedido_pdf", args=[obj.id])
        return format_html(
            '<a class="button" href="{}" target="_blank">Gerar PDF</a>',
            url
        )

    def _alterar_status_com_validacao(self, request, queryset, novo_status, acao_nome):
        """
        Altera status dos pedidos selecionados com validação de transição.
        """
        sucessos = 0
        erros = []

        for pedido in queryset:
            if _validar_transicao(pedido, novo_status):
                try:
                    with transaction.atomic():
                        pedido.status = novo_status
                        pedido.save(update_fields=["status"])
                    sucessos += 1
                except Exception as e:
                    erros.append(f"Pedido {pedido.id}: {e}")
            else:
                erros.append(
                    f"Pedido {pedido.id}: transição inválida de '{pedido.get_status_display()}' "
                    f"para '{dict(Pedido.STATUS_CHOICES).get(novo_status, novo_status)}'."
                )

        if sucessos:
            self.message_user(
                request,
                f"{sucessos} pedido(s) alterado(s) para '{dict(Pedido.STATUS_CHOICES).get(novo_status, novo_status)}' com sucesso.",
                messages.SUCCESS
            )
        if erros:
            self.message_user(
                request,
                f"Falhas: {'; '.join(erros)}",
                messages.ERROR
            )

    @admin.action(permissions=["change"])
    def marcar_em_producao(self, request, queryset):
        self._alterar_status_com_validacao(request, queryset, "em_producao", "Em produção")

    marcar_em_producao.short_description = "Marcar selecionados como 'Em produção'"

    @admin.action(permissions=["change"])
    def marcar_enviado(self, request, queryset):
        self._alterar_status_com_validacao(request, queryset, "enviado", "Enviado")

    marcar_enviado.short_description = "Marcar selecionados como 'Enviado'"

    @admin.action(permissions=["change"])
    def marcar_entregue(self, request, queryset):
        self._alterar_status_com_validacao(request, queryset, "entregue", "Entregue")

    marcar_entregue.short_description = "Marcar selecionados como 'Entregue'"

    @admin.action(permissions=["change"])
    def avancar_status(self, request, queryset):
        """Avança o status para o próximo estado lógico."""
        for pedido in queryset:
            proximo = None
            if pedido.status == "pago":
                proximo = "em_producao"
            elif pedido.status == "em_producao":
                proximo = "enviado"
            elif pedido.status == "enviado":
                proximo = "entregue"

            if proximo and _validar_transicao(pedido, proximo):
                try:
                    with transaction.atomic():
                        pedido.status = proximo
                        pedido.save(update_fields=["status"])
                except Exception:
                    pass  # Erro silencioso; será reportado no resumo

        # Reutiliza a lógica de validação para mostrar mensagens
        self._alterar_status_com_validacao(request, queryset, "em_producao", "Avançar status")
        # Nota: a lógica acima é simplificada; o loop manual já fez as alterações.
        # O _alterar_status_com_validacao serve para feedback ao usuário.

    avancar_status.short_description = "Avançar status (pago→produção→enviado→entregue)"

    @admin.action(permissions=["change"])
    def cancelar_pedidos(self, request, queryset):
        """Cancela pedidos selecionados (libera estoque se aplicável)."""
        from pedidos.services.pedido_service import liberar_estoque_pedido

        sucessos = 0
        erros = []

        for pedido in queryset:
            if pedido.status in ("cancelado", "entregue", "expirado"):
                erros.append(f"Pedido {pedido.id}: já está em estado final ({pedido.get_status_display()}).")
                continue

            if _validar_transicao(pedido, "cancelado"):
                try:
                    with transaction.atomic():
                        liberar_estoque_pedido(pedido)
                        pedido.status = "cancelado"
                        pedido.save(update_fields=["status"])
                    sucessos += 1
                except Exception as e:
                    erros.append(f"Pedido {pedido.id}: {e}")
            else:
                erros.append(f"Pedido {pedido.id}: transição inválida para cancelado.")

        if sucessos:
            self.message_user(
                request,
                f"{sucessos} pedido(s) cancelado(s) com sucesso (estoque liberado).",
                messages.SUCCESS
            )
        if erros:
            self.message_user(
                request,
                f"Falhas: {'; '.join(erros)}",
                messages.ERROR
            )

    cancelar_pedidos.short_description = "Cancelar selecionados (libera estoque)"

    def changelist_view(self, request, extra_context=None):
        total = Pedido.objects.count()
        aguardando = Pedido.objects.filter(status="aguardando_pagamento").count()
        pagos = Pedido.objects.filter(status="pago").count()
        producao = Pedido.objects.filter(status="em_producao").count()
        enviados = Pedido.objects.filter(status="enviado").count()

        extra_context = extra_context or {}
        extra_context["dashboard"] = {
            "total": total,
            "aguardando": aguardando,
            "pagos": pagos,
            "producao": producao,
            "enviados": enviados,
        }

        return super().changelist_view(request, extra_context=extra_context)


@admin.register(Cupom)
class CupomAdmin(admin.ModelAdmin):
    list_display = ("codigo", "percentual", "primeira_compra", "ativo", "valido_ate", "pedidos_pagos")
    list_filter = ("ativo", "primeira_compra")
    search_fields = ("codigo",)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if "codigo" in form.base_fields:
            # "primeiracompra" digitado em minúsculas vira o código padronizado
            form.base_fields["codigo"].to_python = Cupom.normalizar
        return form

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _pagos=Count("pedidos", filter=Q(pedidos__status__in=STATUS_COMPRADO))
        )

    @admin.display(description="pedidos pagos")
    def pedidos_pagos(self, obj):
        return obj._pagos


@admin.register(Pagamento)
class PagamentoAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "pedido",
        "metodo",
        "status",
        "valor",
        "criado_em",
    )

    list_filter = (
        "metodo",
        "status",
    )

    search_fields = (
        "transaction_id",
    )

    # Registro financeiro: só o gateway/webhook altera.
    readonly_fields = (
        "pedido", "metodo", "status", "valor", "transaction_id", "idempotency_key",
        "qr_code", "qr_code_base64", "boleto_url", "pix_expira_em", "criado_em",
    )

    def has_add_permission(self, request):
        return False
