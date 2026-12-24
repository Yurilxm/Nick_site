"""Fluxos completos de checkout, PIX, webhook, permissões e tarefas."""
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission, User
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from carrinho.models import Carrinho, ItemCarrinho
from pedidos.models import Pagamento, Pedido, PedidoItem
from pedidos.services.gateways.mercadopago_gateway import MercadoPagoGateway
from pedidos.services.pagamento_expiracao_service import expirar_pix_vencidos
from pedidos.services.pedido_service import cancelar_pedido_sem_pagamento
from pedidos.tests_seguranca import ENDERECO, OPCOES, STORAGES, BaseCompra
from produtos.models import Produto

GATEWAY = "pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway"
SDK = "pedidos.services.gateways.mercadopago_gateway._get_mercadopago_sdk"
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


def resposta_pix(id_="777"):
    return {"id": id_, "point_of_interaction": {"transaction_data": {"qr_code": "COPIA", "qr_code_base64": "QR"}}}


class CheckoutPixTests(BaseCompra):
    def setUp(self):
        super().setUp()
        self.url = reverse("pedidos:pagamento")
        self.sessao(tipo_entrega="retirada", endereco={"nome_completo": "Ana Silva"}, whatsapp_retirada="21999999999")
        p = patch(f"{GATEWAY}.criar_pix", side_effect=[resposta_pix(str(n)) for n in range(1, 10)])
        self.criar_pix = p.start()
        self.addCleanup(p.stop)

    def pagar(self):
        return self.client.post(self.url, {"metodo": "pix"})

    def estoque(self):
        self.produto.refresh_from_db()
        return self.produto.estoque

    def test_cria_pedido_reserva_estoque_e_define_validade(self):
        r = self.pagar()
        self.assertContains(r, "COPIA")
        pedido = Pedido.objects.get()
        self.assertEqual((pedido.status, pedido.nome_cliente, pedido.usuario), ("aguardando_pagamento", "Ana Silva", self.user))
        self.assertEqual(self.estoque(), 4)
        prazo = pedido.pagamentos.get().pix_expira_em - timezone.now()
        self.assertTrue(timedelta(minutes=30) < prazo <= timedelta(minutes=35))

    def test_desconto_de_cinco_por_cento_arredondado(self):
        self.produto.preco = Decimal("33.33")
        self.produto.save()
        self.pagar()
        self.assertEqual(self.criar_pix.call_args.kwargs["valor"], Decimal("31.66"))
        self.assertEqual(Pedido.objects.get().total, Decimal("33.33"))

    def test_desconto_inclui_frete(self):
        with patch("carrinho.views.calcular_frete_melhor_envio", return_value=OPCOES):
            self.client.post(reverse("carrinho:calcular_frete"), {"cep": "22041001"})
        self.sessao(tipo_entrega="entrega", endereco=ENDERECO)
        self.pagar()
        self.assertEqual(Pedido.objects.get().total, Decimal("115.00"))
        self.assertEqual(self.criar_pix.call_args.kwargs["valor"], Decimal("109.25"))

    def test_recarregar_a_pagina_mostra_o_mesmo_pix(self):
        self.pagar()
        r = self.pagar()
        self.assertContains(r, "COPIA")
        self.assertEqual(Pedido.objects.count(), 1)
        self.assertEqual(self.criar_pix.call_count, 1)
        self.assertEqual(self.estoque(), 4)

    def test_mudar_carrinho_gera_novo_pix(self):
        self.pagar()
        self.item.quantidade = 2
        self.item.save()
        self.pagar()
        self.assertEqual(self.criar_pix.call_args.kwargs["valor"], Decimal("190.00"))
        self.assertEqual(Pedido.objects.count(), 2)

    def test_pix_perto_de_vencer_nao_e_reaproveitado(self):
        self.pagar()
        Pagamento.objects.update(pix_expira_em=timezone.now() + timedelta(minutes=1))
        self.pagar()
        self.assertEqual(Pedido.objects.count(), 2)

    def test_requisicao_simultanea_e_bloqueada(self):
        """O segundo clique chega enquanto o primeiro ainda fala com o Mercado Pago."""
        respostas = []

        def durante(*a, **k):
            respostas.append(self.client.post(self.url, {"metodo": "pix"}).status_code)
            return resposta_pix()

        self.criar_pix.side_effect = durante
        self.assertEqual(self.pagar().status_code, 200)
        self.assertEqual(respostas, [429])
        self.assertEqual(Pedido.objects.count(), 1)

    def test_lock_abandonado_expira_e_lock_e_liberado(self):
        Carrinho.objects.update(checkout_em=timezone.now() - timedelta(minutes=2))
        self.assertEqual(self.pagar().status_code, 200)
        self.carrinho.refresh_from_db()
        self.assertIsNone(self.carrinho.checkout_em)

    def test_falha_da_api_libera_lock_e_permite_nova_tentativa(self):
        self.criar_pix.side_effect = [{}, resposta_pix()]
        self.assertEqual(self.pagar().status_code, 500)
        self.assertEqual(self.estoque(), 5)
        self.assertEqual(self.pagar().status_code, 200)
        self.assertEqual(self.estoque(), 4)

    def test_estoque_insuficiente(self):
        Produto.objects.update(estoque=0)
        self.assertEqual(self.pagar().status_code, 400)
        self.assertFalse(Pedido.objects.exists())
        self.criar_pix.assert_not_called()

    def test_produto_inativo(self):
        Produto.objects.update(ativo=False)
        self.assertEqual(self.pagar().status_code, 400)

    def test_metodo_invalido_nao_cria_pedido(self):
        self.assertEqual(self.client.post(self.url, {"metodo": "fiado"}).status_code, 400)
        self.assertFalse(Pedido.objects.exists())

    def test_erro_do_banco_nao_vaza_para_o_cliente(self):
        with patch("pedidos.services.pedido_service.PedidoItem.objects.create", side_effect=DatabaseError("tabela x")):
            r = self.pagar()
        self.assertEqual(r.status_code, 400)
        self.assertNotIn("tabela x", r.content.decode())
        self.assertEqual(self.estoque(), 5)

    def test_equipe_nao_compra(self):
        User.objects.filter(pk=self.user.pk).update(is_staff=True)
        self.assertEqual(self.pagar().status_code, 400)
        self.assertEqual(self.estoque(), 5)

    def test_carrinho_vazio_volta_para_o_carrinho(self):
        self.carrinho.itens.all().delete()
        self.assertRedirects(self.client.get(self.url), reverse("carrinho:ver_carrinho"))

    def test_exige_login(self):
        self.client.logout()
        self.assertEqual(self.pagar().status_code, 302)


