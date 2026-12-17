"""Acesso por área (erp/acesso.py), rota do Angel sem sessão e "voltar" só para dentro do ERP."""
import importlib
import json

from django.apps import apps
from django.contrib.auth.models import Group, User
from django.test import TestCase

from .models import PerfilUsuario

MIG = importlib.import_module("erp.migrations.0022_acesso_por_area")


class AcessoPorAreaTest(TestCase):
    def setUp(self):
        self.u = User.objects.create_user("operador", "", "SenhaForte!2026")
        self.client.force_login(self.u)

    def _dar(self, *areas):
        for a in areas:
            self.u.groups.add(Group.objects.get_or_create(name=a)[0])

    def test_sem_area_nao_abre_financeiro_nem_importacoes(self):
        for url in ["/financeiro/pagar/", "/financeiro/extrato/", "/financeiro/dre/", "/fluxo-caixa/", "/fluxo-caixa/importar/",
                    "/vendas/", "/vendas/importar/", "/compras/aprovacao/", "/logistica/cargas/", "/omie/", "/relatorios/kpi/saude/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 403, url)
            self.assertContains(r, "Sem acesso", status_code=403)

    def test_area_libera_so_a_propria(self):
        self._dar("Financeiro")
        self.assertEqual(self.client.get("/financeiro/extrato/").status_code, 200)
        self.assertEqual(self.client.get("/vendas/").status_code, 403)

    def test_telas_comuns_continuam_abertas(self):
        for url in ["/hoje/", "/problemas/", "/rotina/", "/compras/solicitacoes/", "/cadastros/clientes/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_cadastro_gravar_pede_area(self):
        self.assertEqual(self.client.post("/cadastros/clientes/novo/", {"nome": "X"}).status_code, 403)
        self._dar("Cadastro")
        self.assertNotEqual(self.client.post("/cadastros/clientes/novo/", {"nome": "X"}).status_code, 403)

    def test_vendedor_tem_vendas_mas_nao_financeiro(self):
        PerfilUsuario.objects.create(usuario=self.u, vendedor="JOAO")
        self.assertEqual(self.client.get("/vendas/").status_code, 200)
        self.assertEqual(self.client.get("/financeiro/pagar/").status_code, 403)

    def test_menu_esconde_o_que_nao_abre(self):
        self._dar("Produção")
        html = self.client.get("/hoje/").content.decode()
        self.assertIn("/chao-de-fabrica/", html)
        self.assertNotIn('href="/financeiro/receber/"', html)
        self.assertNotIn('href="/fluxo-caixa/"', html)

    def test_administrador_abre_tudo(self):
        adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(adm)
        for url in ["/financeiro/extrato/", "/vendas/", "/omie/", "/compras/aprovacao/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_migracao_nao_deixa_ninguem_sem_trabalhar(self):
        vend = User.objects.create_user("vend", "", "x")
        PerfilUsuario.objects.create(usuario=vend, vendedor="ANA")
        ja = User.objects.create_user("ja", "", "x")
        ja.groups.add(Group.objects.get_or_create(name="Produção")[0])
        MIG.liberar_quem_nao_tinha_area(apps, None)
        self.assertEqual(set(self.u.groups.values_list("name", flat=True)), set(MIG.AREAS))
        self.assertFalse(vend.groups.exists())
        self.assertEqual(list(ja.groups.values_list("name", flat=True)), ["Produção"])


class AngelSemSessaoTest(TestCase):
    def test_api_do_angel_nao_cai_no_login(self):
        r = self.client.post("/secretaria/api/angel/mensagem/", json.dumps({"de": "+5592991234567", "texto": "oi"}),
                             content_type="application/json", HTTP_AUTHORIZATION="Bearer errado")
        self.assertEqual(r.status_code, 401)   # chegou na API (antes: 302 para o login)


class VoltarSeguroTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(self.adm)

    def test_conciliacao_ignora_endereco_de_fora(self):
        r = self.client.post("/financeiro/conciliacao/importar/", {"voltar": "https://site-falso.com/"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/financeiro/conciliacao/")
        r = self.client.post("/financeiro/conciliacao/importar/", {"voltar": "//site-falso.com/"})
        self.assertEqual(r["Location"], "/financeiro/conciliacao/")
        r = self.client.post("/financeiro/conciliacao/importar/", {"voltar": "/financeiro/extrato/"})
        self.assertEqual(r["Location"], "/financeiro/extrato/")
