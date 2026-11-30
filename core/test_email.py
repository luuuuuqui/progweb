import re
from datetime import timedelta
from typing import cast
from unittest.mock import patch

from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="suporte@example.com",
)
class RecuperacaoSenhaTests(TestCase):
    usuario: User

    def setUp(self) -> None:
        self.usuario = User.objects.create_user(
            "lucas", email="lucas@example.com", password="senha-antiga"
        )

    def test_fluxo_completo_envia_email_e_invalida_link(self) -> None:
        self.assertContains(self.client.get(reverse("login")), "Esqueci minha senha")
        response = self.client.post(reverse("recovery"), {"email": "lucas@example.com"})
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        email = cast(EmailMultiAlternatives, mail.outbox[0])
        self.assertEqual(email.to, ["lucas@example.com"])
        self.assertEqual(email.from_email, "suporte@example.com")
        self.assertEqual(email.alternatives[0][1], "text/html")
        link = re.search(r"http://testserver(/change-password/\S+)", str(email.body))
        assert link is not None
        path = link.group(1)
        response = self.client.get(path)
        confirmacao = response.headers["Location"]
        self.assertContains(self.client.get(confirmacao), "Alterar senha")
        response = self.client.post(
            confirmacao,
            {
                "new_password1": "Nova-senha-segura-843!",
                "new_password2": "Nova-senha-segura-843!",
            },
        )
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password("Nova-senha-segura-843!"))
        self.assertFalse(self.usuario.check_password("senha-antiga"))
        self.assertContains(Client().get(path), "inválido ou expirou")

    def test_login_apos_recuperacao_preserva_senha_completa(self) -> None:
        for senha in (
            "Nova-senha-segura-843!",
            "Uma-senha-bem-longa-com-mais-de-32-caracteres!",
            " Nova-senha-segura-843! ",
        ):
            with self.subTest(senha=senha):
                self.client.logout()
                self.usuario.refresh_from_db()
                token = default_token_generator.make_token(self.usuario)
                path = reverse(
                    "password_reset_confirm",
                    kwargs={
                        "uidb64": urlsafe_base64_encode(force_bytes(self.usuario.pk)),
                        "token": token,
                    },
                )
                response = self.client.get(path)
                response = self.client.post(
                    response.headers["Location"],
                    {"new_password1": senha, "new_password2": senha},
                )
                self.assertRedirects(response, reverse("password_reset_complete"))
                for identificador in ("lucas", "LUCAS@example.com"):
                    self.client.logout()
                    response = self.client.post(
                        reverse("login"),
                        {"username": identificador, "password": senha},
                    )
                    self.assertRedirects(response, reverse("home"))
                    self.assertEqual(
                        int(self.client.session["_auth_user_id"]), self.usuario.pk
                    )
                self.usuario.refresh_from_db()

    def test_email_desconhecido_nao_revela_contas(self) -> None:
        response = self.client.post(
            reverse("recovery"), {"email": "ausente@example.com"}
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_email_invalido_e_csrf(self) -> None:
        response = self.client.post(reverse("recovery"), {"email": "invalido"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        response = Client(enforce_csrf_checks=True).post(
            reverse("recovery"), {"email": "lucas@example.com"}
        )
        self.assertEqual(response.status_code, 403)

    def test_token_expira_e_senha_fraca_e_recusada(self) -> None:
        token = default_token_generator.make_token(self.usuario)
        path = reverse(
            "password_reset_confirm",
            kwargs={
                "uidb64": urlsafe_base64_encode(force_bytes(self.usuario.pk)),
                "token": token,
            },
        )
        with patch.object(
            default_token_generator,
            "_now",
            return_value=timezone.now().replace(tzinfo=None) + timedelta(hours=2),
        ):
            self.assertContains(self.client.get(path), "inválido ou expirou")
        response = self.client.get(path)
        response = self.client.post(
            response.headers["Location"],
            {"new_password1": "123", "new_password2": "123"},
        )
        self.assertEqual(response.status_code, 200)
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password("senha-antiga"))


class LoginEmailTests(TestCase):
    def test_cadastro_recusa_email_ja_usado_com_outra_capitalizacao(self) -> None:
        User.objects.create_user("original", email="teste@example.com")
        response = self.client.post(
            reverse("register"),
            {"username": "novo", "email": "TESTE@example.com", "password": "senha"},
        )
        self.assertContains(response, "Já existe um usuário com este e-mail!")
        self.assertFalse(User.objects.filter(username="novo").exists())

    def test_email_invalido_senha_errada_e_conta_inativa(self) -> None:
        usuario = User.objects.create_user(
            "teste", email="teste@example.com", password="senha-de-teste"
        )
        for identificador in ("teste@example.com", "ausente@example.com"):
            response = self.client.post(
                reverse("login"), {"username": identificador, "password": "errada"}
            )
            self.assertContains(response, "Dados de usuário incorretos")
            self.assertNotIn("_auth_user_id", self.client.session)
        usuario.is_active = False
        usuario.save()
        response = self.client.post(
            reverse("login"),
            {"username": "teste@example.com", "password": "senha-de-teste"},
        )
        self.assertContains(response, "Dados de usuário incorretos")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_email_duplicado_nao_escolhe_conta_arbitraria(self) -> None:
        for username in ("primeiro", "segundo"):
            User.objects.create_user(
                username, email="igual@example.com", password="senha-de-teste"
            )
        response = self.client.post(
            reverse("login"),
            {"username": "igual@example.com", "password": "senha-de-teste"},
        )
        self.assertContains(response, "Dados de usuário incorretos")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_nome_de_usuario_tem_prioridade_sobre_email_de_outra_conta(self) -> None:
        usuario = User.objects.create_user(
            "teste@example.com", password="senha-usuario"
        )
        User.objects.create_user(
            "outro", email="teste@example.com", password="senha-email"
        )
        response = self.client.post(
            reverse("login"),
            {"username": "teste@example.com", "password": "senha-email"},
        )
        self.assertContains(response, "Dados de usuário incorretos")
        response = self.client.post(
            reverse("login"),
            {"username": "teste@example.com", "password": "senha-usuario"},
        )
        self.assertRedirects(response, reverse("home"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), usuario.pk)