class CheckoutCartaoBoletoTests(BaseCompra):
    def setUp(self):
        super().setUp()
        self.url = reverse("pedidos:pagamento")
        self.sessao(tipo_entrega="retirada", endereco={"nome_completo": "Ana"})

    def test_cpf_invalido_nao_cobra(self):
        with patch(f"{GATEWAY}.criar_cartao") as cobrar:
            for cpf in ("", "123", "11111111111"):
                self.assertEqual(self.client.post(self.url, {"metodo": "cartao", "cpf": cpf}).status_code, 400)
        cobrar.assert_not_called()
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 5)

    @override_settings(EMAIL_BACKEND=LOCMEM)
    @patch(f"{GATEWAY}.criar_cartao", return_value={"id": "1", "status": "approved"})
    def test_cartao_aprovado_envia_um_unico_email(self, _):
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url, {"metodo": "cartao", "cpf": "12345678909"})
        self.assertEqual(Pedido.objects.get().status, "pago")
        self.assertFalse(self.carrinho.itens.exists())
        self.assertEqual(len(mail.outbox), 1)

    @patch(f"{GATEWAY}.criar_cartao", return_value={"id": "1", "status": "in_process"})
    def test_cartao_em_analise_mantem_reserva(self, _):
        self.client.post(self.url, {"metodo": "cartao", "cpf": "12345678909"})
        self.assertEqual(Pagamento.objects.get().status, "pendente")
        self.assertEqual(Pedido.objects.get().status, "aguardando_pagamento")
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 4)

    @patch(f"{GATEWAY}.criar_boleto", return_value={
        "id": "1", "transaction_details": {"external_resource_url": "https://www.mercadopago.com.br/boleto"}})
    def test_boleto_redireciona(self, _):
        r = self.client.post(self.url, {"metodo": "boleto", "cpf-boleto": "123.456.789-09"})
        self.assertEqual(r["Location"], "https://www.mercadopago.com.br/boleto")


