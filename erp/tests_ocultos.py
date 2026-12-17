"""Clientes ocultos (erp/ocultos.py): Todas · 01 · 02, só o administrador troca, e as gravações enxergam tudo."""
import datetime as dt
from datetime import date
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.test import TestCase

from . import ocultos as O
from .models import (Apontamento, Cliente, ClienteOculto, Familia, FluxoCaixa, Maquina, OrdemProducao, Orcamento, Setor,
                     Turno, Venda)

HOJE = date.today()


def venda(cli, doc, total):
    return Venda.objects.create(data=HOJE, cliente=cli, cnpj_cpf=doc, produto="1 - P", linha="Sacola", total=D(total),
                                tipo_documento="Nota Fiscal", nota_fiscal=str(total))


class ClientesOcultosTest(TestCase):
    def setUp(self):
        venda("SEGREDO LTDA", "11.111.111/0001-11", 100)
        venda("SEGREDO", "11.111.111/0001-11", 200)            # outra grafia, mesmo CNPJ
        venda("ABERTO SA", "22.222.222/0001-22", 300)
        FluxoCaixa.objects.create(fornecedor="SEGREDO COMERCIO", cnpj_cpf="11.111.111/0001-11", categoria="Venda", data_emissao=HOJE,
                                  grupo="Receitas", situacao="A vencer", tipo="Receber", valor_conta=D(500))
        FluxoCaixa.objects.create(fornecedor="ABERTO SA", cnpj_cpf="22.222.222/0001-22", categoria="Venda", data_emissao=HOJE,
                                  grupo="Receitas", situacao="A vencer", tipo="Receber", valor_conta=D(700))
        self.adm = User.objects.create_user("adm", "", "x", is_staff=True)
        self.op = User.objects.create_user("op", "", "x")
        self.op.groups.add(Group.objects.get_or_create(name="Vendas")[0], Group.objects.get_or_create(name="Financeiro")[0])

    def _marcar(self, nome="SEGREDO LTDA"):
        self.client.force_login(self.adm)
        self.client.post("/sistema/clientes-ocultos/acao/", {"acao": "ocultar", "nome": [nome]})

    def _clientes(self, modo):
        tok = O.definir(modo)
        try:
            return set(Venda.objects.values_list("cliente", flat=True)), set(FluxoCaixa.objects.values_list("fornecedor", flat=True))
        finally:
            O.resetar(tok)

    def test_marcar_pega_grafias_e_cnpj(self):
        self._marcar()
        c = ClienteOculto.objects.get()
        self.assertEqual(set(c.nomes), {"SEGREDO LTDA", "SEGREDO", "SEGREDO COMERCIO"})
        self.assertIn("11111111000111", c.docs)
        self.assertIn("11.111.111/0001-11", c.docs)

    def test_modos(self):
        self._marcar()
        self.assertEqual(self._clientes(O.SEM), ({"ABERTO SA"}, {"ABERTO SA"}))
        self.assertEqual(self._clientes(O.SO), ({"SEGREDO LTDA", "SEGREDO"}, {"SEGREDO COMERCIO"}))
        self.assertEqual(len(self._clientes(O.TODAS)[0]), 3)
        self.assertEqual(len(self._clientes(None)[0]), 3)        # sincronização / rotinas: sem filtro

    def test_tela_usuario_comum_fica_na_01_e_nao_troca(self):
        self._marcar()
        self.client.force_login(self.op)
        html = self.client.get("/faturamento/notas/").content.decode()
        self.assertIn("ABERTO SA", html)
        self.assertNotIn("SEGREDO", html)
        self.assertNotIn("cli-sel", html)                          # não vê o seletor
        self.assertEqual(self.client.get("/sistema/clientes-ocultos/escolher/?f=todas").status_code, 403)
        self.assertNotIn("SEGREDO", self.client.get("/faturamento/notas/").content.decode())

    def test_administrador_troca(self):
        self._marcar()
        html = self.client.get("/faturamento/notas/").content.decode()
        self.assertIn("cli-sel", html)                             # seletor aparece
        self.assertNotIn("SEGREDO", html)                          # padrão: 01
        self.client.get("/sistema/clientes-ocultos/escolher/?f=so&next=/faturamento/notas/")
        html = self.client.get("/faturamento/notas/").content.decode()
        self.assertIn("SEGREDO", html)
        self.assertNotIn("ABERTO SA", html)
        self.client.get("/sistema/clientes-ocultos/escolher/?f=todas")
        html = self.client.get("/faturamento/notas/").content.decode()
        self.assertIn("SEGREDO", html)
        self.assertIn("ABERTO SA", html)

    def test_sem_marcados_nao_mostra_seletor(self):
        self.client.force_login(self.adm)
        self.assertNotIn("cli-sel", self.client.get("/faturamento/notas/").content.decode())

    def test_tirar_da_lista(self):
        self._marcar()
        self.client.post("/sistema/clientes-ocultos/acao/", {"acao": "mostrar", "id": ClienteOculto.objects.get().pk})
        self.assertFalse(ClienteOculto.objects.exists())
        self.assertIn("SEGREDO", self.client.get("/faturamento/notas/").content.decode())

    def test_busca(self):
        self.client.force_login(self.adm)
        html = self.client.get("/sistema/clientes-ocultos/?q=segr").content.decode()
        self.assertIn("SEGREDO LTDA", html)
        self.assertNotIn("ABERTO SA", html)

    def test_so_administrador_abre_a_configuracao(self):
        self.client.force_login(self.op)
        self.assertEqual(self.client.get("/sistema/clientes-ocultos/").status_code, 403)

    def test_orcamento_e_producao(self):
        cli = Cliente.objects.create(nome="SEGREDO LTDA")
        OrdemProducao.objects.create(numero="OP9", cliente=cli)
        s = Setor.objects.create(nome="Extrusão", processo="extrusao")
        t = Turno.objects.create(codigo="1T", processo="extrusao", hora_inicio=dt.time(6), hora_fim=dt.time(14))
        m = Maquina.objects.create(codigo="E1", descricao="E1", familia=Familia.objects.create(nome="FE", setor=s))
        Apontamento.objects.create(data=HOJE, turno=t, maquina=m, ok_kg=D(10), op="OP9")
        Apontamento.objects.create(data=HOJE, turno=t, maquina=m, ok_kg=D(20), op="OP1")
        Orcamento.objects.create(numero=1, cliente="SEGREDO", cnpj_cpf="11.111.111/0001-11")
        self._marcar()
        tok = O.definir(O.SEM)
        try:
            self.assertFalse(Orcamento.objects.exists())
            # produção mostra tudo
            self.assertEqual(sorted(Apontamento.objects.values_list("op", flat=True)), ["OP1", "OP9"])
            self.assertTrue(OrdemProducao.objects.exists())
            self.assertTrue(Cliente.objects.exists())
        finally:
            O.resetar(tok)
