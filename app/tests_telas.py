"""Mensagens e páginas de aviso de autenticação."""
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from pedidos.tests_seguranca import STORAGES

ERRO = "Usuário ou senha incorretos."


@override_settings(STORAGES=STORAGES)
class LoginAdminTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("admin:login")
        User.objects.create_user("equipe", password="certa", is_staff=True)
        User.objects.create_user("cliente", password="certa")
        User.objects.create_user("inativo", password="certa", is_staff=True, is_active=False)

    def alerta(self, username, password):
        html = self.client.post(self.url, {"username": username, "password": password}).content.decode()
        return html.split('role="alert">')[1].split("</p>")[0]

    def test_mesma_mensagem_para_qualquer_motivo(self):
        for username, password in (("equipe", "errada"), ("ninguem", "x"), ("cliente", "certa"), ("inativo", "certa")):
            with self.subTest(username):
                self.assertEqual(self.alerta(username, password), ERRO)

    def test_campos_vazios(self):
        self.assertEqual(self.alerta("", ""), "Preencha o usuário e a senha.")

    def test_sem_aviso_ao_abrir_ou_acertar(self):
        self.assertNotContains(self.client.get(self.url), 'role="alert"')
        r = self.client.post(self.url, {"username": "equipe", "password": "certa"})
        self.assertEqual(r.status_code, 302)

    def test_cliente_logado_entende_por_que_nao_entra(self):
        self.client.login(username="cliente", password="certa")
        self.assertContains(self.client.get(self.url), "não tem acesso ao painel")

    @override_settings(RATELIMIT_ENABLE=True)
    def test_limite_continua_ativo_com_pagina_amigavel(self):
        dados = {"username": "equipe", "password": "errada"}
        respostas = [self.client.post(self.url, dados) for _ in range(21)]
        self.assertContains(respostas[0], ERRO)
        bloqueadas = [r for r in respostas if r.status_code == 429]
        self.assertTrue(bloqueadas)
        self.assertContains(bloqueadas[0], "Muitas tentativas", status_code=429)


@override_settings(STORAGES=STORAGES)
class PaginasTests(TestCase):
    def test_link_de_senha_invalido_oferece_novo(self):
        r = self.client.get(reverse("password_reset_confirm", args=["MQ", "abc-def"]))
        self.assertContains(r, "Link inválido ou expirado")
        self.assertNotContains(r, "new_password1")

    def test_link_de_senha_valido_redefine(self):
        user = User.objects.create_user("a@example.com", "a@example.com", "antiga")
        args = [urlsafe_base64_encode(force_bytes(user.pk)), default_token_generator.make_token(user)]
        r = self.client.get(reverse("password_reset_confirm", args=args), follow=True)
        self.assertContains(r, "new_password1")
        self.client.post(r.request["PATH_INFO"], {"new_password1": "Nova!senha77", "new_password2": "Nova!senha77"})
        user.refresh_from_db()
        self.assertTrue(user.check_password("Nova!senha77"))

    def test_contato_leva_para_sobre(self):
        self.assertRedirects(self.client.get("/contato/"), reverse("sobre"))

    def test_base_tem_doctype_idioma_e_viewport(self):
        html = self.client.get(reverse("login")).content.decode()
        self.assertTrue(html.startswith("<!doctype html>"))
        self.assertIn('lang="pt-br"', html)
        self.assertIn('name="viewport"', html)

    def test_paginas_de_erro_em_portugues(self):
        self.assertContains(self.client.get("/nao-existe/"), "Não encontramos", status_code=404)
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        self.assertContains(self.client.get(reverse("pedidos:live_orders")), "não tem permissão", status_code=403)
        sem_token = Client(enforce_csrf_checks=True)
        self.assertContains(sem_token.post(reverse("login")), "expirou", status_code=403)