class GatewayTests(BaseCompra):
    def test_pix_envia_validade_e_webhook(self):
        pedido = Pedido.objects.create(usuario=self.user, total=10)
        with patch(SDK) as get_sdk:
            criar = get_sdk.return_value.payment.return_value.create
            criar.return_value = {"response": {"id": 1}}
            MercadoPagoGateway().criar_pix(pedido, Decimal("9.50"), expira_em=timezone.now())
        dados = criar.call_args.args[0]
        self.assertEqual(dados["transaction_amount"], 9.5)
        self.assertRegex(dados["date_of_expiration"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00$")
        self.assertTrue(dados["notification_url"].endswith("/pedidos/webhook/mercadopago/"))

    def test_excecao_da_api_vira_resposta_vazia(self):
        pedido = Pedido.objects.create(usuario=self.user, total=10)
        with patch(SDK, side_effect=ConnectionError):
            self.assertEqual(MercadoPagoGateway().criar_pix(pedido), {})

    def test_status_de_resposta_com_erro_e_ignorado(self):
        with patch(SDK) as get_sdk:
            get_sdk.return_value.payment.return_value.get.return_value = {"status": 404, "response": {"status": 404}}
            self.assertIsNone(MercadoPagoGateway().consultar_status("1"))


class BasePedidoPago(BaseCompra):
    """Pedido PIX pendente com 2 unidades já reservadas (estoque 5 -> 3)."""

    def setUp(self):
        super().setUp()
        Produto.objects.update(estoque=3)
        self.pedido = Pedido.objects.create(usuario=self.user, total=200, status="aguardando_pagamento")
        PedidoItem.objects.create(pedido=self.pedido, produto=self.produto, quantidade=2, preco_unitario=100)
        self.pagamento = Pagamento.objects.create(
            pedido=self.pedido, metodo="pix", transaction_id="55",
            pix_expira_em=timezone.now() - timedelta(hours=1),
        )

    def conferir(self, pedido, pagamento, estoque):
        self.pedido.refresh_from_db()
        self.pagamento.refresh_from_db()
        self.produto.refresh_from_db()
        self.assertEqual(
            (self.pedido.status, self.pagamento.status, self.produto.estoque), (pedido, pagamento, estoque)
        )


@override_settings(MERCADO_PAGO_WEBHOOK_SECRET="segredo", EMAIL_BACKEND=LOCMEM)
class WebhookFluxoTests(BasePedidoPago):
    def setUp(self):
        super().setUp()
        p = patch("pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk")
        self.sdk = p.start().return_value
        self.addCleanup(p.stop)

    def notificar(self, status=None, id_="55", corpo=None, segredo=b"segredo", assinatura=None):
        if status:
            self.sdk.payment.return_value.get.return_value = {"response": {"status": status}}
        v1 = hmac.new(segredo, f"id:{id_};request-id:r;ts:1;".encode(), hashlib.sha256).hexdigest()
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("pedidos:webhook_mercadopago") + f"?data.id={id_}",
                corpo if corpo is not None else json.dumps({"data": {"id": id_}}),
                content_type="application/json",
                headers={"x-signature": assinatura if assinatura is not None else f"ts=1,v1={v1}", "x-request-id": "r"},
            ).status_code

    def test_aprovado_e_replay(self):
        for _ in range(3):
            self.assertEqual(self.notificar("approved"), 200)
        self.conferir("pago", "aprovado", 3)
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(self.carrinho.itens.exists())

    def test_pendente_nao_muda_nada(self):
        for status in ("pending", "in_process", "authorized", "in_mediation"):
            self.assertEqual(self.notificar(status), 200)
            self.conferir("aguardando_pagamento", "pendente", 3)

    def test_estornos_devolvem_estoque_uma_vez(self):
        for status in ("cancelled", "refunded", "charged_back"):
            with self.subTest(status):
                Pedido.objects.update(status="pago")
                Pagamento.objects.update(status="aprovado")
                Produto.objects.update(estoque=3)
                self.notificar(status)
                self.notificar(status)
                self.conferir("cancelado", "recusado", 5)

    def test_rejeitado_libera_estoque(self):
        self.notificar("rejected")
        self.notificar("rejected")
        self.conferir("cancelado", "recusado", 5)

    def test_replay_nao_regride_pedido_em_producao(self):
        self.notificar("approved")
        Pedido.objects.update(status="em_producao")
        self.notificar("approved")
        self.conferir("em_producao", "aprovado", 3)

    def test_pago_depois_de_expirar_reserva_de_novo(self):
        Pedido.objects.update(status="expirado")
        Pagamento.objects.update(status="recusado")
        Produto.objects.update(estoque=5)
        self.notificar("approved")
        self.conferir("pago", "aprovado", 3)

    def test_pago_depois_de_expirar_sem_estoque_alerta_equipe(self):
        Pedido.objects.update(status="expirado")
        Pagamento.objects.update(status="recusado")
        Produto.objects.update(estoque=1)
        with self.assertLogs("pedidos.services.pedido_service", "ERROR"):
            self.notificar("approved")
        self.conferir("pago", "aprovado", 0)

    def test_assinaturas_invalidas(self):
        self.assertEqual(self.notificar("approved", segredo=b"outro"), 400)
        for assinatura in ("", "ts=1", "v1=abc", "lixo", "ts=1,v1=é"):
            self.assertEqual(self.notificar("approved", assinatura=assinatura), 400, assinatura)
        with override_settings(MERCADO_PAGO_WEBHOOK_SECRET=""):
            self.assertEqual(self.notificar("approved"), 400)
        self.conferir("aguardando_pagamento", "pendente", 3)

    def test_id_do_corpo_nao_substitui_o_assinado(self):
        self.notificar("approved", corpo=json.dumps({"data": {"id": "999"}}))
        self.sdk.payment.return_value.get.assert_called_with("55")

    def test_corpos_malformados(self):
        self.assertEqual(self.notificar("approved", corpo="{"), 400)
        self.assertEqual(self.notificar("pending", corpo="[]"), 200)

    def test_pagamento_desconhecido_e_get(self):
        self.assertEqual(self.notificar("approved", id_="404"), 200)
        self.assertEqual(self.client.get(reverse("pedidos:webhook_mercadopago")).status_code, 405)
        self.conferir("aguardando_pagamento", "pendente", 3)

    def test_api_fora_pede_reenvio(self):
        self.sdk.payment.return_value.get.side_effect = ConnectionError
        self.assertEqual(self.notificar(), 500)
        self.conferir("aguardando_pagamento", "pendente", 3)


class ExpiracaoPixTests(BasePedidoPago):
    def expirar(self, consulta, cancelamento=None):
        with patch(f"{GATEWAY}.consultar_status", side_effect=[consulta]) as c, \
             patch(f"{GATEWAY}.cancelar", return_value=cancelamento) as x:
            r = expirar_pix_vencidos()
        self.consultou, self.cancelou = c.called, x.called
        return r

    def test_abandonado_expira_uma_vez(self):
        self.assertEqual(self.expirar("pending", "cancelled")["expirados"], 1)
        self.conferir("expirado", "recusado", 5)
        self.assertEqual(sum(self.expirar("pending", "cancelled").values()), 0)
        self.assertFalse(self.consultou)
        self.conferir("expirado", "recusado", 5)

    def test_ja_cancelado_no_mercado_pago(self):
        self.expirar("cancelled")
        self.assertFalse(self.cancelou)
        self.conferir("expirado", "recusado", 5)

    def test_pago_com_webhook_perdido_e_confirmado(self):
        self.assertEqual(self.expirar("approved")["pagos"], 1)
        self.assertFalse(self.cancelou)
        self.conferir("pago", "aprovado", 3)

    def test_falhas_da_api_adiam(self):
        for consulta, cancelamento in ((None, None), (ConnectionError(), None), ("pending", None), ("in_process", None)):
            self.assertEqual(self.expirar(consulta, cancelamento)["adiados"], 1)
            self.conferir("aguardando_pagamento", "pendente", 3)

    def test_so_pega_pix_pendente_e_vencido(self):
        casos = (
            {"pix_expira_em": timezone.now() + timedelta(minutes=10)},
            {"pix_expira_em": timezone.now() - timedelta(minutes=2)},  # dentro da tolerância
            {"pix_expira_em": None},  # sem prazo e recém-criado
            {"metodo": "boleto"},
            {"status": "aprovado"},
        )
        for caso in casos:
            with self.subTest(caso):
                Pagamento.objects.update(metodo="pix", status="pendente", pix_expira_em=timezone.now() - timedelta(hours=1))
                Pagamento.objects.update(**caso)
                self.expirar("pending", "cancelled")
                self.assertFalse(self.consultou)

    def test_pix_antigo_sem_prazo_expira(self):
        Pagamento.objects.update(pix_expira_em=None, criado_em=timezone.now() - timedelta(days=1))
        self.assertEqual(self.expirar("cancelled")["expirados"], 1)

    def test_pedido_ja_cancelado_nao_devolve_estoque_de_novo(self):
        cancelar_pedido_sem_pagamento(self.pedido)
        self.expirar("cancelled")
        self.conferir("cancelado", "recusado", 5)
        self.assertFalse(cancelar_pedido_sem_pagamento(self.pedido))

    def test_comando(self):
        with patch(f"{GATEWAY}.consultar_status", return_value="cancelled"):
            call_command("expirar_pix", stdout=MagicMock())
        self.conferir("expirado", "recusado", 5)

    def test_endpoint_exige_token(self):
        url = reverse("pedidos:tarefa_expirar_pix")
        with override_settings(TAREFAS_TOKEN=""):
            self.assertEqual(self.client.post(url).status_code, 404)
        with override_settings(TAREFAS_TOKEN="certo"), patch(f"{GATEWAY}.consultar_status", return_value="cancelled"):
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertEqual(self.client.post(url, headers={"authorization": "Bearer errado"}).status_code, 403)
            self.conferir("aguardando_pagamento", "pendente", 3)
            r = self.client.post(url, headers={"authorization": "Bearer certo"})
        self.assertEqual(r.json(), {"expirados": 1, "pagos": 0, "adiados": 0})


@override_settings(EMAIL_BACKEND=LOCMEM, SITE_URL="https://loja.example")
class EmailEnviadoTests(BasePedidoPago):
    def mudar(self, novo, **campos):
        Pedido.objects.update(**campos)
        self.pedido.refresh_from_db()
        self.pedido.status = novo
        with self.captureOnCommitCallbacks(execute=True):
            self.pedido.save(update_fields=["status"])

    def test_entrega(self):
        self.mudar("enviado", status="em_producao", cpf="12345678909", rua="Rua Secreta")
        email = mail.outbox[0]
        self.assertEqual(email.to, ["c@example.com"])
        self.assertIn("foi enviado", email.subject)
        for corpo in (email.body, email.alternatives[0][0]):
            self.assertIn("Caneca", corpo)
            self.assertIn("https://loja.example/pedidos/meus-pedidos/", corpo)
            self.assertNotIn("12345678909", corpo)
            self.assertNotIn("Rua Secreta", corpo)

    def test_retirada(self):
        self.mudar("enviado", status="em_producao", tipo_entrega="retirada")
        self.assertIn("pronto para retirada", mail.outbox[0].subject)
        self.assertNotIn("transportadora", mail.outbox[0].alternatives[0][0])

    def test_salvar_de_novo_nao_reenvia(self):
        self.mudar("enviado", status="em_producao")
        with self.captureOnCommitCallbacks(execute=True):
            self.pedido.save()
        self.assertEqual(len(mail.outbox), 1)

    def test_falha_do_smtp_mantem_status_e_nao_vaza_email(self):
        with patch("pedidos.services.email_service.EmailMultiAlternatives.send",
                   side_effect=OSError("recusado: c@example.com")), \
             self.assertLogs("pedidos.models", "ERROR") as logs:
            self.mudar("enviado", status="em_producao")
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.status, "enviado")
        self.assertNotIn("example.com", "".join(logs.output))

    def test_acao_do_admin(self):
        User.objects.create_superuser("adm", "adm@example.com", "x")
        self.client.login(username="adm", password="x")
        Pedido.objects.update(status="em_producao")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("admin:pedidos_pedido_changelist"),
                             {"action": "marcar_enviado", "_selected_action": [self.pedido.id]})
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.status, "enviado")
        self.assertEqual(len(mail.outbox), 1)


