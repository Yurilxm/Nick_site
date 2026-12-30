"""Regressões da revisão de segurança de 30/12/2026."""
import hashlib
import hmac
import json
import os
import subprocess
import sys
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.checks import run_checks
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from carrinho.models import Carrinho, ItemCarrinho
from pedidos.models import Pagamento, Pedido, PedidoItem
from pedidos.services.gateways.mercadopago_gateway import MercadoPagoGateway
from pedidos.services.pedido_service import criar_pedido
from pedidos.tests_seguranca import STORAGES, BaseCompra
from produtos.models import Produto


def novo_produto(**extra):
    return Produto.objects.create(nome="Caneca", descricao="x", preco=Decimal("10.00"), **extra)


class EstoqueTests(TestCase):
    """O mesmo produto pode ocupar duas linhas do carrinho, com personalizações diferentes."""

    def setUp(self):
        self.user = User.objects.create_user("c@x.com", "c@x.com", "senha-forte-1")
        self.produto = novo_produto(controlar_estoque=True, estoque=5)
        self.carrinho = Carrinho.objects.create(usuario=self.user)

    def linhas(self, *quantidades):
        for n, quantidade in enumerate(quantidades):
            ItemCarrinho.objects.create(carrinho=self.carrinho, produto=self.produto, quantidade=quantidade,
                                        preco_unitario=self.produto.preco, opcoes={"personalizacao": f"nome {n}"})

    def test_soma_das_linhas_nao_passa_do_estoque(self):
        self.linhas(4, 4)
        with self.assertRaises(ValidationError):
            criar_pedido(self.user, self.carrinho, {}, {})
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 5)
        self.assertFalse(Pedido.objects.exists())

    def test_baixa_o_estoque_das_duas_linhas(self):
        self.linhas(2, 3)
        criar_pedido(self.user, self.carrinho, {}, {})
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 0)


@override_settings(MERCADO_PAGO_WEBHOOK_SECRET="segredo-teste")
class WebhookFalhaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("c@x.com", "c@x.com", "senha-forte-1")
        self.pedido = Pedido.objects.create(usuario=self.user, total=Decimal("10.00"), status="aguardando_pagamento")

    def avisar(self, resposta, payment_id="123"):
        manifest = f"id:{payment_id};request-id:r1;ts:1;"
        v1 = hmac.new(b"segredo-teste", manifest.encode(), hashlib.sha256).hexdigest()
        with patch("pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk") as sdk:
            sdk.return_value.payment.return_value.get.return_value = resposta
            return self.client.post(
                f"{reverse('pedidos:webhook_mercadopago')}?data.id={payment_id}",
                data=json.dumps({"data": {"id": payment_id}}), content_type="application/json",
                headers={"x-signature": f"ts=1,v1={v1}", "x-request-id": "r1"},
            )

    def test_erro_da_api_pede_novo_envio(self):
        """Responder 200 aqui faria o Mercado Pago desistir de um pagamento já feito."""
        Pagamento.objects.create(pedido=self.pedido, metodo="pix", transaction_id="123")
        for codigo in (401, 429, 500):
            resposta = self.avisar({"status": codigo, "response": {"status": codigo, "message": "erro"}})
            self.assertEqual(resposta.status_code, 500, codigo)
        self.assertEqual(self.avisar({"status": 200, "response": {"status": "approved"}}).status_code, 200)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.status, "pago")

    def test_pagamento_inexistente_nao_gera_reenvio(self):
        resposta = self.avisar({"status": 404, "response": {"status": 404}})
        self.assertEqual(resposta.status_code, 200)

    def test_pagamento_aprovado_sem_registro_local_vira_erro_no_log(self):
        with self.assertLogs("pedidos.webhooks.mercadopago_webhook", "ERROR") as log:
            resposta = self.avisar({"status": 200, "response": {
                "status": "approved", "external_reference": str(self.pedido.id)}})
        self.assertEqual(resposta.status_code, 200)
        self.assertIn(f"pedido={self.pedido.id}", log.output[0])

    def test_cobrancas_levam_a_referencia_do_pedido(self):
        with patch("pedidos.services.gateways.mercadopago_gateway._get_mercadopago_sdk") as sdk:
            criar = sdk.return_value.payment.return_value.create
            criar.return_value = {"response": {}}
            gateway = MercadoPagoGateway()
            gateway.criar_pix(self.pedido)
            gateway.criar_boleto(self.pedido)
            gateway.criar_cartao(self.pedido, "token", "1", "visa")
        for chamada in criar.call_args_list:
            self.assertEqual(chamada.args[0]["external_reference"], str(self.pedido.id))


