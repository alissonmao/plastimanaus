import json
from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from . import frota as F
from .models import (Abastecimento, Carga, CargaEntrega, DocumentoVeiculo, Manutencao, Motorista, PedidoVenda, PlanoManutencao, PosicaoGps,
                     Veiculo)


class FrotaTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_superuser("adm7", "", "x")
        self.uz = User.objects.create_user("ze7", "", "x")
        self.m = Motorista.objects.create(nome="Zé", usuario=self.uz, token="k" * 32, cnh_validade=date.today() + timedelta(days=10))
        self.v = Veiculo.objects.create(placa="ABC1D23", modelo="Accelo", km_atual=10000, motorista=self.m, capacidade_kg=3000)
        self.client.force_login(self.adm)

    def test_gps(self):
        agora = timezone.now()
        corpo = {"pontos": [{"lat": -3.1, "lon": -60.0, "t": agora.timestamp() * 1000, "vel": 10, "bat": 80},
                            {"lat": 999, "lon": 0, "t": agora.timestamp() * 1000}]}
        self.client.logout()
        self.assertEqual(self.client.post("/frota/gps/", json.dumps(corpo), content_type="application/json", HTTP_X_TOKEN="errado" * 5).status_code, 403)
        r = self.client.post("/frota/gps/", json.dumps(corpo), content_type="application/json", HTTP_X_TOKEN="k" * 32).json()
        self.assertEqual((r["rastrear"], r["intervalo"], r["gravados"]), (True, 120, 1))
        self.assertEqual(PosicaoGps.objects.get().bat, 80)
        self.m.rastrear = False
        self.m.save()
        self.assertFalse(self.client.post("/frota/gps/", json.dumps({"pontos": []}), content_type="application/json", HTTP_X_TOKEN="k" * 32).json()["rastrear"])

    def test_consumo_e_custo(self):
        h = date.today().replace(day=1)
        for km, l, val, cheio in [(10000, 50, 300, True), (10200, 20, 120, False), (10500, 30, 180, True)]:
            self.client.post("/logistica/abastecimentos/", {"veiculo": self.v.pk, "km": km, "litros": l, "valor": val, "data": h.isoformat(),
                                                            **({"tanque_cheio": "on"} if cheio else {})})
        ab = F.consumo(list(Abastecimento.objects.order_by("km")))
        self.assertEqual(ab[2].kml, D(10))      # 500 km ÷ 50 litros (20 + 30)
        self.v.refresh_from_db()
        self.assertEqual(self.v.km_atual, 10500)
        Manutencao.objects.create(veiculo=self.v, data=h, servico="Freio", valor=D(200))
        DocumentoVeiculo.objects.create(veiculo=self.v, tipo="ipva", vencimento=h, valor=D(100), pago_em=h)
        r = F.calcular_custos(h, h + timedelta(days=27))[0]
        self.assertEqual((r["km"], r["comb"], r["total"], r["por_km"]), (D(500), D(600), D(900), D("1.8")))
        self.assertContains(self.client.get(f"/logistica/custos/?de={h}&ate={h + timedelta(days=27)}"), "1,80")

    def test_plano_manutencao(self):
        self.client.post("/logistica/manutencoes/", {"acao": "plano", "veiculo": self.v.pk, "servico": "Óleo", "cada_km": "5000", "ultimo_km": "4000"})
        p = PlanoManutencao.objects.get()
        self.assertTrue(p.situacao()[0])
        from .problemas import REGRAS, Contexto
        regra = [x for x in REGRAS if x.id == "frota_manutencao"][0]
        self.assertIn("vencida", regra.fn(Contexto()).titulo)
        self.client.post("/logistica/manutencoes/", {"acao": "manutencao", "veiculo": self.v.pk, "plano": p.pk, "km": "10100", "valor": "350"})
        p.refresh_from_db()
        self.assertEqual(p.ultimo_km, 10100)
        self.assertIsNone(regra.fn(Contexto()))
        docs = [x for x in REGRAS if x.id == "frota_documentos"][0].fn(Contexto())
        self.assertIn("CNH", [i["o_que"] for i in docs.itens])

    def test_carga_com_pedido(self):
        p = PedidoVenda.objects.create(numero=1, cliente="MERCADO ALFA", cidade="Manaus", situacao="faturado")
        p.itens.create(produto="SACOLA", unidade="kg", quantidade=D(150), preco=D(10))
        self.assertContains(self.client.get("/logistica/cargas/"), "MERCADO ALFA")
        self.client.post("/logistica/cargas/", {"veiculo": self.v.pk, "pedido": [p.pk]})
        c = Carga.objects.get()
        e = c.entregas.get()
        self.assertEqual((c.motorista, e.peso_kg), (self.m, D(150)))
        self.assertNotContains(self.client.get("/logistica/cargas/"), "MERCADO ALFA</td>")  # já está em carga
        self.assertEqual(self.client.get(f"/logistica/cargas/{c.pk}/romaneio/").status_code, 200)
        # o motorista faz pelo app
        self.client.force_login(self.uz)
        tela = self.client.get("/motorista/")
        self.assertContains(tela, "k" * 32)
        self.client.post(f"/logistica/cargas/{c.pk}/", {"acao": "sair", "km": "10010", "voltar": "/motorista/"})
        PosicaoGps.objects.create(motorista=self.m, em=timezone.now(), lat=-3.1, lon=-60.0)
        self.client.post(f"/logistica/cargas/{c.pk}/", {"acao": "entregue", "entrega": e.pk, "recebedor": "Maria"})
        self.client.post(f"/logistica/cargas/{c.pk}/", {"acao": "finalizar", "km": "10060"})
        c.refresh_from_db()
        e.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual((c.situacao, c.km_rodado, e.recebedor, e.lat, p.situacao), ("finalizada", 50, "Maria", -3.1, "entregue"))
        # outro motorista não mexe na carga
        outro = User.objects.create_user("bia7", "", "x")
        self.client.force_login(outro)
        self.assertEqual(self.client.get(f"/logistica/cargas/{c.pk}/").status_code, 403)

    def test_telas(self):
        for u in ("/logistica/veiculos/", "/logistica/motoristas/", "/logistica/documentos/", "/logistica/manutencoes/", "/logistica/abastecimentos/",
                  "/logistica/custos/", "/logistica/mapa/", "/logistica/cargas/", "/motorista/", "/hoje/"):
            self.assertEqual(self.client.get(u).status_code, 200, u)
        PosicaoGps.objects.create(motorista=self.m, em=timezone.now(), lat=-3.1, lon=-60.0)
        self.assertContains(self.client.get(f"/logistica/mapa/?m={self.m.pk}"), "-3.1")
