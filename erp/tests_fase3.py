import datetime as dt
from datetime import date
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase

from . import custos
from .models import Apontamento, CustoClasse, CustoConfig, Familia, FluxoCaixa, Maquina, Setor, Turno


def pago(cat, v, dia):
    FluxoCaixa.objects.create(fornecedor="F", categoria=cat, grupo="G", tipo="t", situacao="Pago", valor_conta=-v, valor_pago=-v,
                              data_emissao=dia, data_pagamento=dia)


class CustoTest(TestCase):
    def setUp(self):
        s = Setor.objects.create(nome="Extrusão", processo="extrusao")
        c = Setor.objects.create(nome="Corte", processo="corte")
        t = Turno.objects.create(codigo="1T", processo="extrusao", hora_inicio=dt.time(6), hora_fim=dt.time(14))
        me = Maquina.objects.create(codigo="E1", descricao="E1", familia=Familia.objects.create(nome="FE", setor=s))
        mc = Maquina.objects.create(codigo="C1", descricao="C1", familia=Familia.objects.create(nome="FC", setor=c))
        Apontamento.objects.create(data=date(2026, 11, 10), turno=t, maquina=me, ok_kg=D(1000))
        Apontamento.objects.create(data=date(2026, 11, 10), turno=t, maquina=mc, ok_kg=D(900))   # a bobina virou sacola: não conta
        pago("Energia Elétrica", D(3000), date(2026, 11, 5))
        pago("Salários", D(10000), date(2026, 11, 5))
        pago("Compras de Materia Prima", D(8000), date(2026, 11, 6))
        pago("Empréstimo Banco", D(5000), date(2026, 11, 7))
        pago("Material de Escritório", D(500), date(2026, 11, 7))

    def test_sugestao(self):
        self.assertEqual(custos.sugerir("Energia Elétrica"), "fabrica")
        self.assertEqual(custos.sugerir("Compras de Materia Prima"), "materia_prima")
        self.assertEqual(custos.sugerir("Empréstimo Banco"), "fora")
        self.assertEqual(custos.sugerir("Material de Escritório"), "despesas")

    def test_calculo_com_folha_dividida(self):
        CustoClasse.objects.create(categoria="Salários", classe="fabrica", pct_fabrica=70)
        cfg = CustoConfig.atual()
        cfg.depreciacao = D(1000)
        cfg.save()
        c = custos.calcular("2026-11", cfg)
        self.assertEqual(c["kg"], D(1000))
        self.assertEqual(c["fabrica"], D(3000) + D(7000) + D(1000))
        self.assertEqual(c["despesas"], D(3000) + D(500))
        self.assertEqual(c["materia_prima"], D(8000))
        self.assertEqual(c["fora"], D(5000))
        self.assertEqual(c["por_kg"], D("14.5"))
        self.assertEqual(custos.preco_sugerido(D(8), 20), D(10))

    def test_media_e_telas(self):
        md = custos.media(hoje=date(2026, 12, 15))
        self.assertEqual(md["kg"], D(1000))
        self.assertEqual(md["mp_kg"], D(8))
        self.client.force_login(User.objects.create_superuser("adm3", "", "x"))
        for u in ["/financeiro/custos/", "/financeiro/custos/?mes=2026-11", "/financeiro/custos/painel/", "/financeiro/custos/classificacao/"]:
            self.assertEqual(self.client.get(u).status_code, 200, u)
        self.client.post("/financeiro/custos/classificacao/", {"c::Salários": "fabrica", "p::Salários": "60"})
        self.assertEqual(CustoClasse.objects.get(categoria="Salários").pct_fabrica, D(60))
        self.client.post("/financeiro/custos/", {"margem": "25", "depreciacao": "0", "provisao": "0", "meses_media": "3", "base_kg": "todos"})
        self.assertEqual(CustoConfig.atual().margem, D(25))
