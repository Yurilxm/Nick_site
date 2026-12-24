"""Regressões das falhas encontradas na auditoria de segurança."""
import hashlib
import hmac
import json
import logging
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from app.models import LoginCode
from carrinho.models import Carrinho, ItemCarrinho
from pedidos.models import Pagamento, Pedido
from pedidos.webhooks.mercadopago_webhook import _validar_assinatura
from produtos.models import Produto
from site_nick.client_ip import obter_ip
from site_nick.log_filters import ScrubFormatter, ScrubSensitiveFilter

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
OPCOES = [
    {"id": 1, "nome": "PAC", "transportadora": "Correios", "preco": "15.00", "prazo": 5},
    {"id": 2, "nome": "SEDEX", "transportadora": "Correios", "preco": "30.00", "prazo": 2},
]
ENDERECO = {
    "nome_completo": "Cliente", "cep": "22041001", "rua": "Rua Teste", "numero": "1",
    "complemento": "", "bairro": "Centro", "cidade": "Rio", "estado": "RJ",
}
PIX = {"id": "777", "point_of_interaction": {"transaction_data": {"qr_code": "x", "qr_code_base64": "y"}}}


@override_settings(STORAGES=STORAGES)
class BaseCompra(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("c@example.com", "c@example.com", "password123")
        self.produto = Produto.objects.create(
            nome="Caneca", preco=Decimal("100.00"), controlar_estoque=True, estoque=5
        )
        self.carrinho = Carrinho.objects.create(usuario=self.user)
        self.item = ItemCarrinho.objects.create(
            carrinho=self.carrinho, produto=self.produto, quantidade=1, preco_unitario=self.produto.preco
        )
        self.client.force_login(self.user)

    def sessao(self, **dados):
        s = self.client.session
        s.update(dados)
        s.save()

    def selecionar(self, corpo):
        return self.client.post(
            reverse("carrinho:selecionar_frete"), json.dumps(corpo), content_type="application/json"
        )


class FreteTests(BaseCompra):
    def cotar(self):
        with patch("carrinho.views.calcular_frete_melhor_envio", return_value=OPCOES):
            self.client.post(reverse("carrinho:calcular_frete"), {"cep": "22041001"})

    def test_preco_enviado_pelo_navegador_e_ignorado(self):
        self.cotar()
        r = self.selecionar({"id": "2", "valor": "0.01", "cep": "22041001"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.session["frete"]["valor"], "30.00")

    def test_opcao_sem_cotacao_e_recusada(self):
        self.assertEqual(self.selecionar({"id": 1, "valor": "0"}).status_code, 400)
        self.cotar()
        self.assertEqual(self.selecionar({"id": 99}).status_code, 400)
        self.assertEqual(self.selecionar([]).status_code, 400)

    def test_mudar_carrinho_invalida_cotacao(self):
        self.cotar()
        self.client.post(reverse("carrinho:aumentar_quantidade", args=[self.item.id]))
        self.assertEqual(self.selecionar({"id": 1}).status_code, 400)
        self.client.get(reverse("carrinho:ver_carrinho"))
        self.assertNotIn("frete", self.client.session)

    @patch("pedidos.views.calcular_frete_melhor_envio", return_value=[])
    def test_entrega_sem_frete_nao_gera_pedido(self, _):
        self.sessao(tipo_entrega="entrega", endereco=ENDERECO)
        r = self.client.post(reverse("pedidos:pagamento"), {"metodo": "pix"})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Pedido.objects.exists())


class PagamentoTests(BaseCompra):
    def setUp(self):
        super().setUp()
        self.sessao(tipo_entrega="retirada", endereco={"nome_completo": "Cliente"})

    @patch("pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_pix", return_value=PIX)
    def test_pix_cobra_preco_atual_do_produto(self, criar_pix):
        self.produto.preco = Decimal("200.00")
        self.produto.save()
        self.client.post(reverse("pedidos:pagamento"), {"metodo": "pix"})
        self.assertEqual(criar_pix.call_args.kwargs["valor"], Decimal("190.00"))

    @patch("pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_pix", return_value={})
    def test_falha_no_gateway_devolve_estoque(self, _):
        r = self.client.post(reverse("pedidos:pagamento"), {"metodo": "pix"})
        self.assertEqual(r.status_code, 500)
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 5)
        self.assertEqual(Pedido.objects.get().status, "cancelado")

    @patch("pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_cartao",
           return_value={"id": "888", "status": "rejected"})
    def test_cartao_recusado_devolve_estoque(self, _):
        self.client.post(reverse("pedidos:pagamento"), {"metodo": "cartao", "cpf": "12345678909"})
        self.produto.refresh_from_db()
        self.assertEqual(self.produto.estoque, 5)
        self.assertEqual(Pagamento.objects.get().status, "recusado")


