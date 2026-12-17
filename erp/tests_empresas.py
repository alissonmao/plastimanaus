"""Duas empresas no Omie (201 e 301, mesmo CNPJ): sincronização por empresa, filtro Todas/201/301 e etiqueta nas telas."""
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings

from . import empresas as E
from . import omie
from .models import EmpresaOmie, FluxoCaixa, PedidoOmie, SaldoContaOmie

IE = {"k201": "06.201.286-0", "k301": "06.301.030-5"}


def titulo(cod, valor, forn):
    return dict(fornecedor=forn, categoria="Cat", data_emissao=date(2026, 12, 1), grupo="G", situacao="A vencer",
                tipo="2. Contas a Pagar", valor_conta=Decimal(valor), omie_codigo=cod)


class FalsoOmie:
    """Responde como o Omie de cada empresa, conforme a App Key usada."""
    def __init__(self):
        self.titulos = {"k201": [titulo(1, "-100", "FORNECEDOR A")], "k301": [titulo(1, "-300", "FORNECEDOR B")]}
        self.pedidos = {"k201": [55], "k301": [55, 66]}

    def chave(self):
        return omie.chaves()[0]

    def empresa(self, key, secret):
        return {"razao_social": "PLASTI MANAUS", "cnpj": "00.000.000/0001-00", "inscricao_estadual": IE[key]}

    def fluxo(self, de, ate):
        return [dict(t) for t in self.titulos[self.chave()]]

    def pedidos_omie(self, saida=print):
        k = self.chave()
        with mock.patch("erp.omie.mapa_clientes", return_value={}), mock.patch("erp.omie.mapa_vendedores", return_value={}), \
                mock.patch("erp.omie.paginar", return_value=iter([{"cabecalho": {"codigo_pedido": c, "numero_pedido": str(c)},
                                                                   "infoCadastro": {}} for c in self.pedidos[k]])):
            return ORIG_PEDIDOS(saida=saida)


ORIG_PEDIDOS = omie.sincronizar_pedidos


