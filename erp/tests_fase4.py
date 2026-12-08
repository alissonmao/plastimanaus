from datetime import date, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.test import TestCase

from . import orcamentos as O
from .models import Orcamento, PedidoVenda, PerfilUsuario, Venda


class OrcamentoTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_superuser("adm4", "", "x")
        self.client.force_login(self.adm)
        h = date.today()
        Venda.objects.create(data=h - timedelta(days=40), cliente="ALFA", produto="10 - SACOLA 30X40", linha="Sacola", total=D(1000),
                             quantidade=D(100), valor_unitario=D(10), kg=D(100), vendedor="Ana")
        Venda.objects.create(data=h - timedelta(days=5), cliente="BETA", produto="10 - SACOLA 30X40", linha="Sacola", total=D(1200),
                             quantidade=D(100), valor_unitario=D(12), kg=D(100), vendedor="Ana")

    def test_sugestao(self):
        s = O.sugestao("ALFA", "10 - SACOLA 30X40")
        self.assertEqual(s["preco"], D(10))
        self.assertIn("último preço", s["origem"])
        s = O.sugestao("NOVO CLIENTE", "10 - SACOLA 30X40")
        self.assertEqual(s["preco"], D(11))
        self.assertEqual(s["kg_un"], D(1))
        self.assertEqual(self.client.get("/vendas/orcamentos/sugestao/?cliente=ALFA&produto=10 - SACOLA 30X40").json()["preco"], "10.0000")

    def _criar(self, **extra):
        dados = {"cliente": "ALFA", "vendedor": "Ana", "produto": ["10 - SACOLA 30X40", ""], "unidade": ["kg", "kg"],
                 "quantidade": ["500", ""], "kg_unidade": ["1", ""], "preco": ["10,50", ""], "impostos": ["0", ""],
                 "preco_sugerido": ["10", ""], "origem": ["x", ""], "custo_unit": ["8", ""]}
        dados.update(extra)
        return self.client.post("/vendas/orcamentos/novo/", dados)

    def test_fluxo_completo(self):
        r = self._criar()
        o = Orcamento.objects.get()
        self.assertRedirects(r, f"/vendas/orcamentos/{o.pk}/")
        self.assertEqual(o.total, D("5250"))
        self.assertEqual(o.itens.get().margem.quantize(D("0.0001")), D("0.2381"))
        self.client.post(f"/vendas/orcamentos/{o.pk}/acao/", {"acao": "enviar", "meio": "WhatsApp"})
        o.refresh_from_db()
        self.assertEqual(o.situacao, "enviado")
        self.client.post(f"/vendas/orcamentos/{o.pk}/acao/", {"acao": "aprovar"})
        p = PedidoVenda.objects.get()
        self.assertEqual((p.cliente, p.total, p.orcamento_id), ("ALFA", D("5250"), o.pk))
        self.client.post(f"/vendas/pedidos/{p.pk}/acao/", {"situacao": "faturado", "nota_fiscal": "123"})
        p.refresh_from_db()
        self.assertEqual((p.situacao, p.nota_fiscal), ("faturado", "123"))
        for u in ["/vendas/orcamentos/", "/vendas/orcamentos/funil/", f"/vendas/orcamentos/{o.pk}/documento/", "/vendas/pedidos/",
                  f"/vendas/pedidos/{p.pk}/", f"/vendas/pedidos/{p.pk}/documento/", f"/vendas/orcamentos/novo/?duplicar={o.pk}", "/hoje/"]:
            self.assertEqual(self.client.get(u).status_code, 200, u)
        self.assertIn("spreadsheetml", self.client.get("/vendas/orcamentos/?exportar=1")["Content-Type"])

    def test_sem_item_nao_salva_e_vendedor_ve_so_o_dele(self):
        self._criar(quantidade=["", ""])
        self.assertEqual(Orcamento.objects.count(), 0)
        self._criar()
        o = Orcamento.objects.get()
        u = User.objects.create_user("bia", password="x")
        PerfilUsuario.objects.create(usuario=u, vendedor="Bia")
        self.client.force_login(u)
        self.assertEqual(self.client.get(f"/vendas/orcamentos/{o.pk}/").status_code, 403)
        self.assertNotContains(self.client.get("/vendas/orcamentos/?de=2000-01-01&ate=2100-01-01"), "ALFA")
