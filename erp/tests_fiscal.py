"""Vendas → Fiscal: impostos das notas, por empresa, UF, CFOP e pendências."""
from datetime import date, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import Group, User
from django.test import TestCase

from . import fiscal, omie
from .models import NotaFiscalOmie as N

HOJE = date.today()


def nota(numero, uf="AM", icms="18.00", cfop="5101", valor="100.00", dias=0, **kw):
    return {"ide": {"nNF": numero, "serie": "1", "dEmi": (HOJE - timedelta(days=dias)).strftime("%d/%m/%Y"), "finNFe": "1", **kw},
            "compl": {"nIdNF": int(numero), "cChaveNFe": "13" + numero.zfill(42)},
            "nfDestInt": {"cRazao": f"CLIENTE {numero}", "cnpj_cpf": "1"},
            "total": {"ICMSTot": {"vNF": valor, "vProd": valor, "vICMS": icms, "vST": "2.00", "vIPI": "5.00", "vPIS": "1.65",
                                  "vCOFINS": "7.60", "vICMSDeson": "0", "vTotTrib": "30.00"}},
            "det": [{"prod": {"CFOP": cfop, "vTotItem": valor}}], "_uf": uf}


def gravar(*notas):
    cabs = []
    for n in notas:
        c = omie.cabecalho_nf(n, {}, {})
        c["estado"] = n["_uf"]
        cabs.append(c)
    omie.gravar_notas(cabs, None)


class FiscalTest(TestCase):
    def setUp(self):
        self.u = User.objects.create_user("u", "", "x")
        self.u.groups.add(Group.objects.get_or_create(name="Vendas")[0])
        self.client.force_login(self.u)

    def test_le_impostos_e_cfop(self):
        gravar(nota("1"))
        n = N.objects.get()
        self.assertTrue(n.impostos_lidos)
        self.assertEqual((n.icms, n.icms_st, n.ipi, n.pis, n.cofins, n.tributos_aprox), (D("18"), D("2"), D("5"), D("1.65"), D("7.60"), D("30")))
        self.assertEqual(n.cfops, {"5101": 100.0})

    def test_resumo(self):
        gravar(nota("1"), nota("2", uf="SP", cfop="6101", icms="12.00"), nota("3", dCan=HOJE.strftime("%d/%m/%Y")))
        html = self.client.get("/vendas/fiscal/").content.decode()
        self.assertIn("Impostos nas notas de saída", html)
        self.assertIn("R$ 200,00", html)                 # 2 autorizadas (a cancelada fica fora)
        self.assertIn("R$ 30,00", html)                  # ICMS 18 + 12
        self.assertIn("1 cancelada", html)
        self.assertIn("Mês a mês", html)
        r = self.client.get("/vendas/fiscal/?exportar=1")
        self.assertEqual(r["Content-Type"].split(";")[0], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_por_uf_e_cfop(self):
        gravar(nota("1"), nota("2", uf="SP", cfop="6101", valor="300.00"))
        html = self.client.get("/vendas/fiscal/estados/").content.decode()
        self.assertIn("São Paulo", html)
        self.assertIn("dentro do estado", html)
        self.assertIn("R$ 300,00", html)
        html = self.client.get("/vendas/fiscal/cfop/").content.decode()
        self.assertIn("6.101", html)
        self.assertIn("Venda de produção do estabelecimento (outro estado)", html)

    def test_pendencias(self):
        gravar(nota("1", dCan=HOJE.strftime("%d/%m/%Y")))
        N.objects.create(numero="9", emissao=HOJE, cliente="X", situacao=N.AUTORIZADA)   # sem impostos lidos
        html = self.client.get("/vendas/fiscal/pendencias/").content.decode()
        self.assertIn("Notas canceladas", html)
        self.assertIn("Notas sem impostos lidos", html)
        self.assertIn(">1<", html)
        self.assertIn(">9<", html)

    def test_descricao_cfop(self):
        self.assertEqual(fiscal.descricao_cfop("6109"), "Venda de produção destinada à Zona Franca de Manaus ou ALC (outro estado)")
        self.assertEqual(fiscal.descricao_cfop("1201"), "Devolução de venda de produção (entrada)")

    def test_buscar_12_meses_so_admin(self):
        self.assertEqual(self.client.post("/vendas/fiscal/buscar-12-meses/").status_code, 403)
        adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(adm)
        with mock.patch("erp.omie.configurado", return_value=True), mock.patch("subprocess.Popen") as popen:
            self.client.post("/vendas/fiscal/buscar-12-meses/")
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--so") + 1], "notas")
        de = date.fromisoformat(cmd[cmd.index("--de") + 1])
        self.assertLessEqual(de, HOJE - timedelta(days=300))

    def test_sem_area_vendas_nao_abre(self):
        self.client.force_login(User.objects.create_user("op", "", "x"))
        self.assertEqual(self.client.get("/vendas/fiscal/").status_code, 403)


class MesesSemNotasTest(TestCase):
    def test_avisa_mes_com_faturamento_sem_notas(self):
        from .models import Venda
        adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(adm)
        antigo = (HOJE.replace(day=1) - timedelta(days=95)).replace(day=10)
        Venda.objects.create(data=antigo, cliente="X", produto="1 - P", linha="Sacola", total=D(10), tipo_documento="Nota Fiscal", nota_fiscal="1")
        gravar(nota("1"))
        html = self.client.get("/vendas/fiscal/").content.decode()
        self.assertIn("ainda não foram buscadas no Omie", html)
        self.assertIn("não buscado", html)
        self.assertIn("Buscar 12 meses no Omie", html)


class SoNotasTest(TestCase):
    def test_so_notas_nao_regrava_faturamento(self):
        with mock.patch.object(omie, "buscar_vendas", side_effect=lambda de, ate, notas: notas.append(omie.cabecalho_nf(nota("50"), {}, {})) or []), \
             mock.patch.object(omie, "buscar_notas_extras", return_value=[]), mock.patch("erp.fontes.substituir_omie") as subst, \
             mock.patch.object(omie, "configurado", return_value=True):
            msg = omie.sincronizar(HOJE - timedelta(days=300), HOJE, fluxo=False, vendas=True, saida=lambda *_: None, so_notas=True)
        self.assertFalse(subst.called)
        self.assertIn("só notas e impostos", msg)
        self.assertTrue(N.objects.filter(numero="50").exists())
