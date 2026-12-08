from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase

from . import kpis
from .models import FluxoCaixa, Venda


class KpiClientesTest(TestCase):
    def test_regras(self):
        hoje = date(2026, 12, 20)
        ini, fim = date(2026, 12, 1), date(2026, 12, 31)
        v = []
        # regular em set/out/nov, quase nada em dez -> caindo
        for m in (9, 10, 11):
            v.append((date(2026, m, 10), "REGULAR", D(1000), f"n{m}"))
        v.append((date(2026, 12, 5), "REGULAR", D(100), "n12"))
        v.append((date(2026, 12, 3), "NOVO", D(500), "x1"))                     # primeira compra no mês
        v.append((date(2026, 5, 1), "VOLTOU", D(10), "x2"))
        v.append((date(2026, 12, 2), "VOLTOU", D(300), "x3"))                   # mais de 90 dias depois
        v.append((date(2026, 9, 5), "SUMIU", D(700), "x4"))                     # 90 dias completam em 04/12
        k = kpis.calcular_clientes(v, ini, fim, hoje)
        self.assertEqual(k["compradores"], 3)
        self.assertEqual(k["n_novos"], 1)
        self.assertEqual([c for c, _ in k["reativados"]], ["VOLTOU"])
        self.assertEqual([c for c, *_ in k["perdidos"]], ["SUMIU"])
        self.assertEqual([c for c, *_ in k["caindo"]], ["REGULAR"])
        self.assertEqual(k["base"], 2)          # REGULAR e SUMIU compraram nos 90 dias antes de 01/12
        self.assertEqual(k["positivados"], 1)


class KpiFinanceiroTest(TestCase):
    def test_prazos_e_folga(self):
        hoje = date(2026, 12, 10)
        mk = lambda **kw: FluxoCaixa(fornecedor="X", categoria="C", grupo="G", tipo="t", **kw)
        t = [mk(data_emissao=date(2026, 11, 20), data_vencimento=date(2026, 12, 1), data_pagamento=date(2026, 12, 5),
                situacao="Recebido", valor_conta=D(1000), valor_pago=D(1000)),
             mk(data_emissao=date(2026, 12, 1), data_vencimento=date(2026, 12, 15), situacao="A vencer", valor_conta=D(400)),
             mk(data_emissao=date(2026, 11, 1), data_vencimento=date(2026, 12, 1), situacao="Atrasado", valor_conta=D(100)),
             mk(data_emissao=date(2026, 12, 1), data_vencimento=date(2026, 12, 20), situacao="A vencer", valor_conta=D(-300))]
        k = kpis.calcular_financeiro(t, date(2026, 12, 1), date(2026, 12, 31), hoje, D(1000), D(0))
        self.assertEqual(k["recebido"], D(1000))
        self.assertEqual(int(k["pmr"]), 15)
        self.assertEqual(k["rec_atraso"], D(1))
        self.assertEqual(k["carteira"], D(500))
        self.assertEqual(k["vencido"], D(100))
        self.assertEqual(k["folga30"], D(1000) + D(400) - D(300))


class TelasFase1Test(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("adm1", "", "x"))
        h = date.today()
        Venda.objects.create(data=h, cliente="A", produto="P", linha="Sacola", total=D(100), kg=D(10), vendedor="V", nota_fiscal="1")
        FluxoCaixa.objects.create(fornecedor="F", categoria="C", grupo="G", tipo="t", situacao="A vencer", valor_conta=D(-50),
                                  data_emissao=h, data_vencimento=h)

    def test_telas(self):
        for u in ["/hoje/", "/rotina/", "/rotina/todos/", "/resumo-do-dia/", "/relatorios/kpi/clientes/", "/relatorios/kpi/produtos/",
                  "/relatorios/kpi/financeiro/", "/relatorios/kpi/producao/", "/relatorios/kpi/saude/", "/relatorios/kpi/clientes/?mes=2026-01"]:
            self.assertEqual(self.client.get(u).status_code, 200, u)
        r = self.client.get("/financeiro/receber/")
        self.assertContains(r, "abas-tela")
        self.assertContains(r, "Inadimplência")
        self.assertIn("spreadsheetml", self.client.get("/relatorios/kpi/produtos/?csv=1")["Content-Type"])

    def test_rotina_por_area(self):
        u = User.objects.create_user("vend", password="x")
        self.client.force_login(u)
        r = self.client.get("/rotina/")
        self.assertNotContains(r, "Fechar o mês na DRE")   # sem a área Financeiro
        self.assertEqual(self.client.get("/rotina/todos/").status_code, 403)
