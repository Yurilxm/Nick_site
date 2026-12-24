"""Layout em navegador real: nada pode estourar a largura da tela.

Precisa do Playwright (pip install playwright && playwright install chromium);
sem ele os testes de navegador são pulados. Para salvar capturas de tela:
CAPTURAS=pasta python manage.py test app.tests_responsivo
"""
import os
import re
import unittest
from io import BytesIO
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from carrinho.models import Carrinho, ItemCarrinho
from carrinho.tests_e2e import PLAYWRIGHT_AVAILABLE, STATIC_STORAGE_OVERRIDE
from pedidos.models import Cupom, Pagamento, Pedido, PedidoItem
from produtos.models import Avaliacao, BannerCelular, Categoria, GrupoOpcao, Opcao, Produto, ProdutoImagem

if PLAYWRIGHT_AVAILABLE:
    from playwright.sync_api import sync_playwright

LARGURAS = (320, 375, 768, 1024, 1440)
NOME_LONGO = "Agenda personalizada 2027 com capa dura, elástico e nome da família inteira"

# Elementos visíveis que passam da borda direita/esquerda. Fica de fora o que
# é recortado de propósito por um ancestral (carrosséis) ou está em gaveta fechada.
FORA_DA_TELA = """() => {
    const w = document.documentElement.clientWidth, fora = []
    if (document.documentElement.scrollWidth > w) fora.push('rolagem horizontal de ' + (document.documentElement.scrollWidth - w) + 'px')
    const recortado = el => {
        for (let p = el; p && p !== document.body; p = p.parentElement) {
            const s = getComputedStyle(p)
            if (p !== el && s.overflowX !== 'visible') return true
            if (s.position === 'fixed') return true
        }
        return false
    }
    for (const el of document.body.querySelectorAll('*')) {
        const r = el.getBoundingClientRect()
        if (!r.width || !r.height || (r.right <= w + 1 && r.left >= -1) || recortado(el)) continue
        fora.push(el.tagName + '.' + el.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right))
    }
    return fora.slice(0, 5)
}"""


class ArquivosEstaticosTests(SimpleTestCase):
    def test_todo_static_dos_templates_existe(self):
        """Em produção, {% static %} de arquivo inexistente derruba a página (500)."""
        faltando = []
        for pasta in ("templates", "app/templates", "carrinho/templates"):
            for html in Path(settings.BASE_DIR, pasta).rglob("*.html"):
                for nome in re.findall(r"{%\s*static\s+['\"]([^'\"]+)", html.read_text(encoding="utf-8")):
                    if not finders.find(nome):
                        faltando.append(f"{html.name}: {nome}")
        self.assertEqual(faltando, [])


@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class ListaTests(TestCase):
    def test_contagem_no_singular_e_plural(self):
        url = reverse("lista_produtos")
        Produto.objects.create(nome="A", preco=1)
        self.assertContains(self.client.get(url), "1 produto disponível")
        Produto.objects.create(nome="B", preco=1)
        self.assertContains(self.client.get(url), "2 produtos disponíveis")


