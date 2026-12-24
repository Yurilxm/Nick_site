from django.test import TestCase, Client
from django.test.utils import override_settings
from django.urls import reverse
from django.contrib.auth.models import Permission, User
from unittest.mock import patch, MagicMock
from decimal import Decimal
from produtos.models import Produto, Categoria
from carrinho.models import Carrinho, ItemCarrinho
from .models import Pedido, PedidoItem, Pagamento
from .services.pedido_service import criar_pedido, liberar_estoque_pedido
from .services.antifraude_service import validar_pedido_com_motivo
import json
import threading
import time

STATIC_STORAGE_OVERRIDE = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class PedidoTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='teste@example.com', email='teste@example.com', password='password123')
        self.user.profile.email_verified = True
        self.user.profile.save()
        self.categoria = Categoria.objects.create(nome='Canecas', slug='canecas')
        self.produto = Produto.objects.create(
            nome='Caneca Personalizada',
            slug='caneca-personalizada',
            preco=Decimal('29.90'),
            ativo=True,
        )
        self.produto.categoria.add(self.categoria)
        self.carrinho = Carrinho.objects.create(usuario=self.user)
        self.item = ItemCarrinho.objects.create(carrinho=self.carrinho, produto=self.produto, quantidade=2, preco_unitario=Decimal('29.90'))

    def criar_pedido_retirada(self):
        endereco = {
            'nome_completo': 'Teste User',
            'cep': '',
            'rua': '',
            'numero': '',
            'bairro': '',
            'cidade': '',
            'estado': '',
        }
        pedido = criar_pedido(
            usuario=self.user,
            carrinho=self.carrinho,
            frete={},
            endereco=endereco,
            cpf=None,
        )
        pedido.tipo_entrega = 'retirada'
        pedido.whatsapp_retirada = '21999999999'
        pedido.status = 'aguardando_pagamento'
        pedido.save()
        return pedido

    # =====================================================
    # Retirada
    # =====================================================
    def test_retirada_total_sem_frete(self):
        pedido = self.criar_pedido_retirada()
        self.assertEqual(pedido.total, Decimal('59.80'))  # 2 x 29.90
        self.assertEqual(pedido.valor_frete, Decimal('0.00'))
        self.assertTrue(pedido.is_retirada)

    @patch('pedidos.views.calcular_frete_melhor_envio')
    def test_view_pagamento_retirada_sem_frete(self, mock_frete):
        self.client.login(username='teste@example.com', password='password123')
        # Limpa o carrinho para ter apenas 1 item
        self.carrinho.itens.all().delete()
        # Simula sessão de retirada
        session = self.client.session
        session['tipo_entrega'] = 'retirada'
        session['whatsapp_retirada'] = '21999999999'
        session.save()
        # Adiciona 1 item ao carrinho
        self.client.post(reverse('carrinho:adicionar_ao_carrinho', args=[self.produto.id]), {'quantidade': 1})
        response = self.client.get(reverse('pedidos:pagamento'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Frete')
        self.assertContains(response, 'Retirada na loja')
        # Verifica que o total exibido é apenas o produto
        self.assertContains(response, '29,90')

    # =====================================================
    # Pagamento PIX
    # =====================================================
    @patch('pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_pix')
    def test_view_pagamento_pix_retirada(self, mock_criar_pix):
        mock_criar_pix.return_value = {
            'id': '123456',
            'point_of_interaction': {
                'transaction_data': {
                    'qr_code': '000201...',
                    'qr_code_base64': 'base64string'
                }
            }
        }
        self.client.login(username='teste@example.com', password='password123')
        # Limpa o carrinho para ter apenas 1 item
        self.carrinho.itens.all().delete()
        # Configura sessão para retirada
        session = self.client.session
        session['tipo_entrega'] = 'retirada'
        session['whatsapp_retirada'] = '21999999999'
        session['endereco'] = {'nome_completo': 'Teste User', 'cep': '', 'rua': '', 'numero': '', 'bairro': '', 'cidade': '', 'estado': ''}
        session.save()
        # Adiciona 1 item
        self.client.post(reverse('carrinho:adicionar_ao_carrinho', args=[self.produto.id]), {'quantidade': 1})
        # Faz POST para pagamento PIX
        response = self.client.post(reverse('pedidos:pagamento'), {'metodo': 'pix'}, follow=True)
        self.assertEqual(response.status_code, 200)
        # Verifica que um pedido foi criado
        pedido = Pedido.objects.latest('id')
        self.assertEqual(pedido.tipo_entrega, 'retirada')
        self.assertEqual(pedido.whatsapp_retirada, '21999999999')
        self.assertEqual(pedido.total, Decimal('29.90'))  # sem frete
        # Verifica que a página PIX foi renderizada
        self.assertTemplateUsed(response, 'pedidos/pagamentos/pix.html')

    # =====================================================
    # Webhook
    # =====================================================
    @patch('pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk')
    @patch('pedidos.webhooks.mercadopago_webhook._validar_assinatura')
    def test_webhook_aprovado_atualiza_pedido(self, mock_validar, mock_get_sdk):
        mock_validar.return_value = True
        # Mock do SDK lazy
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.payment.return_value.get.return_value = {'response': {'status': 'approved'}}
        mock_get_sdk.return_value = mock_sdk_instance

        pedido = Pedido.objects.create(usuario=self.user, total=59.80, status='aguardando_pagamento')
        pagamento = Pagamento.objects.create(pedido=pedido, metodo='pix', transaction_id='123456', status='pendente')
        url = reverse('pedidos:webhook_mercadopago')
        response = self.client.post(url, data=json.dumps({'data': {'id': '123456'}}), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        pagamento.refresh_from_db()
        pedido.refresh_from_db()
        self.assertEqual(pagamento.status, 'aprovado')
        self.assertEqual(pedido.status, 'pago')

    @patch('pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk')
    @patch('pedidos.webhooks.mercadopago_webhook._validar_assinatura')
    def test_webhook_status_nao_aprovado_nao_muda(self, mock_validar, mock_get_sdk):
        mock_validar.return_value = True
        # Mock do SDK lazy
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.payment.return_value.get.return_value = {'response': {'status': 'pending'}}
        mock_get_sdk.return_value = mock_sdk_instance

        pedido = Pedido.objects.create(usuario=self.user, total=59.80, status='aguardando_pagamento')
        pagamento = Pagamento.objects.create(pedido=pedido, metodo='pix', transaction_id='123456', status='pendente')
        url = reverse('pedidos:webhook_mercadopago')
        response = self.client.post(url, data=json.dumps({'data': {'id': '123456'}}), content_type='application/json')
        self.assertEqual(response.status_code, 200)
        pagamento.refresh_from_db()
        pedido.refresh_from_db()
        self.assertEqual(pagamento.status, 'pendente')
        self.assertEqual(pedido.status, 'aguardando_pagamento')

    def test_webhook_assinatura_invalida(self):
        url = reverse('pedidos:webhook_mercadopago')
        response = self.client.post(url, data=json.dumps({'data': {'id': '123456'}}), content_type='application/json')
        self.assertEqual(response.status_code, 400)

    # =====================================================
    # PDF
    # =====================================================
    def test_pdf_retirada_gera_pdf(self):
        pedido = self.criar_pedido_retirada()
        self.client.login(username='teste@example.com', password='password123')
        url = reverse('pedidos:pedido_pdf', args=[pedido.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    # =====================================================
    # Admin Ficha de Produção
    # =====================================================
    def test_admin_ficha_producao_retirada(self):
        from pedidos.admin import PedidoAdmin
        pedido = self.criar_pedido_retirada()
        admin = PedidoAdmin(Pedido, None)
        html = admin.ficha_producao(pedido)
        self.assertIn('Retirada na loja', html)
        self.assertIn('21999999999', html)
        self.assertNotIn('CEP', html)  # não deve exibir CEP para retirada


@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class NovosTestesCriticos(TestCase):
    """
    Novos testes cobrindo cenários críticos:
    - Clique duplo no checkout (idempotência)
    - Produto sob encomenda vs. disputa pelo último item com estoque limitado
    - Webhook duplicado e estorno/cancelamento
    - Acesso não autorizado e ID inexistente no PDF
    - Mascaramento de CPF
    """

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='teste@example.com', email='teste@example.com', password='password123')
        self.user.profile.email_verified = True
        self.user.profile.save()
        self.user2 = User.objects.create_user(username='teste2@example.com', email='teste2@example.com', password='password123')
        self.user2.profile.email_verified = True
        self.user2.profile.save()
        self.categoria = Categoria.objects.create(nome='Canecas', slug='canecas')

    def _criar_pedido_retirada(self, user=None):
        """Cria um pedido de retirada para o usuário especificado (padrão: self.user)."""
        if user is None:
            user = self.user
        endereco = {
            'nome_completo': 'Teste User',
            'cep': '',
            'rua': '',
            'numero': '',
            'bairro': '',
            'cidade': '',
            'estado': '',
        }
        carrinho = Carrinho.objects.create(usuario=user)
        produto = Produto.objects.create(
            nome='Caneca Teste', slug='caneca-teste-pedido', preco=Decimal('29.90'), ativo=True
        )
        produto.categoria.add(self.categoria)
        ItemCarrinho.objects.create(carrinho=carrinho, produto=produto, quantidade=1, preco_unitario=produto.preco)
        pedido = criar_pedido(
            usuario=user,
            carrinho=carrinho,
            frete={},
            endereco=endereco,
            cpf=None,
        )
        pedido.tipo_entrega = 'retirada'
        pedido.whatsapp_retirada = '21999999999'
        pedido.status = 'aguardando_pagamento'
        pedido.save()
        return pedido

    def _setup_carrinho_com_produto(self, user, produto, quantidade=1):
        """Helper para configurar carrinho e sessão para checkout."""
        self.client.login(username=user.username, password='password123')
        # Usa obter_carrinho para evitar duplicatas
        from carrinho.services import obter_carrinho
        # Cria request mock para obter_carrinho
        from django.test import RequestFactory
        factory = RequestFactory()
        request = factory.post('/')
        request.user = user
        request.session = self.client.session
        carrinho = obter_carrinho(request)
        # Limpa itens existentes
        carrinho.itens.all().delete()
        ItemCarrinho.objects.create(carrinho=carrinho, produto=produto, quantidade=quantidade, preco_unitario=produto.preco)
        session = self.client.session
        session['tipo_entrega'] = 'retirada'
        session['whatsapp_retirada'] = '21999999999'
        session['endereco'] = {'nome_completo': 'Teste User', 'cep': '', 'rua': '', 'numero': '', 'bairro': '', 'cidade': '', 'estado': ''}
        session.save()
        return carrinho

    # =====================================================
    # 1. Clique duplo no checkout (idempotência)
    # =====================================================
    @patch('pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_pix')
    def test_checkout_clique_duplo_nao_cria_pedidos_duplicados(self, mock_criar_pix):
        """
        Testa que o lock de sessão impede criação de pedidos duplicados.
        Simula race condition definindo o lock na sessão antes do segundo POST.
        """
        from django.utils import timezone
        from pedidos.views import CHECKOUT_LOCK_SESSION_KEY

        produto = Produto.objects.create(nome='Caneca Teste', slug='caneca-teste-duplo', preco=Decimal('29.90'), ativo=True)
        produto.categoria.add(self.categoria)

        # Mock retorna transaction_ids únicos para cada chamada
        call_count = {'count': 0}
        def mock_pix_side_effect(*args, **kwargs):
            call_count['count'] += 1
            return {
                'id': f'123456_{call_count["count"]}',
                'point_of_interaction': {'transaction_data': {'qr_code': '000201...', 'qr_code_base64': 'base64'}}
            }
        mock_criar_pix.side_effect = mock_pix_side_effect

        # Prepara carrinho e sessão
        self.client.login(username=self.user.username, password='password123')
        from carrinho.services import obter_carrinho
        from django.test import RequestFactory
        factory = RequestFactory()
        request = factory.post('/')
        request.user = self.user
        request.session = self.client.session
        carrinho = obter_carrinho(request)
        carrinho.itens.all().delete()
        ItemCarrinho.objects.create(carrinho=carrinho, produto=produto, quantidade=1, preco_unitario=produto.preco)
        session = self.client.session
        session['tipo_entrega'] = 'retirada'
        session['whatsapp_retirada'] = '21999999999'
        session['endereco'] = {'nome_completo': 'Teste User', 'cep': '', 'rua': '', 'numero': '', 'bairro': '', 'cidade': '', 'estado': ''}
        session.save()

        # Primeiro POST - deve criar o pedido (200)
        response1 = self.client.post(reverse('pedidos:pagamento'), {'metodo': 'pix'})
        self.assertEqual(response1.status_code, 200, f"Primeiro POST falhou: {response1.status_code}")

        # Simula race condition: define lock manualmente na sessão ANTES do segundo POST
        # (como se o primeiro request ainda estivesse processando)
        session = self.client.session
        session[CHECKOUT_LOCK_SESSION_KEY] = {
            "timestamp": timezone.now().timestamp(),
            "user_id": self.user.id,
        }
        session.save()

        # Segundo POST - deve ser bloqueado pelo lock (429)
        response2 = self.client.post(reverse('pedidos:pagamento'), {'metodo': 'pix'})
        self.assertEqual(response2.status_code, 429, f"Segundo POST deveria ser bloqueado: {response2.status_code}")

        # Verifica que só existe UM pedido
        pedidos = Pedido.objects.filter(usuario=self.user)
        self.assertEqual(pedidos.count(), 1, f"Esperava 1 pedido, encontrou {pedidos.count()}")

    # =====================================================
    # 2. Produto sob encomenda vs. estoque limitado
    # =====================================================
    def test_produto_sob_encomenda_sem_estoque_fisico_permite_compra(self):
        """
        Produto com controlar_estoque=False (sob encomenda) deve permitir compra
        mesmo com estoque = 0.
        """
        produto = Produto.objects.create(
            nome='Caneca Sob Encomenda',
            slug='caneca-sob-encomenda',
            preco=Decimal('29.90'),
            ativo=True,
            controlar_estoque=False,  # Sob encomenda
            estoque=0
        )
        produto.categoria.add(self.categoria)

        self._setup_carrinho_com_produto(self.user, produto)

        with patch('pedidos.services.gateways.mercadopago_gateway.MercadoPagoGateway.criar_pix') as mock_pix:
            mock_pix.return_value = {
                'id': '123456',
                'point_of_interaction': {'transaction_data': {'qr_code': '000201...', 'qr_code_base64': 'base64'}}
            }
            response = self.client.post(reverse('pedidos:pagamento'), {'metodo': 'pix'})
            self.assertEqual(response.status_code, 200)

        pedido = Pedido.objects.latest('id')
        self.assertEqual(pedido.status, 'aguardando_pagamento')
        self.assertEqual(pedido.itens.count(), 1)

    def test_disputa_ultimo_item_estoque_limitado_apenas_um_vence(self):
        """
        Dois usuários tentam comprar o último item de um produto COM controle de estoque.
        Apenas um deve conseguir; o outro deve receber erro de estoque insuficiente.
        """
        produto = Produto.objects.create(
            nome='Agenda Limitada',
            slug='agenda-limitada',
            preco=Decimal('49.90'),
            ativo=True,
            controlar_estoque=True,  # Estoque controlado
            estoque=1  # Apenas 1 unidade
        )
        produto.categoria.add(self.categoria)

        # Usuário 1 prepara checkout
        carrinho1 = Carrinho.objects.create(usuario=self.user)
        ItemCarrinho.objects.create(carrinho=carrinho1, produto=produto, quantidade=1, preco_unitario=produto.preco)

        # Usuário 2 prepara checkout
        carrinho2 = Carrinho.objects.create(usuario=self.user2)
        ItemCarrinho.objects.create(carrinho=carrinho2, produto=produto, quantidade=1, preco_unitario=produto.preco)

        # Simula criação de pedidos concorrentes via service (sem lock de sessão HTTP)
        from pedidos.services.pedido_service import criar_pedido
        endereco = {'nome_completo': 'Teste', 'cep': '', 'rua': '', 'numero': '', 'bairro': '', 'cidade': '', 'estado': ''}

        # Usuário 1 cria pedido primeiro (deve funcionar)
        pedido1 = criar_pedido(usuario=self.user, carrinho=carrinho1, frete={}, endereco=endereco, cpf=None)
        self.assertEqual(pedido1.status, 'criado')
        produto.refresh_from_db()
        self.assertEqual(produto.estoque, 0)

        # Usuário 2 tenta criar pedido (deve falhar com ValidationError de estoque insuficiente)
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError) as cm:
            criar_pedido(usuario=self.user2, carrinho=carrinho2, frete={}, endereco=endereco, cpf=None)
        self.assertIn('Estoque insuficiente', str(cm.exception))

    # =====================================================
    # 3. Webhook duplicado e estorno/cancelamento
    # =====================================================
    @patch('pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk')
    @patch('pedidos.webhooks.mercadopago_webhook._validar_assinatura')
    def test_webhook_duplicado_idempotente(self, mock_validar, mock_get_sdk):
        """
        Mesmo payment_id enviado duas vezes no webhook: deve processar apenas uma vez.
        """
        mock_validar.return_value = True
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.payment.return_value.get.return_value = {'response': {'status': 'approved'}}
        mock_get_sdk.return_value = mock_sdk_instance

        pedido = Pedido.objects.create(usuario=self.user, total=Decimal('59.80'), status='aguardando_pagamento')
        pagamento = Pagamento.objects.create(pedido=pedido, metodo='pix', transaction_id='123456', status='pendente')

        url = reverse('pedidos:webhook_mercadopago')
        payload = json.dumps({'data': {'id': '123456'}})

        # Primeiro webhook
        response1 = self.client.post(url, data=payload, content_type='application/json')
        self.assertEqual(response1.status_code, 200)

        # Segundo webhook (duplicado)
        response2 = self.client.post(url, data=payload, content_type='application/json')
        self.assertEqual(response2.status_code, 200)

        # Verifica que status não mudou após o segundo (idempotente)
        pagamento.refresh_from_db()
        pedido.refresh_from_db()
        self.assertEqual(pagamento.status, 'aprovado')
        self.assertEqual(pedido.status, 'pago')

    @patch('pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk')
    @patch('pedidos.webhooks.mercadopago_webhook._validar_assinatura')
    def test_webhook_cancelled_libera_estoque(self, mock_validar, mock_get_sdk):
        """
        Webhook com status 'cancelled' deve cancelar o pedido e liberar estoque.
        """
        mock_validar.return_value = True
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.payment.return_value.get.return_value = {'response': {'status': 'cancelled'}}
        mock_get_sdk.return_value = mock_sdk_instance

        produto = Produto.objects.create(
            nome='Produto Teste Estoque',
            slug='produto-teste-estoque',
            preco=Decimal('29.90'),
            ativo=True,
            controlar_estoque=True,
            estoque=5
        )
        produto.categoria.add(self.categoria)

        carrinho = Carrinho.objects.create(usuario=self.user)
        ItemCarrinho.objects.create(carrinho=carrinho, produto=produto, quantidade=2, preco_unitario=produto.preco)

        pedido = criar_pedido(usuario=self.user, carrinho=carrinho, frete={}, endereco={'nome_completo': 'Teste'}, cpf=None)
        pedido.status = 'aguardando_pagamento'
        pedido.save()

        pagamento = Pagamento.objects.create(pedido=pedido, metodo='pix', transaction_id='999999', status='pendente')

        produto.refresh_from_db()
        self.assertEqual(produto.estoque, 3)  # 5 - 2 = 3 reservados

        # Webhook de cancelamento
        url = reverse('pedidos:webhook_mercadopago')
        response = self.client.post(url, data=json.dumps({'data': {'id': '999999'}}), content_type='application/json')
        self.assertEqual(response.status_code, 200)

        # Verifica que pedido foi cancelado e estoque liberado
        pedido.refresh_from_db()
        produto.refresh_from_db()
        self.assertEqual(pedido.status, 'cancelado')
        self.assertEqual(produto.estoque, 5)  # Estoque devolvido

    @patch('pedidos.webhooks.mercadopago_webhook._get_mercadopago_sdk')
    @patch('pedidos.webhooks.mercadopago_webhook._validar_assinatura')
    def test_webhook_chback_pending_cancela_pedido(self, mock_validar, mock_get_sdk):
        """
        Webhook com status 'chback_pending' (chargeback) deve cancelar pedido.
        """
        mock_validar.return_value = True
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.payment.return_value.get.return_value = {'response': {'status': 'chback_pending'}}
        mock_get_sdk.return_value = mock_sdk_instance

        pedido = Pedido.objects.create(usuario=self.user, total=Decimal('59.80'), status='aguardando_pagamento')
        pagamento = Pagamento.objects.create(pedido=pedido, metodo='pix', transaction_id='888888', status='pendente')

        url = reverse('pedidos:webhook_mercadopago')
        response = self.client.post(url, data=json.dumps({'data': {'id': '888888'}}), content_type='application/json')
        self.assertEqual(response.status_code, 200)

        pedido.refresh_from_db()
        pagamento.refresh_from_db()
        self.assertEqual(pedido.status, 'cancelado')
        self.assertEqual(pagamento.status, 'recusado')

    # =====================================================
    # 4. PDF - acesso não autorizado e ID inexistente
    # =====================================================
    def test_pdf_acesso_nao_autorizado_retorna_404(self):
        """
        Usuário A não pode acessar PDF do pedido do Usuário B.
        """
        pedido = self._criar_pedido_retirada(self.user)  # Pedido do self.user

        # Usuário 2 tenta acessar
        self.client.login(username='teste2@example.com', password='password123')
        url = reverse('pedidos:pedido_pdf', args=[pedido.id])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)  # Não deve vazar existência

    def test_pdf_id_inexistente_retorna_404(self):
        """
        PDF com ID que não existe retorna 404, não 500.
        """
        self.client.login(username='teste@example.com', password='password123')
        url = reverse('pedidos:pedido_pdf', args=[999999])  # ID inexistente
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    # =====================================================
    # 5. Mascaramento de CPF
    # =====================================================
    def test_cpf_mascarado_no_pdf(self):
        """
        CPF no PDF deve aparecer mascarado (LGPD).
        """
        from pedidos.pdf import _mascarar_cpf
        self.assertEqual(_mascarar_cpf('12345678900'), '***.***.789-00')
        self.assertEqual(_mascarar_cpf('123.456.789-00'), '***.***.789-00')
        self.assertEqual(_mascarar_cpf(''), '—')
        self.assertEqual(_mascarar_cpf(None), '—')

    def test_cpf_mascarado_no_admin(self):
        """
        CPF no admin deve aparecer mascarado.
        """
        from pedidos.admin import _mascarar_cpf_admin
        self.assertEqual(_mascarar_cpf_admin('12345678900'), '***.***.789-00')
        self.assertEqual(_mascarar_cpf_admin(''), '—')


@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class PagamentoSincronizacaoTests(TestCase):
    """
    Cenários A-F focados na view de pagamento: garante que o total exibido
    e o total salvo no Pedido sempre refletem o último estado válido de
    frete/modalidade da sessão, mesmo após idas e vindas entre etapas.
    """

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='pgto@example.com', email='pgto@example.com', password='password123'
        )
        self.user.profile.email_verified = True
        self.user.profile.save()
        self.categoria = Categoria.objects.create(nome='Canecas', slug='canecas')
        self.produto = Produto.objects.create(
            nome='Caneca Pagamento', slug='caneca-pagamento',
            preco=Decimal('29.90'), ativo=True,
        )
        self.produto.categoria.add(self.categoria)
        self.client.login(username='pgto@example.com', password='password123')
        self.client.post(
            reverse('carrinho:adicionar_ao_carrinho', args=[self.produto.id]),
            {'quantidade': 1},
        )

    @patch('pedidos.views.calcular_frete_melhor_envio')
    def test_pagamento_get_recalcula_frete_ausente_com_cep_valido(self, mock_frete):
        mock_frete.return_value = [{
            'id': '1', 'nome': 'PAC', 'transportadora': 'Correios',
            'preco': '9.90', 'prazo': 6,
        }]
        session = self.client.session
        session['endereco'] = {
            'nome_completo': 'Cliente Teste', 'cep': '22041-001', 'rua': 'Rua Teste',
            'numero': '10', 'bairro': 'Copacabana', 'cidade': 'Rio de Janeiro', 'estado': 'RJ',
        }
        session['tipo_entrega'] = 'entrega'
        session.pop('frete', None)
        session.save()

        response = self.client.get(reverse('pedidos:pagamento'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('frete', self.client.session)
        self.assertEqual(self.client.session['frete']['valor'], '9.90')
        self.assertContains(response, '9,90')

    def test_pagamento_get_nao_calcula_frete_sem_cep(self):
        session = self.client.session
        session['endereco'] = {'nome_completo': 'Cliente Teste', 'cep': ''}
        session['tipo_entrega'] = 'entrega'
        session.save()

        response = self.client.get(reverse('pedidos:pagamento'))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('frete', self.client.session)


# ================================================================
# TESTES: Health Check / Keep-Alive
# ================================================================
@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class HealthCheckTests(TestCase):
    """Testes para o endpoint /health/ (keep-alive e monitoramento)."""

    def test_health_check_retorna_200_e_database_ok(self):
        """
        GET /pedidos/health/ deve retornar 200 com database: ok
        quando a conexão com o banco está funcionando.
        """
        response = self.client.get(reverse('pedidos:health_check'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['status'], 'healthy')
        self.assertEqual(data['database'], 'ok')
        self.assertIn('timestamp', data)

    def test_health_check_sem_autenticacao(self):
        """
        Health check deve ser público (não requer login) para permitir
        monitoramento externo (GitHub Actions, UptimeRobot, etc).
        """
        # Cliente sem login
        client = Client()
        response = client.get(reverse('pedidos:health_check'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['database'], 'ok')


# ================================================================
# TESTES: Live Orders Dashboard (Painel de Pedidos ao Vivo)
# ================================================================
@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class LiveOrdersTests(TestCase):
    """Testes para o endpoint /admin/live-orders/ (staff only)."""

    def setUp(self):
        self.user_staff = User.objects.create_user(
            username='staff@example.com', email='staff@example.com', password='password123', is_staff=True
        )
        self.user_staff.profile.email_verified = True
        self.user_staff.profile.save()
        self.user_staff.user_permissions.add(Permission.objects.get(codename='view_pedido'))

        self.user_comum = User.objects.create_user(
            username='comum@example.com', email='comum@example.com', password='password123', is_staff=False
        )
        self.user_comum.profile.email_verified = True
        self.user_comum.profile.save()

        self.categoria = Categoria.objects.create(nome='Teste', slug='teste-live')
        self.produto = Produto.objects.create(
            nome='Produto Live', slug='produto-live', preco=Decimal('49.90'), ativo=True,
        )
        self.produto.categoria.add(self.categoria)

        # Cria pedidos com diferentes status
        self.pedido_pago = Pedido.objects.create(
            usuario=self.user_comum, total=Decimal('49.90'), status='pago',
            tipo_entrega='retirada', whatsapp_retirada='21999999999'
        )
        PedidoItem.objects.create(
            pedido=self.pedido_pago, produto=self.produto, quantidade=1, preco_unitario=Decimal('49.90')
        )

        self.pedido_producao = Pedido.objects.create(
            usuario=self.user_comum, total=Decimal('99.80'), status='em_producao',
            tipo_entrega='entrega'
        )
        PedidoItem.objects.create(
            pedido=self.pedido_producao, produto=self.produto, quantidade=2, preco_unitario=Decimal('49.90')
        )

        self.pedido_cancelado = Pedido.objects.create(
            usuario=self.user_comum, total=Decimal('49.90'), status='cancelado',
            tipo_entrega='retirada'
        )
        PedidoItem.objects.create(
            pedido=self.pedido_cancelado, produto=self.produto, quantidade=1, preco_unitario=Decimal('49.90')
        )

    def test_live_orders_staff_acessa_retorna_200(self):
        """Staff (is_staff=True) deve acessar e receber lista de pedidos relevantes."""
        self.client.login(username='staff@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('pedidos', data)
        self.assertIn('count', data)
        self.assertIn('timestamp', data)

    def test_live_orders_nao_staff_recebe_403_ou_redirect(self):
        """
        Usuário comum (is_staff=False) logado deve receber 403 ou redirect para login.
        O decorator staff_member_required redireciona para login se não for staff.
        """
        self.client.login(username='comum@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        # staff_member_required redireciona para login (302) com next=/admin/live-orders/
        # ou retorna 403 dependendo da configuração
        self.assertIn(response.status_code, (302, 403))
        if response.status_code == 302:
            self.assertIn('/login/', response.url)

    def test_live_orders_sem_login_recebe_302_redirect_login(self):
        """Usuário não autenticado deve ser redirecionado para login."""
        response = self.client.get(reverse('pedidos:live_orders'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/login/', response.url)

    def test_live_orders_retorna_apenas_status_relevantes(self):
        """Deve retornar apenas pedidos com status: pago, em_producao, enviado, aguardando_pagamento."""
        self.client.login(username='staff@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        data = response.json()

        statuses = [p['status'] for p in data['pedidos']]
        # Deve conter pago e em_producao
        self.assertIn('pago', statuses)
        self.assertIn('em_producao', statuses)
        # NÃO deve conter cancelado
        self.assertNotIn('cancelado', statuses)
        self.assertNotIn('entregue', statuses)
        self.assertNotIn('expirado', statuses)

    def test_live_orders_ordenado_por_mais_recente(self):
        """Pedidos devem vir ordenados por criado_em decrescente (mais recente primeiro)."""
        self.client.login(username='staff@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        data = response.json()

        ids = [p['id'] for p in data['pedidos']]
        # O mais recente deve vir primeiro (id maior = mais recente)
        self.assertEqual(ids, sorted(ids, reverse=True))

    def test_live_orders_inclui_dados_essenciais(self):
        """Cada pedido deve conter: id, status, cliente, total, itens, timestamps."""
        self.client.login(username='staff@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        data = response.json()

        pedido = data['pedidos'][0]
        campos_obrigatorios = [
            'id', 'status', 'status_display', 'cliente', 'cliente_nome',
            'total', 'tipo_entrega', 'whatsapp_retirada', 'criado_em', 'itens', 'is_novo_pago'
        ]
        for campo in campos_obrigatorios:
            self.assertIn(campo, pedido, f"Campo '{campo}' ausente no retorno")

        # Itens deve ser array com info do produto
        self.assertIsInstance(pedido['itens'], list)
        if pedido['itens']:
            item = pedido['itens'][0]
            self.assertIn('produto', item)
            self.assertIn('quantidade', item)
            self.assertIn('subtotal', item)

    def test_live_orders_is_novo_pago_detecta_pedidos_recentes(self):
        """Campo is_novo_pago deve ser True para pedidos pagos criados há menos de 5 min."""
        self.client.login(username='staff@example.com', password='password123')
        response = self.client.get(reverse('pedidos:live_orders'))
        data = response.json()

        pedido_pago = next(p for p in data['pedidos'] if p['status'] == 'pago')
        # O pedido foi criado agora no setUp, então deve ser "novo"
        self.assertTrue(pedido_pago['is_novo_pago'],
            "Pedido pago recém-criado deve ter is_novo_pago=True")