@override_settings(STORAGES=STORAGES, MERCADO_PAGO_WEBHOOK_SECRET="segredo")
class WebhookTests(TestCase):
    def assinar(self, manifest):
        return hmac.new(b"segredo", manifest.encode(), hashlib.sha256).hexdigest()

    def requisicao(self, v1, ts="1700000000"):
        return RequestFactory().post(
            "/w/?data.id=ABC1", headers={"x-signature": f"ts={ts},v1={v1}", "x-request-id": "req"}
        )

    def test_assinatura_no_formato_da_documentacao(self):
        v1 = self.assinar("id:abc1;request-id:req;ts:1700000000;")
        self.assertTrue(_validar_assinatura(self.requisicao(v1)))
        self.assertFalse(_validar_assinatura(self.requisicao(v1, ts="1700000001")))

    def test_assinatura_sem_ts_no_manifest_e_recusada(self):
        self.assertFalse(_validar_assinatura(self.requisicao(self.assinar("id:abc1;request-id:req;"))))

    @patch("pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk")
    @patch("pedidos.models.Pedido._enviar_email", side_effect=None)
    def test_charged_back_cancela(self, _, get_sdk):
        sdk = MagicMock()
        sdk.payment.return_value.get.return_value = {"response": {"status": "charged_back"}}
        get_sdk.return_value = sdk
        pedido = Pedido.objects.create(total=10, status="pago")
        Pagamento.objects.create(pedido=pedido, metodo="cartao", transaction_id="55", status="aprovado")
        v1 = self.assinar("id:55;request-id:req;ts:1;")
        r = self.client.post(
            reverse("pedidos:webhook_mercadopago") + "?data.id=55", "{}", content_type="application/json",
            headers={"x-signature": f"ts=1,v1={v1}", "x-request-id": "req"},
        )
        self.assertEqual(r.status_code, 200)
        pedido.refresh_from_db()
        self.assertEqual(pedido.status, "cancelado")