@unittest.skipUnless(PLAYWRIGHT_AVAILABLE, "Playwright não instalado")
@override_settings(STORAGES=STATIC_STORAGE_OVERRIDE)
class ResponsivoTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = User.objects.create_user("r@example.com", "r@example.com", "x", first_name="Ana")
        agendas = Categoria.objects.create(nome="Agendas", slug="agendas")
        canecas = Categoria.objects.create(nome="Canecas", slug="canecas")
        self.produtos = []
        for i in range(20):
            p = Produto.objects.create(
                nome=NOME_LONGO if i % 3 == 0 else f"Caneca {i}", preco=Decimal("1239.90"),
                selo="Mais vendido" if i % 2 else "", descricao="Texto da descrição. " * 12,
                imagem="produtos/nao-existe.jpg" if i % 4 else "", permite_personalizacao=True,
            )
            p.categoria.add(agendas if i % 2 else canecas)
            self.produtos.append(p)
        self.produto = self.produtos[-1]
        for i in range(8):
            ProdutoImagem.objects.create(produto=self.produto, imagem=f"produtos/falta{i}.jpg", tipo="detalhe")
        ProdutoImagem.objects.create(produto=self.produto, imagem="produtos/falta.jpg", tipo="hover")
        for tipo in ("radio", "select", "texto"):
            grupo = GrupoOpcao.objects.create(produto=self.produto, nome=f"Opção {tipo}", tipo=tipo)
            Opcao.objects.create(grupo=grupo, nome="Capa dura com acabamento fosco e elástico colorido")
        Avaliacao.objects.create(nome="Maria", comentario="Adorei! " * 30, aprovado=True)

        carrinho = Carrinho.objects.create(usuario=self.user)
        self.pedido = Pedido.objects.create(
            usuario=self.user, total=Decimal("2479.80"), status="aguardando_pagamento", nome_cliente="Ana",
            rua="Rua Professora Maria da Conceição", numero="1000", bairro="Jardim das Laranjeiras",
            cidade="São José do Rio Preto", estado="SP", cep_entrega="15000-000", complemento="Bloco B",
        )
        for p in self.produtos[-3:]:
            ItemCarrinho.objects.create(carrinho=carrinho, produto=p, quantidade=2, preco_unitario=p.preco)
            PedidoItem.objects.create(pedido=self.pedido, produto=p, quantidade=2, preco_unitario=p.preco)
        self.pagamento = Pagamento.objects.create(
            pedido=self.pedido, metodo="pix", status="pendente", qr_code="00020126580014br.gov.bcb.pix" * 6,
            pix_expira_em=timezone.now() + timedelta(minutes=30),
        )

    def abrir(self, url, logado=False, largura=375, altura=740):
        contexto = self.browser.new_context(viewport={"width": largura, "height": altura}, locale="pt-BR")
        self.addCleanup(contexto.close)
        if logado:
            c = Client()
            c.force_login(self.user)
            contexto.add_cookies([{"name": "sessionid", "value": c.cookies["sessionid"].value,
                                   "url": self.live_server_url}])
        page = contexto.new_page()
        self.erros_js = []
        # Foto que não existe: resposta fixa, sem passar pelo servidor de teste
        page.route("**/media/**", lambda r: r.fulfill(status=404))
        page.on("pageerror", lambda e: self.erros_js.append(str(e)))
        resposta = page.goto(self.live_server_url + url)
        self.assertEqual(resposta.status, 200, url)
        page.add_style_tag(content="*,*::before,*::after{animation-duration:0s!important;animation-delay:0s!important;transition:none!important}")
        return page

    def conferir(self, page, nome, larguras=LARGURAS):
        for largura in larguras:
            with self.subTest(tela=nome, largura=largura):
                page.set_viewport_size({"width": largura, "height": 740})
                page.wait_for_timeout(60)
                fora = page.evaluate(FORA_DA_TELA)
                if os.environ.get("CAPTURAS"):
                    page.evaluate("document.querySelectorAll('.reveal').forEach(e => e.classList.add('active'))")
                    page.screenshot(path=Path(os.environ["CAPTURAS"], f"{nome}_{largura}.png"), full_page=True)
                self.assertEqual(fora, [])
                self.assertEqual(self.erros_js, [])

    def test_telas_publicas(self):
        for nome, url in {
            "home": "/",
            "lista": reverse("lista_produtos"),
            "categoria_vazia": reverse("produtos_por_categoria", args=["nada"]),
            "detalhe": reverse("detalhe_produto", args=[self.produto.id, self.produto.slug]),
            "sem_foto": reverse("detalhe_produto", args=[self.produtos[0].id, self.produtos[0].slug]),
            "sobre": reverse("sobre"),
            "login": reverse("login"),
            "reset": reverse("password_reset"),
            "codigo": reverse("login_email_code"),
            "admin_login": reverse("admin:login"),
        }.items():
            self.conferir(self.abrir(url), nome)

    def test_telas_do_cliente(self):
        for nome, url in {
            "perfil": reverse("perfil"),
            "carrinho": reverse("carrinho:ver_carrinho"),
            "checkout": reverse("carrinho:finalizar_compra"),
            "pagamento": reverse("pedidos:pagamento"),
            "meus_pedidos": reverse("pedidos:meus_pedidos"),
            "pedido": reverse("pedidos:pedido_detalhe", args=[self.pedido.id]),
            "confirmado": reverse("pedidos:pedido_confirmado", args=[self.pedido.id]),
        }.items():
            self.conferir(self.abrir(url, logado=True), nome)
            if nome == "pagamento":
                page = self.abrir(url, logado=True)
                for metodo in ("cartao", "boleto"):
                    page.click(f'.metodo-aba[data-metodo="{metodo}"]')
                    self.assertTrue(page.is_visible(f'.metodo-aba[data-metodo="{metodo}"] span:last-child'))
                    self.conferir(page, metodo)

    def test_tela_do_pix(self):
        """A tela do PIX só abre após o POST; renderiza direto o template."""
        from django.template.loader import render_to_string

        html = render_to_string("pedidos/pagamentos/pix.html", {"pedido": self.pedido, "pagamento": self.pagamento})
        self.assertIn("R$ 2.479,80", html)
        page = self.abrir(reverse("login"))
        page.route("**/pix-teste/", lambda r: r.fulfill(body=html, content_type="text/html; charset=utf-8"))
        page.goto(self.live_server_url + "/pix-teste/")
        self.conferir(page, "pix")

    def test_banner_inteiro_em_todas_as_larguras(self):
        page = self.abrir("/")
        for largura in LARGURAS + (1920,):
            with self.subTest(largura=largura):
                page.set_viewport_size({"width": largura, "height": 740})
                caixa = page.evaluate("""() => {
                    const c = document.querySelector('#carouselExampleDark').getBoundingClientRect()
                    const i = document.querySelector('#carouselExampleDark .active img').getBoundingClientRect()
                    return {c: [c.width, c.height], i: [i.left, i.width, i.height], tela: document.documentElement.clientWidth}
                }""")
                self.assertAlmostEqual(caixa["i"][0], 0, delta=1)
                self.assertAlmostEqual(caixa["i"][1], caixa["tela"], delta=1)
                self.assertAlmostEqual(caixa["i"][1] / caixa["i"][2], 1601 / 401, delta=0.05)
                self.assertAlmostEqual(caixa["c"][1], caixa["i"][2], delta=1)

    def test_banner_de_celular_troca_a_arte_sem_cortar(self):
        BannerCelular.objects.create(posicao=1, imagem="banners/ok.png")
        BannerCelular.objects.create(posicao=2, imagem="banners/fora-do-ar.png")
        BannerCelular.objects.create(posicao=3, imagem="banners/desligado.png", ativo=False)
        arte = BytesIO()
        Image.new("RGB", (1080, 1080), "pink").save(arte, "PNG")
        page = self.abrir("/")
        page.route("**/banners/ok.png", lambda r: r.fulfill(body=arte.getvalue(), content_type="image/png"))
        medir = """() => [...document.querySelectorAll('#carouselExampleDark .carousel-item')].map(item => {
            document.querySelectorAll('#carouselExampleDark .carousel-item').forEach(e => e.classList.toggle('active', e === item))
            const i = item.querySelector('img'), r = i.getBoundingClientRect()
            const c = document.querySelector('#carouselExampleDark').getBoundingClientRect()
            return {arte: i.currentSrc.split('/').pop(), largura: r.width, altura: r.height, sobra: c.height - r.height,
                    tela: document.documentElement.clientWidth}
        })"""
        padrao = 401 / 1601
        for largura, primeira in ((320, "ok.png"), (375, "ok.png"), (600, "ok.png"), (768, "banner1.jpg"), (1440, "banner1.jpg")):
            with self.subTest(largura=largura):
                page.set_viewport_size({"width": largura, "height": 740})
                page.reload()
                page.wait_for_function("[...document.querySelectorAll('#carouselExampleDark img')].every(i => i.complete && i.naturalWidth)")
                b = page.evaluate(medir)
                self.assertEqual([x["arte"] for x in b], [primeira, "banner2.jpg", "banner3.jpg"])
                for x, proporcao in zip(b, (1 if primeira == "ok.png" else padrao, padrao, padrao)):
                    self.assertAlmostEqual(x["largura"], x["tela"], delta=1)
                    self.assertAlmostEqual(x["altura"], x["largura"] * proporcao, delta=1)
                    self.assertAlmostEqual(x["sobra"], 0, delta=1)

    def test_cupom_no_carrinho_no_checkout_e_no_pagamento(self):
        Cupom.objects.get_or_create(codigo="PRIMEIRACOMPRA", defaults={"percentual": 5, "primeira_compra": True})
        # 6 x 1.239,90 = 7.439,40; 5% = 371,97
        for nome, url, total in (
            ("carrinho", reverse("carrinho:ver_carrinho"), "#total-geral"),
            ("checkout", reverse("carrinho:finalizar_compra"), "#total-geral-checkout"),
        ):
            with self.subTest(nome):
                page = self.abrir(url, logado=True)
                page.fill("#cupom-codigo", "errado")
                page.click("#cupom-aplicar")
                page.wait_for_selector("#cupom-mensagem.erro")
                self.assertIn("7.439,40", page.inner_text(total))
                page.fill("#cupom-codigo", "primeiracompra")
                page.press("#cupom-codigo", "Enter")
                page.wait_for_selector("#cupom-aplicado", state="visible")
                self.assertIn("371,97", page.inner_text("#cupom-valor"))
                self.assertIn("7.067,43", page.inner_text(total))
                self.assertTrue(page.url.endswith(url))
                self.conferir(page, f"cupom_{nome}")
                if nome == "checkout":
                    page.locator("label:has(input[name=tipo_entrega][value=retirada])").click()
                    self.assertIn("7.067,43", page.inner_text(total))
                page.reload()
                self.assertIn("7.067,43", page.inner_text(total))
                page.goto(self.live_server_url + reverse("pedidos:pagamento"))
                self.assertIn("7.067,43", page.inner_text("#total-geral-checkout"))
                self.assertIn("6.714,06", page.inner_text(".pix-valores"))
                self.assertEqual(page.locator("#btn-confirmar, #btn-calcular-frete-checkout").count(), 0)  # só funcionam no checkout
                self.conferir(page, f"cupom_pagamento_{nome}")
                page.click("#cupom-remover")
                page.wait_for_selector("#cupom-form", state="visible")
                self.assertIn("7.439,40", page.inner_text("#total-geral-checkout"))

    def test_setas_e_indicadores_do_banner(self):
        page = self.abrir("/")
        ativo = "[...document.querySelectorAll('#carouselExampleDark .carousel-item')].findIndex(e => e.classList.contains('active'))"
        page.click("#carouselExampleDark .carousel-control-next")
        page.wait_for_function(ativo + " === 1", timeout=3000)
        page.wait_for_function("!document.querySelector('#carouselExampleDark .carousel-item-start')", timeout=3000)
        page.click("#carouselExampleDark .carousel-indicators button:nth-child(3)")
        page.wait_for_function(ativo + " === 2", timeout=3000)

    def test_foto_quebrada_vira_ilustracao(self):
        for url in ("/", reverse("detalhe_produto", args=[self.produto.id, self.produto.slug])):
            with self.subTest(url):
                page = self.abrir(url)
                page.evaluate("document.querySelectorAll('img').forEach(i => { i.loading = 'eager' })")
                page.wait_for_function(
                    "[...document.images].filter(i => i.getAttribute('src')).every(i => i.complete && i.naturalWidth > 0)",
                    timeout=5000,
                )
                self.assertGreater(page.locator("img[data-sem-foto]").count(), 0)
                self.assertEqual(page.locator(".img-hover").count(), 0)

    def test_card_mostra_nome_e_preco_no_celular(self):
        page = self.abrir(reverse("lista_produtos"))
        for seletor in (".card-nome", ".card-preco", ".card-botao"):
            dentro = page.evaluate("""s => [...document.querySelectorAll('.produto-card')].every(c =>
                c.querySelector(s).getBoundingClientRect().bottom <= c.getBoundingClientRect().bottom)""", seletor)
            self.assertTrue(dentro, seletor)

    def test_total_do_carrinho_acima_de_mil(self):
        page = self.abrir(reverse("carrinho:ver_carrinho"), logado=True)
        self.assertEqual(page.inner_text("#subtotal-geral"), "7.439,40")
        self.assertEqual(page.inner_text("#total-geral"), "7.439,40")

    def test_gavetas_e_modal_cabem_no_celular(self):
        page = self.abrir(reverse("detalhe_produto", args=[self.produto.id, self.produto.slug]), logado=True, largura=320)

        def cabe(seletor):
            r = page.locator(seletor).bounding_box()
            self.assertGreaterEqual(r["x"], -1, seletor)
            self.assertLessEqual(r["x"] + r["width"], 321, seletor)

        self.assertFalse(page.is_visible("#menu-mobile-drawer"))
        page.click("#btn-hamburguer")
        page.wait_for_selector("#menu-mobile-drawer", state="visible")
        cabe("#menu-mobile-drawer")
        page.click("#btn-carrinho-drawer")
        page.wait_for_selector("#carrinho.aberto", state="visible")
        cabe("#carrinho")
        page.click("#fechar-carrinho")
        page.wait_for_selector("#carrinho", state="hidden")
        page.click("#imagem-principal")
        page.wait_for_selector("#modal-galeria", state="visible")
        for seletor in ("#modal-imagem", ".modal-seta.esquerda", ".modal-seta.direita", ".modal-fechar"):
            cabe(seletor)
        page.click(".modal-fechar")
        page.wait_for_selector("#modal-galeria", state="hidden")
