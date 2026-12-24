"""Cupom de desconto: cálculo no servidor, uso único por conta e cobrança correta."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from carrinho.models import ItemCarrinho
from pedidos.models import Cupom, Pagamento, Pedido
from pedidos.services.pagamento_expiracao_service import expirar_pix_vencidos
from pedidos.services.pedido_service import cancelar_pedido_sem_pagamento
from pedidos.services.status_pagamento_service import aplicar_status_mercadopago
from pedidos.tests_fluxos import GATEWAY, resposta_pix
from pedidos.tests_seguranca import ENDERECO, OPCOES, BaseCompra

CARTAO = {"metodo": "cartao", "cpf": "12345678909"}


class BaseCupom(BaseCompra):
    def setUp(self):
        super().setUp()
        self.cupom = Cupom.objects.get(codigo="PRIMEIRACOMPRA")  # criado pela migração
        self.url = reverse("pedidos:pagamento")
        self.sessao(tipo_entrega="retirada", endereco={"nome_completo": "Ana"}, whatsapp_retirada="21999999999")
        self.ligar("criar_pix", side_effect=[resposta_pix(str(n)) for n in range(1, 10)])
        self.ligar("criar_cartao", side_effect=[{"id": f"c{n}", "status": "approved"} for n in range(9)])
        self.ligar("consultar_status", return_value="pending")
        self.ligar("cancelar", return_value="cancelled")

    def ligar(self, nome, **kw):
        p = patch(f"{GATEWAY}.{nome}", **kw)
        setattr(self, nome, p.start())
        self.addCleanup(p.stop)

    def aplicar(self, codigo="PRIMEIRACOMPRA", **extra):
        return self.client.post(reverse("carrinho:aplicar_cupom"), {"codigo": codigo, **extra})

    def pagar(self, dados=None):
        return self.client.post(self.url, dados or {"metodo": "pix"})

    def pedido(self, status, **kw):
        return Pedido.objects.create(usuario=self.user, total=10, status=status, **kw)


class AplicarCupomTests(BaseCupom):
    def test_cupom_da_loja_existe_com_cinco_por_cento(self):
        self.assertEqual((self.cupom.percentual, self.cupom.primeira_compra, self.cupom.ativo), (Decimal("5"), True, True))

    def test_aplica_ignorando_caixa_e_espacos(self):
        r = self.aplicar(" primeiraCompra ")
        self.assertEqual((r.status_code, r.json()["desconto"]), (200, "5.00"))
        r = self.client.get(reverse("carrinho:ver_carrinho"))
        self.assertEqual((r.context["desconto_cupom"], r.context["total_geral"]), (Decimal("5.00"), Decimal("95.00")))

    def test_desconto_enviado_pelo_navegador_e_ignorado(self):
        r = self.aplicar(desconto="99.00", percentual="99", total="1")
        self.assertEqual(r.json()["desconto"], "5.00")
        self.pagar({"metodo": "pix", "desconto": "99", "total": "1", "cupom": "OUTRO"})
        self.assertEqual(Pedido.objects.get().total, Decimal("95.00"))

    def test_inexistente_inativo_e_vencido_tem_a_mesma_resposta(self):
        Cupom.objects.create(codigo="INATIVO", percentual=10, ativo=False)
        Cupom.objects.create(codigo="VENCIDO", percentual=10, valido_ate=timezone.now() - timedelta(minutes=1))
        respostas = {(r.status_code, r.content) for r in map(self.aplicar, ["NADA", "INATIVO", "VENCIDO", "", "'; --"])}
        self.assertEqual(len(respostas), 1)
        self.assertEqual(respostas.pop()[0], 400)
        self.assertNotIn("cupom", self.client.session)

    def test_remover_volta_ao_preco_cheio(self):
        self.aplicar()
        self.client.post(reverse("carrinho:remover_cupom"))
        self.pagar()
        self.assertEqual(Pedido.objects.get().total, Decimal("100.00"))

    def test_so_aceita_post(self):
        for nome in ("aplicar_cupom", "remover_cupom"):
            self.assertEqual(self.client.get(reverse(f"carrinho:{nome}")).status_code, 405)

    def test_carrinho_vazio(self):
        self.carrinho.itens.all().delete()
        self.assertEqual(self.aplicar().status_code, 400)

    @override_settings(RATELIMIT_ENABLE=True)
    def test_tentativas_sao_limitadas(self):
        from django.core.cache import cache
        cache.clear()
        self.addCleanup(cache.clear)
        self.assertEqual([self.aplicar("X").status_code for _ in range(11)][-1], 429)


class BloqueioDeReusoTests(BaseCupom):
    def test_conta_com_pedido_pago_nao_usa(self):
        for status in ("pago", "em_producao", "enviado", "entregue"):
            with self.subTest(status):
                pedido = self.pedido(status)
                self.assertEqual(self.aplicar().status_code, 400)
                pedido.delete()

    def test_pedido_pago_e_cancelado_sem_estorno_ainda_conta(self):
        pedido = self.pedido("cancelado")
        Pagamento.objects.create(pedido=pedido, metodo="pix", status="aprovado")
        self.assertEqual(self.aplicar().status_code, 400)

    def test_pedido_nao_pago_nao_impede(self):
        self.pedido("cancelado")
        self.pedido("expirado")
        self.assertEqual(self.aplicar().status_code, 200)

    def test_pedido_de_outra_conta_nao_interfere(self):
        outro = User.objects.create_user("o@example.com", "o@example.com", "x")
        Pedido.objects.create(usuario=outro, total=1, status="pago", cupom=self.cupom)
        self.assertEqual(self.aplicar().status_code, 200)

    def test_cupom_comum_vale_uma_vez_por_conta(self):
        natal = Cupom.objects.create(codigo="NATAL", percentual=10)
        self.pedido("pago")
        self.assertEqual(self.aplicar("NATAL").status_code, 200)
        self.pedido("pago", cupom=natal)
        self.assertEqual(self.aplicar("NATAL").json()["mensagem"], "Você já usou este cupom.")

    def test_segunda_compra_apos_pagar_com_cupom(self):
        self.aplicar()
        self.pagar(CARTAO)
        self.assertNotIn("cupom", self.client.session)
        ItemCarrinho.objects.create(carrinho=self.carrinho, produto=self.produto, quantidade=1, preco_unitario=100)
        self.assertEqual(self.aplicar().status_code, 400)

    def test_visitante_que_ja_comprou_perde_o_cupom_ao_entrar(self):
        self.pedido("pago")
        self.client.logout()
        self.client.post(reverse("carrinho:adicionar_ao_carrinho", args=[self.produto.id]), {"quantidade": 1})
        r = self.aplicar()
        self.assertEqual(r.status_code, 200)
        self.assertIn("conferida", r.json()["mensagem"])
        self.client.force_login(self.user)
        self.assertEqual(self.client.session["cupom"], "PRIMEIRACOMPRA")
        r = self.client.get(reverse("carrinho:ver_carrinho"))
        self.assertEqual(r.context["desconto_cupom"], 0)
        self.assertContains(r, "primeira compra")

    def test_visitante_leva_o_cupom_para_a_primeira_compra(self):
        self.client.logout()
        self.client.post(reverse("carrinho:adicionar_ao_carrinho", args=[self.produto.id]), {"quantidade": 1})
        self.aplicar()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("carrinho:ver_carrinho")).context["cupom"], self.cupom)

    def test_banco_recusa_dois_pedidos_ativos_com_o_mesmo_cupom(self):
        self.pedido("aguardando_pagamento", cupom=self.cupom)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.pedido("criado", cupom=self.cupom)
        self.pedido("cancelado", cupom=self.cupom)

    def test_deixou_de_valer_antes_de_pagar_mostra_o_novo_valor(self):
        """O cliente nunca paga mais do que viu na tela."""
        self.aplicar()
        Cupom.objects.update(ativo=False)
        r = self.pagar()
        self.assertRedirects(r, self.url)
        self.assertFalse(Pedido.objects.exists())
        self.criar_pix.assert_not_called()

    def test_deixou_de_valer_no_meio_do_pagamento(self):
        self.aplicar()

        def desativar(*a):
            Cupom.objects.update(ativo=False)

        with patch("pedidos.views.liberar_cupom_reservado", side_effect=desativar):
            self.assertRedirects(self.pagar(), self.url)
        self.assertFalse(Pedido.objects.exists())
        self.assertNotIn("cupom", self.client.session)
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 5)


class CobrancaComCupomTests(BaseCupom):
    def test_pix_soma_os_dois_descontos(self):
        self.aplicar()
        tela = self.client.get(self.url).context
        r = self.pagar()
        pedido = Pedido.objects.get()
        self.assertEqual((pedido.total, pedido.desconto, pedido.cupom), (Decimal("95.00"), Decimal("5.00"), self.cupom))
        self.assertEqual(self.criar_pix.call_args.kwargs["valor"], Decimal("90.25"))
        self.assertEqual(tela["total_com_desconto"], Decimal("90.25"))
        self.assertEqual((pedido.valor_cobrado, pedido.desconto_pix), (Decimal("90.25"), Decimal("4.75")))
        self.assertContains(r, "R$ 90,25")

    def test_cartao_e_boleto_cobram_o_total_com_cupom(self):
        with patch("pedidos.services.gateways.mercadopago_gateway._get_mercadopago_sdk") as sdk:
            criar = sdk.return_value.payment.return_value.create
            criar.return_value = {"response": {"id": "9", "transaction_details": {"external_resource_url": "https://x.com/b"}}}
            self.aplicar()
            self.pagar({"metodo": "boleto", "cpf-boleto": "12345678909"})
            self.assertEqual(criar.call_args.args[0]["transaction_amount"], 95.0)
        self.assertEqual(Pagamento.objects.get().valor, Decimal("95.00"))

    def test_frete_nao_recebe_desconto(self):
        with patch("carrinho.views.calcular_frete_melhor_envio", return_value=OPCOES):
            self.client.post(reverse("carrinho:calcular_frete"), {"cep": "22041001"})
        self.sessao(tipo_entrega="entrega", endereco=ENDERECO)
        self.aplicar()
        self.pagar(CARTAO)
        pedido = Pedido.objects.get()
        self.assertEqual((pedido.total, pedido.valor_frete, pedido.total_produtos),
                         (Decimal("110.00"), Decimal("15.00"), Decimal("100.00")))
        self.assertEqual(self.criar_cartao.call_args.args[0].total, Decimal("110.00"))

    def test_arredonda_centavos(self):
        self.produto.preco = self.item.preco_unitario = Decimal("33.33")
        self.produto.save()
        self.item.save()
        self.assertEqual(self.aplicar().json()["desconto"], "1.67")
        self.pagar()
        self.assertEqual(Pedido.objects.get().total, Decimal("31.66"))

    def test_desconto_segue_o_preco_atual_do_produto(self):
        self.aplicar()
        self.produto.preco = Decimal("200.00")
        self.produto.save()
        self.pagar(CARTAO)
        self.assertEqual(Pedido.objects.get().total, Decimal("190.00"))

    def test_telas_e_pdf_mostram_o_cupom(self):
        self.aplicar()
        self.pagar(CARTAO)
        pedido = Pedido.objects.get()
        for nome in ("pedido_detalhe", "pedido_confirmado"):
            with self.subTest(nome):
                r = self.client.get(reverse(f"pedidos:{nome}", args=[pedido.id]))
                self.assertContains(r, "PRIMEIRACOMPRA")
                self.assertContains(r, "R$ 95,00")
                self.assertContains(r, "R$ 0,00")  # frete não absorve o desconto
        self.client.force_login(User.objects.create_superuser("adm", "a@example.com", "x"))
        with patch("pedidos.pdf.canvas.Canvas.drawRightString", autospec=True) as escrever:
            r = self.client.get(reverse("pedidos:pedido_pdf", args=[pedido.id]))
        textos = [c.args[3] for c in escrever.call_args_list]
        self.assertEqual(r["Content-Type"], "application/pdf")
        self.assertIn("- R$ 5.00", textos)
        self.assertEqual(textos.count("R$ 95.00"), 1)


class LiberacaoDoCupomTests(BaseCupom):
    def setUp(self):
        super().setUp()
        self.aplicar()
        self.pagar()
        self.primeiro = Pedido.objects.get()

    def test_recarregar_mostra_o_mesmo_pix(self):
        self.pagar()
        self.assertEqual(Pedido.objects.count(), 1)
        self.cancelar.assert_not_called()

    def test_trocar_para_cartao_cancela_o_pix_anterior(self):
        self.pagar(CARTAO)
        self.primeiro.refresh_from_db()
        self.assertEqual(self.primeiro.status, "cancelado")
        novo = Pedido.objects.exclude(pk=self.primeiro.pk).get()
        self.assertEqual((novo.status, novo.total), ("pago", Decimal("95.00")))
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 4)

    def test_sem_conseguir_cancelar_o_anterior_o_desconto_nao_dobra(self):
        for falha in ({"return_value": None}, {"side_effect": ConnectionError}):
            with self.subTest(falha):
                self.aplicar()
                self.cancelar.configure_mock(**{"side_effect": None, **falha})
                self.assertRedirects(self.pagar(CARTAO), self.url)
                self.assertEqual(Pedido.objects.count(), 1)
                self.assertNotIn("cupom", self.client.session)
        self.criar_cartao.assert_not_called()

    def test_pix_anterior_ja_pago_nao_gera_outra_cobranca(self):
        self.consultar_status.return_value = "approved"
        r = self.pagar(CARTAO)
        self.assertRedirects(r, reverse("pedidos:pedido_confirmado", args=[self.primeiro.id]))
        self.criar_cartao.assert_not_called()

    def test_cancelar_ou_expirar_libera(self):
        cancelar_pedido_sem_pagamento(self.primeiro)
        self.assertEqual(self.aplicar().status_code, 200)
        self.pagar()
        Pagamento.objects.update(pix_expira_em=timezone.now() - timedelta(hours=1))
        expirar_pix_vencidos()
        self.assertEqual(Pedido.objects.latest("id").status, "expirado")
        self.assertEqual(self.aplicar().status_code, 200)

    def test_pagamento_atrasado_com_cupom_ja_reusado_e_aceito(self):
        cancelar_pedido_sem_pagamento(self.primeiro)
        self.pagar(CARTAO)
        self.assertTrue(aplicar_status_mercadopago(self.primeiro.pagamentos.get(), "approved"))
        self.primeiro.refresh_from_db()
        self.assertEqual((self.primeiro.status, self.primeiro.cupom, self.primeiro.desconto), ("pago", None, Decimal("5.00")))


class CupomAdminTests(BaseCupom):
    def setUp(self):
        super().setUp()
        self.client.force_login(User.objects.create_superuser("adm", "a@example.com", "x"))

    def test_cadastro_padroniza_o_codigo_e_limita_o_percentual(self):
        url = reverse("admin:pedidos_cupom_add")
        dados = {"codigo": " natal 10 ", "percentual": "10", "ativo": "on", "valido_ate_0": "", "valido_ate_1": ""}
        self.assertEqual(self.client.post(url, {**dados, "percentual": "100"}).status_code, 200)
        self.assertEqual(self.client.post(url, dados).status_code, 302)
        self.assertTrue(Cupom.objects.filter(codigo="NATAL10").exists())
        self.assertContains(self.client.get(reverse("admin:pedidos_cupom_changelist")), "NATAL10")

    def test_reativar_pedido_com_cupom_ja_usado_mostra_erro(self):
        antigo = self.pedido("cancelado", cupom=self.cupom)
        self.pedido("pago", cupom=self.cupom)
        r = self.client.post(reverse("admin:pedidos_pedido_change", args=[antigo.id]), {
            "status": "pago", "tipo_entrega": "retirada",
            "itens-TOTAL_FORMS": 0, "itens-INITIAL_FORMS": 0,
        })
        self.assertContains(r, "já foi usado em outro pedido")