@override_settings(STORAGES=STORAGES, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class LoginCodigoTests(TestCase):
    def setUp(self):
        self.vitima = User.objects.create_user("v@example.com", "v@example.com", "password123")
        self.confirmar = reverse("login_code_confirm")

    def pedir(self, email):
        return self.client.post(reverse("login_code_send"), {"email": email})

    def logado(self):
        return "_auth_user_id" in self.client.session

    def test_codigo_de_outra_pessoa_nao_serve(self):
        LoginCode.create_code("v@example.com", "123456")
        self.client.post(self.confirmar, {"code": "123456"})
        self.assertFalse(self.logado())
        self.pedir("atacante@example.com")
        self.client.post(self.confirmar, {"code": "123456"})
        self.assertFalse(self.logado())

    def test_bloqueia_apos_cinco_erros(self):
        self.pedir("v@example.com")
        LoginCode.objects.update(code="123456")
        for _ in range(5):
            self.client.post(self.confirmar, {"code": "000000"})
        self.client.post(self.confirmar, {"code": "123456"})
        self.assertFalse(self.logado())

    def test_equipe_nao_recebe_codigo(self):
        User.objects.create_user("adm@example.com", "adm@example.com", "password123", is_staff=True)
        self.pedir("ADM@example.com")
        self.assertEqual(len(mail.outbox), 0)

    def test_limite_por_email(self):
        for _ in range(7):
            self.pedir("v@example.com")
        self.assertEqual(len(mail.outbox), 5)

    def test_senha_de_conta_nao_verificada_e_descartada(self):
        self.pedir("v@example.com")
        LoginCode.objects.update(code="123456")
        self.client.post(self.confirmar, {"code": "123456"})
        self.assertTrue(self.logado())
        self.vitima.refresh_from_db()
        self.assertFalse(self.vitima.check_password("password123"))


@override_settings(STORAGES=STORAGES, EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ContaTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("v@example.com", "v@example.com", "password123")

    def test_open_redirect_no_login(self):
        self.user.profile.email_verified = True
        self.user.profile.save()
        r = self.client.post(
            reverse("login") + "?next=https://evil.example/",
            {"login_submit": "1", "username": "v@example.com", "password": "password123"},
        )
        self.assertRedirects(r, reverse("home"))

    def test_reenvio_de_verificacao_exige_sessao_e_post(self):
        url = reverse("resend_verification", args=[self.user.id])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url)
        self.assertEqual(len(mail.outbox), 0)

    def test_pagina_de_verificacao_sem_sessao(self):
        self.assertEqual(self.client.get(reverse("verification_email")).status_code, 200)

    def test_senha_comum_recusada_no_cadastro(self):
        self.client.post(reverse("login"), {
            "register_submit": "1", "nome": "Ana Silva", "email": "a@example.com",
            "password1": "password123", "password2": "password123",
        })
        self.assertFalse(User.objects.filter(email="a@example.com").exists())

    def test_admin_nao_exibe_cpf_completo(self):
        admin = User.objects.create_superuser("adm@example.com", "adm@example.com", "password123")
        pedido = Pedido.objects.create(usuario=self.user, total=10, cpf="12345678909")
        self.client.force_login(admin)
        r = self.client.get(reverse("admin:pedidos_pedido_change", args=[pedido.id]))
        self.assertNotContains(r, "12345678909")
        self.assertContains(r, "***.***.789-09")

    def test_staff_sem_permissao_nao_ve_pedidos(self):
        staff = User.objects.create_user("s@example.com", "s@example.com", "password123", is_staff=True)
        pedido = Pedido.objects.create(usuario=self.user, total=10)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("pedidos:live_orders")).status_code, 403)
        self.assertEqual(self.client.get(reverse("pedidos:pedido_pdf", args=[pedido.id])).status_code, 404)

    def test_headers_csp(self):
        self.assertIn("frame-ancestors 'none'", self.client.get(reverse("home"))["Content-Security-Policy"])


@override_settings(STORAGES=STORAGES, RATELIMIT_ENABLE=True)
class RateLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def tentar(self, url, ip):
        return self.client.post(url, {"username": "x", "password": "y"}, headers={"cf-connecting-ip": ip}).status_code

    def test_admin_e_loja_limitam_por_ip_real(self):
        for nome in ("admin:login", "login"):
            url = reverse(nome)
            respostas = [self.tentar(url, "203.0.113.1") for _ in range(25)]
            self.assertEqual(respostas[0], 200)
            # 25 tentativas: passa do limite mesmo que caiam em duas janelas de 1 minuto
            self.assertIn(429, respostas)
            self.assertEqual(self.tentar(url, "203.0.113.2"), 200)

    def test_ip_invalido_cai_para_remote_addr(self):
        r = RequestFactory().get("/", headers={"cf-connecting-ip": "lixo"})
        self.assertEqual(obter_ip(r), "127.0.0.1")


class LogTests(SimpleTestCase):
    def test_traceback_e_argumentos_sao_mascarados(self):
        try:
            raise ValueError("cpf 123.456.789-09 de ana@example.com")
        except ValueError as e:
            record = logging.LogRecord(
                "x", logging.ERROR, "f", 1, "token=%s user=%d", ("abc123", 7), (type(e), e, e.__traceback__)
            )
        ScrubSensitiveFilter().filter(record)
        texto = ScrubFormatter("%(message)s").format(record)
        for vazamento in ("123.456.789-09", "ana@", "abc123"):
            self.assertNotIn(vazamento, texto)
        self.assertIn("user=7", texto)


class StorageTests(SimpleTestCase):
    @patch("site_nick.storage.cloudinary.uploader.upload", return_value={"secure_url": "https://x/y.jpg"})
    def test_upload_nao_sobrescreve_foto_existente(self, upload):
        from site_nick.storage import CloudinaryMediaStorage
        for _ in range(2):
            CloudinaryMediaStorage()._save("avaliacoes/foto.jpg", b"")
        ids = {c.kwargs["public_id"] for c in upload.call_args_list}
        self.assertEqual(len(ids), 2)
        self.assertFalse(upload.call_args.kwargs["overwrite"])
