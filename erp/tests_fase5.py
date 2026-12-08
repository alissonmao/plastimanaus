from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from . import almoxarifado as A
from . import compras as C
from .models import (Cotacao, CotacaoLeitura, CotacaoPreco, Fornecedor, ItemEstoque, MovimentoAlmox, PedidoCompra, ReservaAlmox,
                     Solicitacao)


class ComprasTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_superuser("adm5", "", "x")
        self.op = User.objects.create_user("op5", "", "x")
        self.luva = ItemEstoque.objects.create(descricao="LUVA NITRILICA", unidade="par", estoque_minimo=D(10), retirada_direta=True)
        self.rol = ItemEstoque.objects.create(descricao="ROLAMENTO 6205", unidade="un")
        A.entrada(self.luva, D(20), self.adm, D(2))
        self.f1 = Fornecedor.objects.create(nome="FORN A", telefone="(92) 99999-0000", email="a@x.com")
        self.f2 = Fornecedor.objects.create(nome="FORN B")

    def test_custo_medio_e_saldo(self):
        A.entrada(self.luva, D(20), self.adm, D(4))
        self.luva.refresh_from_db()
        self.assertEqual(self.luva.custo_medio, D(3))
        self.assertEqual(A.disponivel(self.luva.pk), D(40))

    def test_retirada_direta(self):
        self.client.force_login(self.op)
        self.client.post("/compras/solicitacoes/nova/", {"descricao": ["LUVA NITRILICA"], "quantidade": ["5"], "unidade": ["par"]})
        s = Solicitacao.objects.get()
        self.assertEqual(s.situacao, "retirada")
        self.assertEqual(A.disponivel(self.luva.pk), D(15))
        self.client.force_login(self.adm)
        self.client.post(f"/almoxarifado/entregas/{s.pk}/")
        s.refresh_from_db()
        self.assertEqual(s.situacao, "entregue")
        self.assertEqual(A.saldos([self.luva.pk])[self.luva.pk][0], D(15))
        self.client.force_login(self.op)
        self.client.post(f"/compras/solicitacoes/{s.pk}/acao/", {"acao": "confirmar"})
        s.refresh_from_db()
        self.assertEqual(s.situacao, "confirmada")

    def test_fluxo_completo(self):
        self.client.force_login(self.op)
        self.client.post("/compras/solicitacoes/nova/", {"descricao": ["ROLAMENTO 6205", "CONSERTO DO AR"], "quantidade": ["4", "1"],
                                                          "unidade": ["un", "un"], "servico": ["1"]})
        s = Solicitacao.objects.get()
        self.assertEqual(s.situacao, "aberta")
        self.client.force_login(self.adm)
        r = self.client.post("/compras/solicitacoes/cotar/", {"sol": [s.pk]})
        cot = Cotacao.objects.get()
        self.assertRedirects(r, f"/compras/cotacoes/{cot.pk}/")
        for f in (self.f1, self.f2):
            self.client.post(f"/compras/cotacoes/{cot.pk}/", {"acao": "fornecedor", "fornecedor": f.pk})
        rol, ar = list(cot.itens.order_by("id"))
        self.client.post(f"/compras/cotacoes/{cot.pk}/", {"acao": "precos", f"p_{rol.pk}_{self.f1.pk}": "50", f"p_{rol.pk}_{self.f2.pk}": "45,5",
                                                          f"p_{ar.pk}_{self.f1.pk}": "300", "z_" + str(self.f1.pk): "5"})
        self.assertEqual(CotacaoPreco.objects.count(), 3)
        tela = self.client.get(f"/compras/cotacoes/{cot.pk}/")
        self.assertContains(tela, "wa.me/5592999990000")
        self.client.post(f"/compras/cotacoes/{cot.pk}/", {"acao": "aprovacao"})
        cot.refresh_from_db()
        self.assertEqual(cot.situacao, "aprovacao")
        rol.refresh_from_db()
        self.assertEqual(rol.escolhido, self.f2)   # menor preço marcado
        # só administrador aprova
        self.client.force_login(self.op)
        self.assertEqual(self.client.get("/compras/aprovacao/").status_code, 403)
        self.client.force_login(self.adm)
        self.assertContains(self.client.get("/compras/aprovacao/"), "FORN B")
        self.client.post(f"/compras/aprovacao/{cot.pk}/", {"acao": "aprovar"})
        self.assertEqual(PedidoCompra.objects.count(), 2)
        s.refresh_from_db()
        self.assertEqual(s.situacao, "comprada")
        pc = PedidoCompra.objects.get(fornecedor=self.f2)
        self.assertEqual(pc.total, D("182"))
        self.assertEqual(self.client.get(f"/compras/pedidos/{pc.pk}/documento/").status_code, 200)
        it = pc.itens.get()
        self.client.post(f"/compras/pedidos/{pc.pk}/", {"acao": "receber", f"r_{it.pk}": "4", "nota_fiscal": "123"})
        pc.refresh_from_db()
        self.assertEqual(pc.situacao, "recebido")
        self.rol.refresh_from_db()
        self.assertEqual(self.rol.custo_medio, D("45.5"))
        self.assertEqual(A.disponivel(self.rol.pk), D(0))   # chegou e ficou reservado para quem pediu
        self.assertTrue(ReservaAlmox.objects.filter(solicitacao=s, aberta=True).exists())
        s.refresh_from_db()
        self.assertEqual(s.situacao, "retirada")

    def test_entrada_sem_pedido_exige_motivo_e_saida_limita(self):
        self.client.force_login(self.adm)
        self.client.post("/almoxarifado/movimentar/", {"tipo": "entrada", "item": self.rol.pk, "quantidade": "2"})
        self.assertFalse(MovimentoAlmox.objects.filter(item=self.rol).exists())
        self.client.post("/almoxarifado/movimentar/", {"tipo": "entrada", "item": self.rol.pk, "quantidade": "2", "motivo": "Doação"})
        self.assertTrue(MovimentoAlmox.objects.get(item=self.rol).sem_pedido)
        self.client.post("/almoxarifado/movimentar/", {"tipo": "saida", "item": self.rol.pk, "quantidade": "5"})
        self.assertEqual(A.disponivel(self.rol.pk), D(2))
        self.client.post("/almoxarifado/inventario/", {f"c{self.rol.pk}": "1"})
        self.assertEqual(A.disponivel(self.rol.pk), D(1))

    def test_leitura_ia(self):
        cot = Cotacao.objects.create(numero=1, criada_por=self.adm)
        it = cot.itens.create(descricao="ROLAMENTO 6205", unidade="un", quantidade=D(4), item=self.rol)
        resp = mock.Mock(content=[mock.Mock(type="text", text='{"linhas":[{"descricao":"Rol. 6205 ZZ","preco_unitario":39.9,"item_id":%d}],'
                                                                 '"prazo_dias":7,"condicao":"28 dias"}' % it.pk)])
        cli = mock.Mock()
        cli.beta.messages.create.return_value = resp
        self.client.force_login(self.adm)
        with mock.patch("secretaria.ia.disponivel", return_value=True), mock.patch("secretaria.ia.cliente_ia", return_value=cli):
            from django.core.files.uploadedfile import SimpleUploadedFile
            self.client.post(f"/compras/cotacoes/{cot.pk}/ler/", {"fornecedor": self.f1.pk, "arquivo": SimpleUploadedFile("r.txt", b"Rol 6205 39,90")})
        le = CotacaoLeitura.objects.get()
        self.assertEqual(le.status, "lido")
        self.assertContains(self.client.get(f"/compras/cotacoes/leitura/{le.pk}/"), "Rol. 6205 ZZ")
        self.client.post(f"/compras/cotacoes/leitura/{le.pk}/", {"item_0": it.pk, "preco_0": "39,90", "prazo": "7"})
        p = CotacaoPreco.objects.get()
        self.assertEqual((p.preco, p.prazo_dias, p.origem), (D("39.9"), 7, "ia"))

    def test_telas_e_sino(self):
        self.client.force_login(self.adm)
        for u in ("/compras/solicitacoes/", "/compras/cotacoes/", "/compras/pedidos/", "/compras/fornecedores/", "/almoxarifado/",
                  "/almoxarifado/entregas/", "/almoxarifado/movimentos/", "/almoxarifado/inventario/", "/almoxarifado/item/novo/", "/hoje/"):
            self.assertEqual(self.client.get(u).status_code, 200, u)
        MovimentoAlmox.objects.create(item=self.luva, tipo="saida", quantidade=D(-15))
        from .problemas import REGRAS, Contexto
        ctx = Contexto()
        r = [x for x in REGRAS if x.id == "almox_abaixo_minimo"][0].fn(ctx)
        self.assertIn("abaixo", r.titulo)
