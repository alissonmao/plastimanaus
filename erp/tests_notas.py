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
        n, canc, _ = omie.gravar_notas(cabs, None)
        return n, canc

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


def devolucao(numero, ref_chave, valor="300.00", dias=0):
    d = nf(numero, valor=valor, dias=dias)
    d["ide"]["finNFe"] = "4"
    d["ide"]["NFref"] = [{"refNFe": ref_chave}]
    return d


class CanceladasEDevolucoesTest(TestCase):
    """Simula o Omie: a lista de vigentes não traz as canceladas (só com filtrar_por_status="C")."""

    def setUp(self):
        self.adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.client.force_login(self.adm)

    def _omie(self, vigentes, canceladas=(), entradas=()):
        def paginar(endpoint, call, lista, param=None, **kw):
            if param.get("tpNF") == "0":
                return iter(list(entradas))
            return iter(list(canceladas) if param.get("filtrar_por_status") == "C" else list(vigentes))
        return paginar

    def _sync(self, **kw):
        with mock.patch.object(omie, "paginar", side_effect=self._omie(**kw)), \
             mock.patch.object(omie, "mapa_clientes", return_value={}), mock.patch.object(omie, "mapa_vendedores", return_value={}), \
             mock.patch.object(omie, "mapa_produtos", return_value={}), mock.patch.object(omie, "_historico_produtos", return_value=({}, {})), \
             mock.patch("erp.fontes.substituir_omie", return_value=0):
            return omie.sincronizar(HOJE - timedelta(days=30), HOJE, fluxo=False, vendas=True, saida=lambda *_: None, empresa=None)

    def test_pede_as_canceladas_ao_omie(self):
        chamadas = []
        orig = self._omie(vigentes=[nf("10")], canceladas=[nf("11", dcan=HOJE)])

        def espia(endpoint, call, lista, param=None, **kw):
            chamadas.append(dict(param))
            return orig(endpoint, call, lista, param, **kw)
        with mock.patch.object(omie, "paginar", side_effect=espia), \
             mock.patch.object(omie, "mapa_clientes", return_value={}), mock.patch.object(omie, "mapa_vendedores", return_value={}), \
             mock.patch.object(omie, "mapa_produtos", return_value={}), mock.patch.object(omie, "_historico_produtos", return_value=({}, {})), \
             mock.patch("erp.fontes.substituir_omie", return_value=0), mock.patch.object(omie, "configurado", return_value=True):
            omie.sincronizar(HOJE - timedelta(days=30), HOJE, fluxo=False, vendas=True, saida=lambda *_: None)
        self.assertIn(("1", "C"), [(c.get("tpNF"), c.get("filtrar_por_status")) for c in chamadas])
        self.assertIn(("0", "N"), [(c.get("tpNF"), c.get("filtrar_por_status")) for c in chamadas])
        self.assertEqual(N.objects.get(numero="11").situacao, N.CANCELADA)

    def test_nota_que_some_das_vigentes_e_aparece_cancelada(self):
        with mock.patch.object(omie, "configurado", return_value=True):
            self._sync(vigentes=[nf("20"), nf("21")])
            msg = self._sync(vigentes=[nf("21")], canceladas=[nf("20", dcan=HOJE)])
        self.assertIn("1 cancelada agora", msg)
        self.assertEqual(N.objects.get(numero="20").situacao, N.CANCELADA)
        html = self.client.get("/faturamento/notas-canceladas/").content.decode()
        self.assertIn('desta nota">20<', html)
        self.assertEqual([r.id for r in REGRAS if r.id == "nf_cancelada"], ["nf_cancelada"])
        self.assertEqual(regra().fn(Contexto()).n, 1)

    def test_devolucao_de_cliente(self):
        venda = nf("30")
        chave = venda["compl"]["cChaveNFe"]
        dev = devolucao("31", chave)
        dev["ide"]["NFref"][0]["refNFe"] = chave
        compra = nf("32")   # entrada que não é devolução: fica de fora
        with mock.patch.object(omie, "configurado", return_value=True):
            msg = self._sync(vigentes=[venda], entradas=[dev, compra])
        self.assertIn("1 devolução nova", msg)
        d = N.objects.get(numero="31")
        self.assertEqual((d.tipo, d.situacao, d.nf_referenciada), ("entrada", N.DEVOLUCAO, chave))
        self.assertFalse(N.objects.filter(numero="32").exists())
        html = self.client.get("/faturamento/notas-devolvidas/").content.decode()
        self.assertIn('desta nota">31<', html)
        self.assertIn("NF 30", html)                       # mostra a nota de venda devolvida
        self.assertIn("novo", html)
        r = [x for x in REGRAS if x.id == "nf_devolvida"][0].fn(Contexto())
        self.assertEqual((r.n, r.itens[0]["original"]), (1, "30"))
        # devolução não aparece em "Todas as notas emitidas" (são as de saída)
        self.assertNotIn('desta nota">31<', self.client.get("/faturamento/notas-emitidas/").content.decode())
