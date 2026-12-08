import io
from datetime import date
from decimal import Decimal as D

import openpyxl
from django.contrib.auth.models import User
from django.test import TestCase

from . import conciliacao as CC
from . import dda
from .models import DdaBoleto, ExtratoLinha, FluxoCaixa

OFX_ITAU = """OFXHEADER:100
DATA:OFXSGML
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><BANKACCTFROM><BANKID>0341<ACCTID>12345-6</BANKACCTFROM><BANKTRANLIST>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261201<TRNAMT>1000.00<FITID>1<MEMO>SALDO ANTERIOR</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261202<TRNAMT>500.00<FITID>2<MEMO>PIX RECEBIDO CLIENTE ALFA</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261202<TRNAMT>-200.00<FITID>3<MEMO>SISPAG FORNECEDOR BETA</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261202<TRNAMT>-12.50<FITID>4<MEMO>TAR PACOTE</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261203<TRNAMT>-300.00<FITID>5<MEMO>PIX ENVIADO PLASTI MANAUS LTDA</STMTTRN>
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20261202<TRNAMT>1287.50<FITID>6<MEMO>SALDO DO DIA</STMTTRN>
</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""
OFX_BRAD = """<OFX><BANKACCTFROM><BANKID>237<ACCTID>999-1</BANKACCTFROM>
<STMTTRN><DTPOSTED>20261203120000[-3:BRT]<TRNAMT>300,00<FITID>a<MEMO>TED PLASTI MANAUS</STMTTRN></OFX>"""


def tit(**kw):
    base = dict(categoria="C", grupo="G", tipo="t", data_emissao=date(2026, 11, 20), cnpj_cpf="11.222.333/0001-44")
    base.update(kw)
    return FluxoCaixa.objects.create(**base)


class ConciliacaoTest(TestCase):
    def test_leitura_e_conferencia(self):
        o = CC.ler_ofx(OFX_ITAU.encode())
        self.assertEqual((o["banco"], o["conta"], len(o["linhas"])), ("itau", "12345-6", 4))
        self.assertIn("fechou", CC.conferir_leitura(o))
        self.assertEqual([CC.tipo_linha(l["memo"], l["valor"]) for l in o["linhas"]], ["recebimento", "pagamento", "banco", "transferencia"])
        self.assertEqual(CC.ler_ofx(OFX_BRAD.encode("cp1252"))["linhas"][0]["valor"], D("300.00"))

    def test_casamento_e_reimportar(self):
        tit(fornecedor="CLIENTE ALFA", situacao="Recebido", valor_conta=D(500), valor_pago=D(500), data_pagamento=date(2026, 12, 1), conta_corrente="Itaú")
        tit(fornecedor="FORNECEDOR BETA", situacao="Pago", valor_conta=D(-200), valor_pago=D(-200), data_pagamento=date(2026, 12, 4), conta_corrente="Bradesco")
        tit(fornecedor="OUTRO", situacao="Recebido", valor_conta=D(77), valor_pago=D(77), data_pagamento=date(2026, 12, 2), conta_corrente="Itaú")
        CC.importar("itau.ofx", OFX_ITAU.encode())
        CC.importar("brad.ofx", OFX_BRAD.encode())
        linhas = list(ExtratoLinha.objects.all())
        tits, usados = CC.casar(linhas, date(2026, 12, 1), date(2026, 12, 31))
        sit = {l.memo: l.sit for l in linhas}
        self.assertEqual(sit["PIX RECEBIDO CLIENTE ALFA"], "conciliado")
        self.assertEqual(sit["SISPAG FORNECEDOR BETA"], "sem_par")        # pago pelo Bradesco no Omie: não serve
        self.assertEqual(sit["PIX ENVIADO PLASTI MANAUS LTDA"], "conciliado")  # par na conta do Bradesco
        self.assertEqual([t["nome"] for t in CC.lado_omie(tits, usados, linhas)], ["OUTRO"])
        l = ExtratoLinha.objects.get(memo="SISPAG FORNECEDOR BETA")
        l.conferido, l.obs = True, "ok"
        l.save()
        CC.importar("itau.ofx", OFX_ITAU.encode())   # reimportar não duplica e mantém o conferido
        self.assertEqual(ExtratoLinha.objects.filter(conta="12345-6").count(), 4)
        self.assertTrue(ExtratoLinha.objects.get(memo="SISPAG FORNECEDOR BETA").conferido)


def planilha_dda():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Consulta Boletos Recebidos"])
    ws.append(["CPF/CNPJ: 99.888.777/0001-66"])
    ws.append(["Pagador", "Beneficiário", "CPF/CNPJ", "Venc.", "Nº Doc", "Valor até venc.", "Código de barras"])
    ws.append(["PLASTI", "FORN UM", "11.222.333/0001-44", "10/12/2026", "123", "1.000,00", "34191" + "0" * 39])
    ws.append(["PLASTI", "FORN UM", "11.222.333/0001-44", "15/12/2026", "124", "250,00", "34191" + "1" * 39])
    ws.append(["PLASTI", "DESCONHECIDO", "55.444.333/0001-22", "12/12/2026", "9", "99,00", "34191" + "2" * 39])
    ws.append(["CLIENTE", "PLASTI MANAUS", "99.888.777/0001-66", "12/12/2026", "1", "10,00", "34191" + "3" * 39])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class DdaTest(TestCase):
    def test_importar_e_conferir(self):
        tit(fornecedor="FORN UM", situacao="A vencer", valor_conta=D(-1000), data_vencimento=date(2026, 12, 11), numero_documento="123")
        tit(fornecedor="FORN UM", situacao="A vencer", valor_conta=D(-240), data_vencimento=date(2026, 12, 15))
        imp, n, novos = dda.importar("dda.xlsx", planilha_dda())
        self.assertEqual((n, novos), (4, 4))
        bols = list(DdaBoleto.objects.all())
        dda.conferir(bols)
        sit = {(b.beneficiario, b.doc): b.sit for b in bols}
        self.assertEqual(sit[("FORN UM", "123")], "ok")
        self.assertEqual(sit[("FORN UM", "124")], "valor_dif")
        self.assertEqual(sit[("DESCONHECIDO", "9")], "sem_fornecedor")
        self.assertEqual(sit[("PLASTI MANAUS", "1")], "proprio")
        self.assertEqual(dda.importar("dda.xlsx", planilha_dda())[2], 0)   # de novo: nenhum novo
        self.assertEqual(dda.linha_digitavel("34191" + "0" * 39)[:5], "34190")

    def test_telas(self):
        self.client.force_login(User.objects.create_superuser("adm2", "", "x"))
        dda.importar("dda.xlsx", planilha_dda())
        CC.importar("itau.ofx", OFX_ITAU.encode())
        for u in ["/financeiro/dda/", "/financeiro/dda/?aba=todos&sit=pendentes", "/financeiro/conciliacao/?de=2026-12-01&ate=2026-12-31",
                  "/financeiro/conciliacao/?sit=pendentes", "/problemas/", "/hoje/"]:
            self.assertEqual(self.client.get(u).status_code, 200, u)
        b = DdaBoleto.objects.get(beneficiario="DESCONHECIDO")
        self.client.post(f"/financeiro/dda/{b.pk}/acao/", {"acao": "nao_nosso", "motivo": "golpe", "sempre": "1"})
        b.refresh_from_db()
        self.assertEqual(b.nn_motivo, "golpe")
        r = self.client.post("/financeiro/conciliacao/importar/", {"arquivo": io.BytesIO(b"lixo")}, follow=True)
        self.assertContains(r, "não parece um extrato OFX")
