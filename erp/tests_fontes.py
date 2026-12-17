from datetime import date
from decimal import Decimal as D

from django.test import TestCase

from . import fontes
from .models import FluxoCaixa, Venda


def venda(d, total, doc="Nota Fiscal", cli="C"):
    return dict(data=d, cliente=cli, produto="1 - P", linha="L", total=D(total), tipo_documento=doc)


def fluxo(d, v, nome="F"):
    return dict(fornecedor=nome, categoria="Cat", data_emissao=d, grupo="G", situacao="A vencer", tipo="x", valor_conta=D(v))


class DuasFontesTest(TestCase):
    def test_vendas_planilha_e_omie(self):
        # 1) planilha de nov e dez, com um recibo em dezembro
        a = fontes.importar_planilha("vendas", [venda(date(2026, 11, 10), 100), venda(date(2026, 12, 3), 200),
                                                venda(date(2026, 12, 3), 50, doc="Recibo"), venda(date(2026, 12, 20), 300)])
        self.assertEqual((a["importados"], a["usados"], a["escondidos"]), (4, 4, 0))
        self.assertEqual(Venda.objects.count(), 4)
        # 2) Omie sincroniza 01 a 08/12: a planilha desses dias some das telas (menos o recibo), nada é apagado
        fontes.substituir_omie("vendas", date(2026, 12, 1), date(2026, 12, 8), [venda(date(2026, 12, 3), 210)])
        vis = sorted((v.data.day, int(v.total), v.origem) for v in Venda.objects.all())
        self.assertEqual(vis, [(3, 50, "planilha"), (3, 210, "omie"), (10, 100, "planilha"), (20, 300, "planilha")])
        self.assertEqual(Venda.todos.count(), 5)
        # 3) nova planilha de dezembro: troca só a planilha; o Omie fica; dias cobertos entram guardados
        a = fontes.importar_planilha("vendas", [venda(date(2026, 12, 1), 10), venda(date(2026, 12, 4), 220),
                                                venda(date(2026, 12, 15), 330), venda(date(2026, 12, 20), 300)])
        self.assertEqual((a["apagados"], a["usados"], a["escondidos"]), (3, 2, 2))
        vis = sorted((v.data.day, int(v.total), v.origem) for v in Venda.objects.all())
        self.assertEqual(vis, [(3, 210, "omie"), (10, 100, "planilha"), (15, 330, "planilha"), (20, 300, "planilha")])
        dez = [l for l in a["linhas"] if l["mes"] == "12/2026"][0]
        self.assertEqual((dez["o_n"], dez["p_n"], int(dez["dif"]), dez["fonte"]), (1, 4, 650, "Omie + planilha (dias sem Omie)"))
        self.assertTrue(dez["alerta"])
        # 4) nova sincronização do Omie não apaga a planilha
        fontes.substituir_omie("vendas", date(2026, 12, 1), date(2026, 12, 8), [venda(date(2026, 12, 3), 215)])
        self.assertEqual(Venda.todos.filter(origem="planilha").count(), 5)
        self.assertEqual(Venda.objects.filter(origem="omie").get().total, D(215))

    def test_fluxo(self):
        fontes.substituir_omie("fluxo", date(2026, 12, 1), date(2026, 12, 8), [fluxo(date(2026, 12, 2), 500)])
        a = fontes.importar_planilha("fluxo", [fluxo(date(2026, 12, 2), 480), fluxo(date(2026, 12, 12), 90)])
        self.assertEqual((a["usados"], a["escondidos"]), (1, 1))
        self.assertEqual(sorted(int(r.valor_conta) for r in FluxoCaixa.objects.all()), [90, 500])


class LinhaPadraoTest(TestCase):
    def test_familias_do_omie_viram_as_linhas_das_telas(self):
        from .omie import linha_padrao
        self.assertEqual(linha_padrao("BOBINAS"), "Bobina")
        self.assertEqual(linha_padrao("SACOLAS"), "Sacola")
        self.assertEqual(linha_padrao("SACOS DE LIXO"), "Saco de lixo")
        self.assertEqual(linha_padrao("Bobina"), "Bobina")
        self.assertEqual(linha_padrao("MASTERBATCH"), "Masterbatch")
        self.assertEqual(linha_padrao("TAMPAS"), "TAMPAS")   # sem equivalente: fica como veio
        self.assertIsNone(linha_padrao(None))