class PermissoesTests(BasePedidoPago):
    def setUp(self):
        super().setUp()
        self.intruso = User.objects.create_user("i@example.com", "i@example.com", "x")
        self.staff = User.objects.create_user("s@example.com", "s@example.com", "x", is_staff=True)
        Pedido.objects.update(cpf="12345678909", rua="Rua da Vítima")

    def conceder(self, *codigos):
        self.staff.user_permissions.add(*Permission.objects.filter(codename__in=codigos))

    def test_cliente_nao_acessa_pedido_alheio(self):
        nomes = ("pedido_detalhe", "pedido_confirmado", "verificar_pagamento", "pedido_pdf")
        for nome in nomes:
            url = reverse(f"pedidos:{nome}", args=[self.pedido.id])
            with self.subTest(nome):
                self.client.force_login(self.user)
                self.assertEqual(self.client.get(url).status_code, 200)
                self.client.force_login(self.intruso)
                self.assertEqual(self.client.get(url).status_code, 404)
                self.client.logout()
                self.assertEqual(self.client.get(url).status_code, 302)

    def test_lista_mostra_so_os_proprios(self):
        self.client.force_login(self.intruso)
        r = self.client.get(reverse("pedidos:meus_pedidos"))
        self.assertEqual(len(r.context["pedidos"]), 0)

    def test_item_de_carrinho_alheio(self):
        self.client.force_login(self.intruso)
        for nome in ("remover_do_carrinho", "aumentar_quantidade", "diminuir_quantidade"):
            self.assertEqual(self.client.post(reverse(f"carrinho:{nome}", args=[self.item.id])).status_code, 404)
        self.assertEqual(ItemCarrinho.objects.get().quantidade, 1)

    def test_perfil_ignora_usuario_enviado(self):
        self.user.profile.rua = "Rua da Vítima"
        self.user.profile.save()
        self.client.force_login(self.intruso)
        self.assertNotContains(self.client.get(reverse("perfil")), "Rua da Vítima")
        self.client.post(reverse("perfil"), {"user": self.user.id, "id": self.user.profile.id, "rua": "Invadida"})
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.rua, "Rua da Vítima")

    def test_perfil_rejeita_dados_invalidos(self):
        for campo, valor in (("cpf", "11111111111"), ("cep", "123"), ("telefone", "99"), ("estado", "ZZ"), ("rua", "x" * 201)):
            r = self.client.post(reverse("perfil"), {campo: valor})
            self.assertEqual(r.status_code, 200, campo)
            self.user.profile.refresh_from_db()
            self.assertEqual(getattr(self.user.profile, campo), "")

    def test_staff_sem_permissao(self):
        self.client.force_login(self.staff)
        for url in ("admin:pedidos_pedido_changelist", "admin:pedidos_pagamento_changelist", "pedidos:live_orders"):
            self.assertEqual(self.client.get(reverse(url)).status_code, 403, url)

    def test_staff_com_leitura_ve_mas_nao_altera(self):
        self.conceder("view_pedido", "view_pagamento")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("pedidos:live_orders")).status_code, 200)
        self.assertEqual(self.client.get(reverse("pedidos:pedido_pdf", args=[self.pedido.id])).status_code, 200)
        url = reverse("admin:pedidos_pedido_change", args=[self.pedido.id])
        self.assertNotContains(self.client.get(url), "12345678909")
        self.assertEqual(self.client.post(url, {"status": "pago"}).status_code, 403)

    def test_leitura_nao_libera_acoes_em_massa(self):
        self.conceder("view_pedido")
        self.client.force_login(self.staff)
        self.client.post(reverse("admin:pedidos_pedido_changelist"),
                         {"action": "cancelar_pedidos", "_selected_action": [self.pedido.id]})
        self.conferir("aguardando_pagamento", "pendente", 3)

    def test_pagamento_somente_leitura_ate_para_superusuario(self):
        admin = User.objects.create_superuser("adm", "adm@example.com", "x")
        self.client.force_login(admin)
        self.client.post(reverse("admin:pedidos_pagamento_change", args=[self.pagamento.id]), {"status": "aprovado"})
        self.conferir("aguardando_pagamento", "pendente", 3)
        self.assertEqual(self.client.get(reverse("admin:pedidos_pagamento_add")).status_code, 403)