@override_settings(OMIE_APP_KEY="k201", OMIE_APP_SECRET="s201", SECRETARIA_CHAVE="5A0bLdQmFQ1eY2x0X3qY0m8yq6p1y9mJr2Gx3Yb1c2E=")
class EmpresasTest(TestCase):
    def setUp(self):
        cache.clear()
        self.e201 = EmpresaOmie.objects.get(codigo="201")
        self.e301 = EmpresaOmie.objects.get(codigo="301")
        self.f = FalsoOmie()

    def chaves_301(self):
        from secretaria import config
        config.salvar("OMIE_301_APP_KEY", "k301")
        config.salvar("OMIE_301_APP_SECRET", "s301")

    def sincronizar(self):
        f = self.f
        with mock.patch("erp.omie.empresa_das_chaves", side_effect=f.empresa), \
                mock.patch("erp.omie.buscar_fluxo", side_effect=f.fluxo), \
                mock.patch("erp.omie.buscar_vendas", return_value=[]), \
                mock.patch("erp.omie.buscar_notas_extras", return_value=[]), \
                mock.patch("erp.omie.atualizar_saldos", return_value=0), \
                mock.patch("erp.omie.sincronizar_estoque", return_value=""), \
                mock.patch("erp.omie.sincronizar_pedidos", side_effect=f.pedidos_omie), \
                mock.patch("erp.auditoria.quem_alterou", return_value=None, create=True):
            call_command("sincronizar_omie", "--de", "2026-12-01", "--ate", "2026-12-31", stdout=mock.MagicMock())

    def test_migracao_cria_201_e_301(self):
        self.assertEqual(list(EmpresaOmie.objects.values_list("codigo", "inscricao_estadual")),
                         [("201", "06.201.286-0"), ("301", "06.301.030-5")])

    def test_so_chaves_de_integracoes_marcam_tudo_na_empresa_da_inscricao(self):
        antigo = FluxoCaixa.objects.create(**titulo(9, "-50", "ANTIGO"), origem="planilha")
        self.sincronizar()
        antigo.refresh_from_db()
        self.assertEqual(antigo.empresa, self.e201)   # dados de antes adotados pela 201 (inscrição das chaves)
        self.assertEqual(set(FluxoCaixa.todos.filter(origem="omie").values_list("empresa__codigo", flat=True)), {"201"})

    def test_duas_empresas_sincronizam_separadas_com_mesmo_codigo_omie(self):
        self.chaves_301()
        self.sincronizar()
        omie_rows = FluxoCaixa.todos.filter(origem="omie")
        self.assertEqual(sorted(omie_rows.values_list("empresa__codigo", "valor_conta")),
                         [("201", Decimal("-100.00")), ("301", Decimal("-300.00"))])
        # pedido 55 existe nas duas empresas sem conflito; a 301 tem também o 66
        self.assertEqual(sorted(PedidoOmie.objects.values_list("empresa__codigo", "codigo")), [("201", 55), ("301", 55), ("301", 66)])
        # sincronizar de novo não apaga a outra empresa
        self.f.pedidos["k301"] = [66]
        self.sincronizar()
        self.assertEqual(sorted(PedidoOmie.objects.values_list("empresa__codigo", "codigo")), [("201", 55), ("301", 66)])

    def test_resposta_vazia_de_uma_empresa_nao_apaga_nada_dela_e_nao_para_a_outra(self):
        self.chaves_301()
        self.f.titulos["k301"] = [titulo(i, "-1", f"F{i}") for i in range(30)]
        self.sincronizar()
        self.f.titulos["k301"] = []
        self.f.titulos["k201"] = [titulo(1, "-111", "FORNECEDOR A")]
        self.sincronizar()
        self.assertEqual(FluxoCaixa.todos.filter(empresa=self.e301, origem="omie").count(), 30)
        self.assertEqual(FluxoCaixa.todos.get(empresa=self.e201, origem="omie").valor_conta, Decimal("-111.00"))

    def test_filtro_da_requisicao(self):
        SaldoContaOmie.objects.create(empresa=self.e201, codigo=1, descricao="Banco", saldo=10)
        SaldoContaOmie.objects.create(empresa=self.e301, codigo=1, descricao="Banco", saldo=20)
        self.assertEqual(SaldoContaOmie.objects.count(), 2)
        tok = E.definir(self.e301.pk)
        try:
            self.assertEqual(list(SaldoContaOmie.objects.values_list("saldo", flat=True)), [Decimal("20.00")])
        finally:
            E.resetar(tok)

    def test_seletor_no_topo_e_etiqueta(self):
        u = User.objects.create_user("ana", password="x", is_staff=True)
        self.client.force_login(u)
        FluxoCaixa.objects.create(**titulo(1, "-100", "FORNECEDOR A"), origem="omie", empresa=self.e201)
        FluxoCaixa.objects.create(**titulo(2, "-300", "FORNECEDOR B"), origem="omie", empresa=self.e301)
        r = self.client.get("/financeiro/pagar/?situacao=todos")
        html = r.content.decode()
        self.assertIn('class="emp-sel', html)
        self.assertIn("FORNECEDOR A", html)
        self.assertIn("FORNECEDOR B", html)
        self.assertIn('<span class="emp emp-201"', html)
        # escolhe só a 301
        r = self.client.get(f"/empresa/?e={self.e301.pk}&next=/financeiro/pagar/%3Fsituacao%3Dtodos")
        self.assertEqual(r["Location"], "/financeiro/pagar/?situacao=todos")
        html = self.client.get("/financeiro/pagar/?situacao=todos").content.decode()
        self.assertNotIn("FORNECEDOR A", html)
        self.assertIn("FORNECEDOR B", html)
        # volta para Todas; e não aceita redirecionar para fora do ERP
        r = self.client.get("/empresa/?next=https://exemplo.com/")
        self.assertEqual(r["Location"], "/")
        self.assertIn("FORNECEDOR A", self.client.get("/financeiro/pagar/?situacao=todos").content.decode())

    def test_integracoes_tem_chaves_da_201_e_da_301(self):
        u = User.objects.create_user("adm", password="x", is_staff=True)
        self.client.force_login(u)
        html = self.client.get("/secretaria/integracoes/").content.decode()
        self.assertIn("Omie 201 (IE 06.201.286-0): App Key", html)
        self.assertIn("Omie 301 (IE 06.301.030-5): App Key", html)
        self.assertIn("Omie 301 (IE 06.301.030-5): App Secret", html)
        html = self.client.get("/omie/empresas/").content.decode()
        self.assertIn("Sistema → Integrações", html)
        self.assertEqual(html.count("faltam"), 1)   # a 201 usa as chaves gerais; falta a 301
        self.chaves_301()
        self.assertNotIn("faltam", self.client.get("/omie/empresas/").content.decode())

    def test_testar_chave_da_301_confere_inscricao(self):
        from secretaria import servicos
        self.chaves_301()
        with mock.patch("erp.omie.empresa_das_chaves", side_effect=self.f.empresa):
            ok, msg = servicos.testar("OMIE_301_APP_KEY")
            self.assertTrue(ok, msg)
            self.assertIn("06.301.030-5", msg)
            ok, msg = servicos.testar("OMIE_APP_KEY")   # 201: chaves gerais
            self.assertTrue(ok, msg)
        # chaves da 201 coladas no lugar da 301: o teste avisa
        from secretaria import config
        config.salvar("OMIE_301_APP_KEY", "k201")
        with mock.patch("erp.omie.empresa_das_chaves", side_effect=self.f.empresa):
            ok, msg = servicos.testar("OMIE_301_APP_KEY")
        self.assertFalse(ok)
        self.assertIn("não são da 301", msg)
