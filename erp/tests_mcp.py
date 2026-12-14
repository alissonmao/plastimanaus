import base64
import hashlib
import json
import secrets
from datetime import date, timedelta
from decimal import Decimal as D
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import Group, User
from django.test import TestCase

from . import mcp
from .models import FluxoCaixa, OAuthToken, Venda

CB = "https://claude.ai/api/mcp/auth_callback"


class ConectorTest(TestCase):
    def setUp(self):
        self.adm = User.objects.create_superuser("admm", "", "x")
        self.ven = User.objects.create_user("venm", "", "x")
        self.ven.groups.add(Group.objects.get_or_create(name="Vendas")[0])
        h = date.today()
        FluxoCaixa.objects.create(fornecedor="RESINAS SA", valor_conta=D("-1000"), data_vencimento=h, categoria="Matéria-prima", grupo="C", situacao="A vencer",
                                  tipo="x", data_emissao=h, origem="omie", omie_codigo=1)
        Venda.objects.create(data=h, cliente="MERCADO ALFA", produto="SACOLA", linha="Sacolas", total=D(500), kg=D(50), vendedor="Ana")

    def _conectar(self, user):
        c = self.client
        r = c.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}), content_type="application/json")
        self.assertEqual(r.status_code, 401)
        self.assertIn('resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"', r["WWW-Authenticate"])
        pr = c.get("/.well-known/oauth-protected-resource/mcp").json()
        self.assertEqual(pr["resource"], "http://testserver/mcp")
        asm = c.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(c.post("/oauth/register", json.dumps({"redirect_uris": ["https://evil.example/cb"]}), content_type="application/json").status_code, 400)
        reg = c.post("/oauth/register", json.dumps({"redirect_uris": [CB], "client_name": "Claude"}), content_type="application/json").json()
        ver = secrets.token_urlsafe(48)
        ch = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).rstrip(b"=").decode()
        q = dict(response_type="code", client_id=reg["client_id"], redirect_uri=CB, code_challenge=ch, code_challenge_method="S256", state="xyz")
        r = c.get("/oauth/authorize", q)
        self.assertEqual(r.status_code, 302)
        self.assertIn("next=/oauth/authorize%3F", r["Location"])          # login preserva o pedido inteiro
        c.force_login(user)
        self.assertContains(c.get("/oauth/authorize", q), "Permitir")
        r = c.post("/oauth/authorize", {**q, "decisao": "permitir"})
        loc = urlsplit(r["Location"])
        self.assertEqual(f"{loc.scheme}://{loc.netloc}{loc.path}", CB)
        cod = parse_qs(loc.query)
        self.assertEqual(cod["state"], ["xyz"])
        c.logout()
        ruim = c.post("/oauth/token", {"grant_type": "authorization_code", "code": cod["code"][0], "redirect_uri": CB, "client_id": reg["client_id"],
                                       "code_verifier": "errado" * 8})
        self.assertEqual(ruim.json()["error"], "invalid_grant")
        # o código vale uma vez só: depois da tentativa errada, refaz o pedido
        c.force_login(user)
        cod = parse_qs(urlsplit(c.post("/oauth/authorize", {**q, "decisao": "permitir"})["Location"]).query)["code"][0]
        c.logout()
        tok = c.post("/oauth/token", {"grant_type": "authorization_code", "code": cod, "redirect_uri": CB, "client_id": reg["client_id"], "code_verifier": ver}).json()
        self.assertEqual(tok["token_type"], "Bearer")
        novo = c.post("/oauth/token", {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": reg["client_id"]}).json()
        self.assertNotEqual(novo["refresh_token"], tok["refresh_token"])
        self.assertEqual(c.post("/oauth/token", {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": reg["client_id"]}).json()["error"], "invalid_grant")
        return novo["access_token"]

    def _rpc(self, tok, method, params=None, id_=1):
        r = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}), content_type="application/json",
                             HTTP_AUTHORIZATION=f"Bearer {tok}")
        return r.json()

    def test_fluxo_completo_e_ferramentas(self):
        tok = self._conectar(self.adm)
        ini = self._rpc(tok, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t"}})
        self.assertEqual(ini["result"]["protocolVersion"], "2025-06-18")
        r = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(r.status_code, 202)
        nomes = {t["name"] for t in self._rpc(tok, "tools/list")["result"]["tools"]}
        self.assertEqual(nomes, set(mcp.FERRAMENTAS))
        args = {"contas": {"tipo": "pagar"}, "compras": {"o_que": "solicitacoes"}, "frota": {"o_que": "custos"}}
        for n in nomes:   # toda ferramenta roda sem erro
            out = self._rpc(tok, "tools/call", {"name": n, "arguments": args.get(n, {})})["result"]
            self.assertFalse(out["isError"], (n, out))
        out = json.loads(self._rpc(tok, "tools/call", {"name": "contas", "arguments": {"tipo": "pagar", "situacao": "abertas"}})["result"]["content"][0]["text"])
        self.assertEqual((out["quantidade"], out["total"], out["titulos"][0]["nome"]), (1, 1000.0, "RESINAS SA"))
        for n, a in (("contas", {"tipo": "pagar", "situacao": "pagas"}), ("contas", {"tipo": "receber", "situacao": "atrasadas"}),
                     ("compras", {"o_que": "cotacoes"}), ("compras", {"o_que": "pedidos"}), ("frota", {"o_que": "cargas"}), ("frota", {"o_que": "vencimentos"}),
                     ("faturamento", {"agrupar": "mes"}), ("producao", {"agrupar": "setor"}), ("fluxo_de_caixa", {"agrupar": "mes"})):
            self.assertFalse(self._rpc(tok, "tools/call", {"name": n, "arguments": a})["result"]["isError"], (n, a))
        self.assertTrue(self._rpc(tok, "tools/call", {"name": "contas", "arguments": {"tipo": "pagar", "de": "31/12"}})["result"]["isError"])
        # revogar na tela corta o acesso
        self.client.force_login(self.adm)
        self.assertContains(self.client.get("/sistema/conector-claude/"), "http://testserver/mcp")
        self.client.post("/sistema/conector-claude/", {"pk": OAuthToken.objects.get().pk})
        self.client.logout()
        r = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}), content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(r.status_code, 401)

    def test_permissoes_do_usuario(self):
        from .models import PerfilUsuario
        PerfilUsuario.objects.create(usuario=self.ven, vendedor="Bia")
        tok = self._conectar(self.ven)
        nomes = {t["name"] for t in self._rpc(tok, "tools/list")["result"]["tools"]}
        self.assertIn("faturamento", nomes)
        self.assertNotIn("contas", nomes)
        r = self._rpc(tok, "tools/call", {"name": "contas", "arguments": {"tipo": "pagar"}})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("não tem acesso", r["content"][0]["text"])
        fat = json.loads(self._rpc(tok, "tools/call", {"name": "faturamento", "arguments": {}})["result"]["content"][0]["text"])
        self.assertEqual(fat["total"], 0)      # vendedora Bia não vê a venda da Ana


class ChavePainelTest(TestCase):
    """Chave do painel alissonia.cloud (14/12): só o admin gera; entra no /mcp sem OAuth; gerar de novo desliga a anterior."""

    def setUp(self):
        self.adm = User.objects.create_superuser("admp", "", "x")
        self.ven = User.objects.create_user("venp", "", "x")

    def _rpc(self, chave, metodo, params=None):
        return self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": metodo, "params": params or {}}),
                                content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {chave}")

    def _gerar(self):
        r = self.client.post("/sistema/conector-claude/", {"acao": "painel"})
        self.assertEqual(r.status_code, 200)
        return r.context["chave_painel"]

    def test_chave_do_painel(self):
        self.client.force_login(self.ven)
        self.client.post("/sistema/conector-claude/", {"acao": "painel"})
        self.assertFalse(OAuthToken.objects.exists())
        self.client.force_login(self.adm)
        k1 = self._gerar()
        self.assertTrue(k1.startswith("pm_painel_"))
        self.assertEqual(self._rpc(k1, "tools/list").status_code, 200)
        out = self._rpc(k1, "tools/call", {"name": "contas", "arguments": {"tipo": "pagar"}}).json()["result"]
        self.assertFalse(out["isError"])
        k2 = self._gerar()
        self.assertEqual(self._rpc(k1, "tools/list").status_code, 401)
        self.assertEqual(self._rpc(k2, "tools/list").status_code, 200)
        t = OAuthToken.objects.get(revogado=False)
        self.assertEqual(t.cliente.nome, "Painel alissonia.cloud")
        self.client.post("/sistema/conector-claude/", {"pk": t.pk})   # Desconectar
        self.assertEqual(self._rpc(k2, "tools/list").status_code, 401)
