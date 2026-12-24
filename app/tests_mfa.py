import time

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.oath import TOTP
from django_otp.plugins.otp_static.models import StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from pedidos.tests_seguranca import STORAGES


def codigo(device, passo=0):
    totp = TOTP(device.bin_key, device.step, device.t0, device.digits)
    totp.time = time.time() + passo * device.step
    return f"{totp.token():06d}"


@override_settings(STORAGES=STORAGES, ADMIN_MFA=True)
class MFATests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("adm@example.com", "adm@example.com", "password123")
        self.painel = reverse("admin:index")
        self.url = reverse("admin_mfa")
        self.client.force_login(self.admin)

    def cadastrar(self):
        self.client.get(self.url)
        device = TOTPDevice.objects.get()
        r = self.client.post(self.url, {"codigo": codigo(device)})
        TOTPDevice.objects.update(last_t=-1, throttling_failure_count=0, throttling_failure_timestamp=None)
        device.refresh_from_db()
        return device, r

    def entrar_de_novo(self):
        self.client.logout()
        self.client.force_login(self.admin)

    def liberado(self):
        return self.client.get(self.painel).status_code == 200

    def test_senha_sozinha_nao_abre_o_painel(self):
        for url in (self.painel, reverse("admin:auth_user_changelist"), reverse("pedidos:live_orders")):
            self.assertRedirects(self.client.get(url), f"{self.url}?next={url.replace('/', '%2F')}",
                                 fetch_redirect_response=False)
        r = self.client.get(reverse("pedidos:live_orders"), headers={"x-requested-with": "XMLHttpRequest"})
        self.assertEqual(r.status_code, 403)

    def test_login_real_pela_tela_do_admin(self):
        self.client.logout()
        r = self.client.post(reverse("admin:login") + f"?next={self.painel}",
                             {"username": "adm@example.com", "password": "password123"}, follow=True)
        self.assertContains(r, 'class="qr"')

    def test_cadastro_mostra_codigos_reserva_uma_vez(self):
        device, r = self.cadastrar()
        self.assertTrue(device.confirmed)
        self.assertEqual(len(r.context["codigos"]), 8)
        self.assertIn("no-store", r["Cache-Control"])
        self.assertTrue(self.liberado())

    def test_cadastro_com_codigo_errado(self):
        self.client.get(self.url)
        self.assertContains(self.client.post(self.url, {"codigo": "abc"}), "Código inválido")
        self.assertFalse(TOTPDevice.objects.get().confirmed)
        self.assertFalse(self.liberado())

    def test_quem_ja_tem_dispositivo_nao_ve_novo_qr(self):
        self.cadastrar()
        self.entrar_de_novo()
        self.assertFalse(self.liberado())
        r = self.client.get(self.url)
        self.assertNotContains(r, 'class="qr"')
        self.assertNotIn("chave", r.context)
        self.assertEqual(TOTPDevice.objects.count(), 1)

    def test_codigo_nao_pode_ser_reutilizado(self):
        device, _ = self.cadastrar()
        c = codigo(device)
        self.entrar_de_novo()
        self.assertRedirects(self.client.post(self.url, {"codigo": c}), self.painel)
        self.entrar_de_novo()
        self.client.post(self.url, {"codigo": c})
        self.assertFalse(self.liberado())

    def test_codigo_reserva_funciona_uma_vez(self):
        _, r = self.cadastrar()
        reserva = r.context["codigos"][0]
        self.entrar_de_novo()
        self.client.post(self.url, {"codigo": reserva})
        self.assertTrue(self.liberado())
        self.assertEqual(StaticToken.objects.count(), 7)
        self.entrar_de_novo()
        self.client.post(self.url, {"codigo": reserva})
        self.assertFalse(self.liberado())

    def test_next_externo_e_ignorado(self):
        device, _ = self.cadastrar()
        self.entrar_de_novo()
        r = self.client.post(self.url, {"codigo": codigo(device), "next": "https://evil.example/"})
        self.assertRedirects(r, self.painel)

    def test_nao_ha_loop_nem_bloqueio_do_logout(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.post(reverse("admin:logout"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_cliente_e_anonimo_nao_sao_afetados(self):
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(User.objects.create_user("c@example.com", "c@example.com", "x"))
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.assertEqual(self.client.get(reverse("perfil")).status_code, 200)
        self.assertFalse(TOTPDevice.objects.exists())

    def test_desligado_em_desenvolvimento(self):
        with override_settings(ADMIN_MFA=False):
            self.assertTrue(self.liberado())

    def test_comando_de_recuperacao(self):
        self.cadastrar()
        call_command("resetar_mfa", "adm@example.com")
        self.assertFalse(TOTPDevice.objects.exists() or StaticToken.objects.exists())
        with self.assertRaises(CommandError):
            call_command("resetar_mfa", "ninguem")
