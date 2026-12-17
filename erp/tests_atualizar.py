"""Tela Hoje: hora da última atualização com o Omie e botão Atualizar agora."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from .models import SincronizacaoOmie as S


class AtualizarTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.op = User.objects.create_user("op", "", "x")

    def test_mostra_ultima_atualizacao_completa(self):
        agora = timezone.now()
        S.objects.create(de=agora.date(), ate=agora.date(), status="ok", usuario="agendado", fim=agora - timedelta(hours=2))
        S.objects.filter(usuario="agendado").update(fim=timezone.make_aware(timezone.datetime(2026, 12, 17, 18, 31)))
        S.objects.create(de=agora.date(), ate=agora.date(), status="ok", usuario="auditoria", fim=agora)
        self.client.force_login(self.op)
        html = self.client.get("/hoje/").content.decode()
        self.assertIn("Última atualização com o Omie", html)
        self.assertIn("17/12/2026 às 18:31", html)
        self.assertIn("financeiro de novo às", html)
        self.assertNotIn("Atualizar agora", html)          # botão só para administrador

    def test_botao_inicia_sincronizacao(self):
        self.client.force_login(self.adm)
        self.assertIn("Atualizar agora", self.client.get("/hoje/").content.decode())
        with mock.patch("erp.omie.configurado", return_value=True), mock.patch("subprocess.Popen") as popen:
            r = self.client.post("/hoje/atualizar/", follow=True)
        self.assertTrue(popen.called)
        cmd = popen.call_args.args[0]
        self.assertIn("sincronizar_omie", cmd)
        self.assertNotIn("--so", cmd)                       # completa: faturamento, notas, financeiro, pedidos e estoque
        self.assertContains(r, "Atualizando agora")
        self.assertContains(r, "setTimeout")                # a página se atualiza sozinha
        # segundo clique com uma rodando: não começa outra
        with mock.patch("erp.omie.configurado", return_value=True), mock.patch("subprocess.Popen") as popen:
            r = self.client.post("/hoje/atualizar/", follow=True)
        self.assertFalse(popen.called)
        self.assertContains(r, "em andamento")

    def test_usuario_comum_nao_dispara(self):
        self.client.force_login(self.op)
        self.assertEqual(self.client.post("/hoje/atualizar/").status_code, 403)
        self.assertFalse(S.objects.exists())