class CartaoEmAnaliseTests(BaseCompra):
    @patch("pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_cartao",
           return_value={"id": "9", "status": "in_process"})
    def test_nao_convida_a_pagar_de_novo(self, cobrar):
        self.sessao(tipo_entrega="retirada", endereco={"nome_completo": "Cliente"})
        dados = {"metodo": "cartao", "cpf": "12345678909"}
        resposta = self.client.post(reverse("pedidos:pagamento"), dados, follow=True)
        pedido = Pedido.objects.get()
        self.assertRedirects(resposta, reverse("pedidos:pedido_detalhe", args=[pedido.id]))
        self.assertContains(resposta, "em análise")
        self.assertEqual(pedido.status, "aguardando_pagamento")
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 4)
        self.client.post(reverse("pedidos:pagamento"), dados)
        self.assertEqual(cobrar.call_count, 1)


@override_settings(STORAGES=STORAGES)
class EntradaInesperadaTests(TestCase):
    def test_link_de_verificacao_com_token_malformado(self):
        user = User.objects.create_user("c@x.com", "c@x.com", "senha-forte-1")
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        resposta = self.client.get(reverse("verify_email", args=[uid, "nao-e-uuid"]))
        self.assertRedirects(resposta, reverse("login"))

    def test_admin_abre_pedido_com_opcoes_do_cliente(self):
        admin = User.objects.create_superuser("adm", "adm@x.com", "senha-forte-1")
        pedido = Pedido.objects.create(usuario=admin, total=Decimal("10.00"))
        PedidoItem.objects.create(pedido=pedido, produto=novo_produto(), quantidade=1, preco_unitario=Decimal("10.00"),
                                  opcoes={"1": ["999"], "2": ["7", "x"], "personalizacao": "<b>Ana</b>"})
        self.client.force_login(admin)
        resposta = self.client.get(reverse("admin:pedidos_pedido_change", args=[pedido.id]))
        self.assertContains(resposta, "&lt;b&gt;Ana&lt;/b&gt;")


class ConfiguracaoTests(SimpleTestCase):
    def test_ambiente_desconhecido_nao_sobe(self):
        """'prod' cairia em desenvolvimento: SQLite, sem MFA e sem limite de tentativas."""
        env = {**os.environ, "ENVIRONMENT": "prod", "DEBUG": "False"}
        saida = subprocess.run([sys.executable, "-c", "import site_nick.settings"], cwd=settings.BASE_DIR,
                               env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(saida.returncode, 0)
        self.assertIn("ENVIRONMENT", saida.stderr)

    @override_settings(ENVIRONMENT="production", MERCADO_PAGO_WEBHOOK_SECRET="")
    def test_check_deploy_avisa_webhook_sem_segredo(self):
        self.assertIn("pedidos.W001", [m.id for m in run_checks(include_deployment_checks=True)])

    @override_settings(ENVIRONMENT="production", MERCADO_PAGO_WEBHOOK_SECRET="x")
    def test_check_deploy_sem_aviso_quando_configurado(self):
        self.assertNotIn("pedidos.W001", [m.id for m in run_checks(include_deployment_checks=True)])