@override_settings(STORAGES=STORAGES)
class HealthELimitesTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("pedidos:health_check")

    def test_banco_fora_retorna_503_sem_detalhes(self):
        with patch("pedidos.views.connection.cursor", side_effect=DatabaseError("senha do host")), \
             self.assertLogs("pedidos.views", "ERROR"):
            r = self.client.get(self.url)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["database"], "error")
        self.assertNotIn("senha", r.content.decode())

    def test_so_aceita_get(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def _estoura(self, chamada, limite):
        """Chama 2x o limite + 1: estoura mesmo atravessando a virada da janela."""
        codigos = [chamada() for _ in range(2 * limite + 1)]
        self.assertNotEqual(codigos[0], 429)
        self.assertIn(429, codigos)

    @override_settings(RATELIMIT_ENABLE=True)
    def test_limites_por_endpoint(self):
        post = lambda nome, **d: (lambda: self.client.post(reverse(nome), d).status_code)
        with override_settings(EMAIL_BACKEND=LOCMEM):
            for nome, chamada, limite in (
                ("health", lambda: self.client.get(self.url).status_code, 30),
                ("codigo", post("login_code_send", email="a@example.com"), 3),
                ("confirmar", post("login_code_confirm", code="1"), 10),
                ("reset", post("password_reset", email="a@example.com"), 3),
                ("newsletter", post("cadastrar_email_marketing", email="a@example.com"), 5),
                ("avaliacao", post("sobre"), 5),
            ):
                with self.subTest(nome):
                    self._estoura(chamada, limite)

    @override_settings(RATELIMIT_ENABLE=True)
    def test_checkout_limita_por_usuario(self):
        user = User.objects.create_user("c@example.com", "c@example.com", "x")
        self.client.force_login(user)
        self._estoura(lambda: self.client.post(reverse("pedidos:pagamento"), {"metodo": "pix"}).status_code, 20)

    @override_settings(RATELIMIT_ENABLE=True)
    def test_resposta_ajax_e_json(self):
        with patch("django_ratelimit.decorators.is_ratelimited", return_value=True):
            r = self.client.get(self.url, headers={"x-requested-with": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["status"], "erro")
