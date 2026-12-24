"""Arte de celular dos banners da home."""
import tempfile
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from pedidos.tests_seguranca import STORAGES
from produtos.models import BannerCelular


def arte(largura=1080, altura=1080):
    b = BytesIO()
    Image.new("RGB", (largura, altura), "pink").save(b, "PNG")
    return SimpleUploadedFile("arte.png", b.getvalue(), "image/png")


@override_settings(STORAGES=STORAGES)
class BannerCelularTests(TestCase):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        mudar = override_settings(MEDIA_ROOT=pasta.name)
        mudar.enable()
        self.addCleanup(mudar.disable)

    def cadastrar(self, imagem, posicao=1):
        self.client.force_login(User.objects.get_or_create(username="adm", is_staff=True, is_superuser=True)[0])
        return self.client.post(
            reverse("admin:produtos_bannercelular_add"), {"posicao": posicao, "imagem": imagem, "ativo": "on"}
        )

    def test_sem_arte_usa_so_a_padrao(self):
        r = self.client.get("/")
        self.assertNotContains(r, "<source")
        self.assertContains(r, "imagens/banner1.jpg")

    def test_arte_cadastrada_no_admin_aparece_so_no_seu_banner(self):
        self.assertEqual(self.cadastrar(arte(), 2).status_code, 302)
        r = self.client.get("/")
        self.assertContains(r, '<source media="(max-width: 600px)"', count=1)
        self.assertContains(r, BannerCelular.objects.get().imagem.url)
        for n in (1, 2, 3):
            self.assertContains(r, f"imagens/banner{n}.jpg")

    def test_desativar_volta_a_padrao(self):
        BannerCelular.objects.create(posicao=1, imagem="banners/a.png", ativo=False)
        self.assertNotContains(self.client.get("/"), "<source")

    def test_recusa_proporcao_e_tamanho_errados(self):
        self.assertContains(self.cadastrar(arte(1601, 401)), "precisa ser quadrada")
        self.assertContains(self.cadastrar(arte(300, 300)), "pequena demais")
        self.assertFalse(BannerCelular.objects.exists())

    def test_editar_sem_trocar_a_imagem_nao_abre_o_arquivo(self):
        """No Cloudinary o arquivo salvo não pode ser relido."""
        b = BannerCelular.objects.create(posicao=1, imagem="banners/so-no-cloudinary.png")
        self.client.force_login(User.objects.create_superuser("adm", "a@example.com", "x"))
        r = self.client.post(reverse("admin:produtos_bannercelular_change", args=[b.pk]), {"posicao": 3})
        self.assertEqual(r.status_code, 302)
        b.refresh_from_db()
        self.assertEqual((b.posicao, b.ativo), (3, False))
