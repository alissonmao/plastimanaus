"""Faturamento → Todas as notas emitidas / Notas canceladas, alerta de cancelamento e DANFE."""
from datetime import date, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from . import omie
from .models import NotaFiscalOmie as N
from .problemas import Contexto, REGRAS

HOJE = date.today()


def nf(numero, dcan=None, valor="100.00", cliente="MERCADO ALFA", dias=1):
    ide = {"nNF": numero, "serie": "1", "dEmi": (HOJE - timedelta(days=dias)).strftime("%d/%m/%Y"), "finNFe": "1"}
    if dcan:
        ide["dCan"] = dcan.strftime("%d/%m/%Y")
    return {"ide": ide, "compl": {"nIdNF": 9000 + int(numero), "cChaveNFe": "1326" + numero.zfill(40)},
            "nfDestInt": {"cRazao": cliente, "cnpj_cpf": "11.222.333/0001-81"}, "total": {"ICMSTot": {"vNF": valor}},
            "det": [{"prod": {"cProd": "S1", "xProd": "SACOLA", "qCom": 10, "vUnCom": 10, "vTotItem": valor, "uCom": "kg"}}]}


def regra():
    return [r for r in REGRAS if r.id == "nf_cancelada"][0]


class NotasTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(self.adm)

    def _sincronizar(self, notas):
        cabs = [omie.cabecalho_nf(n, {}, {}) for n in notas]
        return omie.gravar_notas(cabs, None)

    def test_cabecalho(self):
        c = omie.cabecalho_nf(nf("123", dcan=HOJE), {}, {})
        self.assertEqual((c["numero"], c["situacao"], c["valor"], c["id_omie"], c["itens"]), ("123", N.CANCELADA, D("100.00"), 9123, 1))

    def test_cancelamento_de_nota_conhecida_gera_alerta(self):
        self._sincronizar([nf("1"), nf("2")])
        self.assertIsNone(regra().fn(Contexto()))
        _, novas = self._sincronizar([nf("1", dcan=HOJE), nf("2")])
        self.assertEqual([n.numero for n in novas], ["1"])
        r = regra().fn(Contexto())
        self.assertEqual(r.n, 1)
        self.assertEqual(r.itens[0]["nf"], "1")
        # a próxima sincronização não repete o alerta como novo
        _, novas = self._sincronizar([nf("1", dcan=HOJE), nf("2")])
        self.assertEqual(novas, [])

    def test_primeira_leitura_nao_alerta_historico(self):
        _, novas = self._sincronizar([nf("5", dcan=HOJE - timedelta(days=40), dias=45), nf("6", dcan=HOJE)])
        self.assertEqual([n.numero for n in novas], ["6"])
        self.assertEqual(N.objects.filter(situacao=N.CANCELADA).count(), 2)

    def test_telas(self):
        self._sincronizar([nf("1"), nf("2")])
        self._sincronizar([nf("1", dcan=HOJE), nf("2")])
        html = self.client.get("/faturamento/notas-emitidas/").content.decode()
        self.assertIn("Todas as notas fiscais emitidas", html)
        self.assertIn("Autorizada", html)
        self.assertIn("Cancelada", html)
        html = self.client.get("/faturamento/notas-canceladas/").content.decode()
        self.assertIn('desta nota">1<', html)
        self.assertIn("novo", html)
        self.assertNotIn('desta nota">2<', html)
        self.assertIn("Notas canceladas", self.client.get("/vendas/").content.decode())   # aba no Faturamento

    def test_danfe(self):
        self._sincronizar([nf("7")])
        n = N.objects.get()
        with mock.patch.object(omie, "chamar", return_value={"cUrlDanfe": "https://app.omie.com.br/danfe/7.pdf"}) as ch:
            r = self.client.get(f"/faturamento/nota/{n.pk}/danfe/")
        self.assertEqual(r["Location"], "https://app.omie.com.br/danfe/7.pdf")
        self.assertEqual(ch.call_args.args[:2], ("produtos/notafiscalutil/", "GetUrlDanfe"))
        self.assertEqual(ch.call_args.args[2], {"nCodNF": 9007})
        with mock.patch.object(omie, "chamar", side_effect=omie.OmieErro("sem chave")):
            r = self.client.get(f"/faturamento/nota/{n.pk}/danfe/", follow=True)
        self.assertContains(r, "Não foi possível abrir a DANFE")

    def test_usuario_sem_vendas_nao_abre(self):
        op = User.objects.create_user("op", "", "x")
        self.client.force_login(op)
        self.assertEqual(self.client.get("/faturamento/notas-canceladas/").status_code, 403)
