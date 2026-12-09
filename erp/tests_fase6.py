import json
from datetime import datetime, time as dtime, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from . import whats as W
from . import zapi
from .models import (Orcamento, PerfilUsuario, Venda, WaAviso, WaCampanha, WaConfig, WaConversa, WaDestinatario, WaMensagem, WaSessao)

TOK = "t" * 32


def ts(dt):
    return int(dt.timestamp())


@mock.patch.dict("os.environ", {"WA_TOKEN": TOK})
class WhatsTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_superuser("adm6", "", "x")
        self.ana = User.objects.create_user("ana6", "", "x", first_name="Ana")
        PerfilUsuario.objects.create(usuario=self.ana, vendedor="Ana")
        WaConfig.objects.create(hora_ini=dtime(8), hora_fim=dtime(18))
        Orcamento.objects.create(numero=1, cliente="MERCADO ALFA", telefone="(92) 98888-7777")
        # segunda-feira às 9h
        self.seg = timezone.make_aware(datetime(2026, 12, 7, 9, 0))

    def _hook(self, dados, tok=TOK):
        return self.client.post("/whatsapp/hook/", json.dumps(dados), content_type="application/json", HTTP_X_TOKEN=tok)

    def test_minutos_uteis(self):
        sex17 = timezone.make_aware(datetime(2026, 12, 4, 17, 0))
        self.assertEqual(W.minutos_uteis(sex17, self.seg), 120)   # 1h na sexta + 1h na segunda
        self.assertEqual(W.minutos_uteis(self.seg, self.seg + timedelta(minutes=25)), 25)

    def test_hook_conversa_e_tempo_de_resposta(self):
        self.assertEqual(self._hook({}, tok="errado").status_code, 403)
        j = "559288887777@s.whatsapp.net"
        self._hook({"tipo": "status", "sessao": f"u{self.ana.pk}", "status": "conectado", "me": {"fone": "559290000000", "nome": "Ana"}})
        self.assertEqual(WaSessao.objects.get(usuario=self.ana).status, "conectado")
        self._hook({"tipo": "msgs", "sessao": f"u{self.ana.pk}", "msgs": [
            {"id": "A1", "jid": j, "fone": "559288887777", "from_me": False, "ts": ts(self.seg), "nome": "Seu Zé", "tipo": "texto", "texto": "Bom dia, tem sacola 30x40?"},
            {"id": "A2", "jid": j, "fone": "559288887777", "from_me": True, "ts": ts(self.seg + timedelta(minutes=12)), "tipo": "texto", "texto": "Tem sim!"},
            {"id": "A3", "jid": j, "fone": "559288887777", "from_me": False, "ts": ts(self.seg + timedelta(minutes=13)), "tipo": "texto", "texto": "Obrigado!"},
        ]})
        c = WaConversa.objects.get()
        self.assertEqual((c.cliente, c.nome, c.espera_desde), ("MERCADO ALFA", "Seu Zé", None))   # "obrigado" não abre espera
        self.assertEqual(WaMensagem.objects.get(msg_id="A2").tempo_resposta_min, 12)
        self._hook({"tipo": "msgs", "sessao": f"u{self.ana.pk}", "msgs": [{"id": "A1", "jid": j, "from_me": False, "ts": ts(self.seg), "texto": "repetida"}]})
        self.assertEqual(WaMensagem.objects.count(), 3)
        # mensagem nova sem resposta → parada no sino e na fila do Hoje
        WaMensagem.objects.all().delete()
        c.espera_desde = timezone.now() - timedelta(days=3)
        c.save()
        from .problemas import REGRAS, Contexto
        r = [x for x in REGRAS if x.id == "wa_conversas_paradas"][0].fn(Contexto(vendedor="Ana"))
        self.assertIn("esperando", r.titulo)
        self.assertIsNone([x for x in REGRAS if x.id == "wa_conversas_paradas"][0].fn(Contexto(vendedor="Bia")))

    def test_vendedor_ve_so_o_dele_e_responde(self):
        c = WaConversa.objects.create(dono=self.adm, jid="5592911112222@s.whatsapp.net", fone="5592911112222")
        self.client.force_login(self.ana)
        self.assertEqual(self.client.post(f"/vendas/whatsapp/conversa/{c.pk}/", {"acao": "arquivar"}).status_code, 403)
        mine = WaConversa.objects.create(dono=self.ana, jid="5592933334444@s.whatsapp.net", fone="5592933334444", espera_desde=timezone.now())
        resp = {"id": "S1", "jid": mine.jid, "from_me": True, "ts": ts(timezone.now()), "tipo": "texto", "texto": "Olá"}
        with mock.patch.object(W, "servico", return_value=resp) as sv:
            self.client.post(f"/vendas/whatsapp/conversa/{mine.pk}/", {"acao": "enviar", "texto": "Olá"})
        sv.assert_called_once()
        self.assertEqual(sv.call_args[0][1], f"/s/u{self.ana.pk}/enviar")
        mine.refresh_from_db()
        self.assertIsNone(mine.espera_desde)
        self.assertEqual(WaMensagem.objects.get(msg_id="S1").origem, "sistema")
        tela = self.client.get(f"/vendas/whatsapp/?c={mine.pk}")
        self.assertContains(tela, "Olá")
        self.assertNotContains(self.client.get(f"/vendas/whatsapp/?u={self.adm.pk}"), "5592911112222")  # vendedor não troca de dono

    def test_ia_orcamento(self):
        Venda.objects.create(data=timezone.localdate() - timedelta(days=10), cliente="MERCADO ALFA", produto="10 - SACOLA 30X40", total=D(500),
                             quantidade=D(50), valor_unitario=D(10), kg=D(50), vendedor="Ana")
        c = WaConversa.objects.create(dono=self.ana, jid="x@s.whatsapp.net", fone="559288887777", cliente="MERCADO ALFA")
        WaMensagem.objects.create(conversa=c, msg_id="1", texto="Quero 100 kg da sacola 30x40", em=timezone.now())
        self.client.force_login(self.ana)
        out = {"itens": [{"produto": "10 - SACOLA 30X40", "quantidade": 100, "unidade": "kg"}, {"produto": "INVENTADO", "quantidade": 1, "unidade": "un"}],
               "observacao": ""}
        with mock.patch("secretaria.ia.json_ia", return_value=out):
            r = self.client.post(f"/vendas/whatsapp/conversa/{c.pk}/orcamento/")
        o = Orcamento.objects.get(cliente="MERCADO ALFA", numero=2)
        self.assertRedirects(r, f"/vendas/orcamentos/{o.pk}/alterar/", fetch_redirect_response=False)
        self.assertEqual([(i.produto, i.preco) for i in o.itens.all()], [("10 - SACOLA 30X40", D(10))])
        self.assertEqual(o.vendedor, "Ana")

    def test_campanha(self):
        Venda.objects.create(data=timezone.localdate() - timedelta(days=90), cliente="MERCADO ALFA", produto="P", total=D(1), quantidade=D(1),
                             valor_unitario=D(1), kg=D(1), vendedor="Ana")
        Venda.objects.create(data=timezone.localdate() - timedelta(days=5), cliente="BETA", produto="P", total=D(1), quantidade=D(1),
                             valor_unitario=D(1), kg=D(1), vendedor="Ana")
        a = WaConversa.objects.create(dono=self.ana, jid="a@s.whatsapp.net", cliente="MERCADO ALFA", nome="josé silva")
        WaConversa.objects.create(dono=self.ana, jid="b@s.whatsapp.net", cliente="BETA")
        WaConversa.objects.create(dono=self.ana, jid="c@s.whatsapp.net", cliente="GAMA", sem_campanha=True)
        self.client.force_login(self.ana)
        self.client.post("/vendas/whatsapp/campanhas/", {"nome": "Volta", "texto": "Oi {nome}, novidades!", "dias": "45", "so_clientes": "1"})
        cp = WaCampanha.objects.get()
        self.assertEqual(cp.envios.count(), 1)
        self.client.post(f"/vendas/whatsapp/campanhas/{cp.pk}/", {"acao": "iniciar"})
        enviados = []

        def fake(metodo, caminho, dados=None, timeout=20):
            enviados.append(dados["texto"])
            return {"id": "C1", "jid": dados["para"], "from_me": True, "ts": ts(timezone.now()), "tipo": "texto", "texto": dados["texto"]}
        with mock.patch.object(W, "servico", side_effect=fake), \
             mock.patch("django.utils.timezone.localtime", return_value=self.seg + timedelta(hours=1)):
            self.assertEqual(W.rodar_campanhas(dormir=lambda s: None), 1)
        self.assertEqual(enviados, ["Oi José, novidades!"])
        cp.refresh_from_db()
        self.assertEqual(cp.situacao, "concluida")
        self.assertEqual(WaMensagem.objects.get(conversa=a).origem, "campanha")

    def test_zapi_resumo_e_criticos(self):
        WaDestinatario.objects.create(nome="Serra", fone="92999990000")
        cfg = WaConfig.atual()
        cfg.resumo_ligado = True
        cfg.save()
        chamadas = []
        with mock.patch.object(zapi, "configurada", return_value=True), \
             mock.patch.object(zapi, "enviar", side_effect=lambda f, t: chamadas.append((f, t))):
            r = zapi.rodar(self.seg.replace(hour=18, minute=5))
            self.assertIn("resumo para 1", r)
            self.assertIn("resumo de 07/12/2026", chamadas[0][1])
            self.assertNotIn("resumo", zapi.rodar(self.seg.replace(hour=18, minute=15)))  # uma vez por dia
        self.assertTrue(WaAviso.objects.get().ok)
        self.client.force_login(self.adm)
        self.assertEqual(self.client.get("/vendas/whatsapp/configuracao/").status_code, 200)
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get("/vendas/whatsapp/configuracao/").status_code, 403)

    def test_telas(self):
        self.client.force_login(self.adm)
        with mock.patch.object(W, "servico", side_effect=W.ErroWhats("O serviço do WhatsApp não está rodando no servidor.")):
            for u in ("/vendas/whatsapp/", "/vendas/whatsapp/conectar/", "/vendas/whatsapp/atendimento/", "/vendas/whatsapp/campanhas/"):
                self.assertEqual(self.client.get(u).status_code, 200, u)
            self.assertEqual(self.client.get("/vendas/whatsapp/conectar/estado/").json()["status"], "erro")


@mock.patch.dict("os.environ", {"WA_TOKEN": TOK})
class SoAdminVeTodos(TestCase):
    def test_gerente_de_vendas_ve_so_o_dele(self):
        from django.contrib.auth.models import Group
        ger = User.objects.create_user("ger6", "", "x")
        ger.groups.add(Group.objects.get_or_create(name="Vendas")[0])
        ana = User.objects.create_user("ana6b", "", "x")
        c = WaConversa.objects.create(dono=ana, jid="5592977776666@s.whatsapp.net", fone="5592977776666")
        self.client.force_login(ger)
        self.assertNotContains(self.client.get(f"/vendas/whatsapp/?u={ana.pk}&c={c.pk}"), "5592977776666")
        self.assertEqual(self.client.post(f"/vendas/whatsapp/conversa/{c.pk}/", {"acao": "arquivar"}).status_code, 403)
        self.assertNotContains(self.client.get("/vendas/whatsapp/atendimento/"), "ana6b")
        adm = User.objects.create_superuser("adm6b", "", "x")
        self.client.force_login(adm)
        self.assertContains(self.client.get(f"/vendas/whatsapp/?u={ana.pk}&c={c.pk}"), "5592977776666")
