"""OAuth 2.1 do conector MCP (o Claude entra no ERP com o login da própria pessoa).

Fluxo que o Claude (claude.ai, Desktop, celular, Claude Code) segue:
  1. POST /mcp sem token → 401 com WWW-Authenticate apontando para /.well-known/oauth-protected-resource/mcp
  2. lê /.well-known/oauth-authorization-server, registra-se em /oauth/register (DCR, cliente público)
  3. manda a pessoa para /oauth/authorize (login do ERP + tela "Permitir"), com PKCE S256
  4. troca o código em /oauth/token (form-urlencoded) e depois renova pelo refresh_token (que troca a cada uso)
Tokens guardados só como hash (sha256). Acesso vale 1 hora; renovação, 60 dias. Revogar: Sistema → Conector do Claude.
Redirecionamento aceito: o callback do Claude (claude.ai / claude.com) e loopback do Claude Code em qualquer porta.
"""
import base64
import hashlib
import hmac
import json
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from django.http import HttpResponseBadRequest, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import OAuthCliente, OAuthCodigo, OAuthToken

ESCOPO = "erp.leitura"
ACESSO = timedelta(hours=1)
RENOVA = timedelta(days=60)
CALLBACKS = ("https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback")


def h(t):
    return hashlib.sha256(t.encode()).hexdigest()


def base(request):
    return request.build_absolute_uri("/").rstrip("/")


def _cors(resp):
    resp["Access-Control-Allow-Origin"] = "*"
    resp["Access-Control-Allow-Headers"] = "authorization, content-type, mcp-protocol-version"
    return resp


# ------------------------------------------------------------ descoberta
def recurso(request, resto=""):
    b = base(request)
    return _cors(JsonResponse({"resource": b + "/mcp", "authorization_servers": [b], "scopes_supported": [ESCOPO],
                               "bearer_methods_supported": ["header"], "resource_name": "ERP Plasti Manaus"}))


def servidor(request):
    b = base(request)
    return _cors(JsonResponse({
        "issuer": b, "authorization_endpoint": b + "/oauth/authorize", "token_endpoint": b + "/oauth/token",
        "registration_endpoint": b + "/oauth/register", "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"], "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": [ESCOPO, "offline_access"]}))


def redirect_ok(uri, registrados=None):
    if not uri:
        return False
    p = urlsplit(uri)
    loop = p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1") and not p.query and not p.fragment
    if registrados is None:
        return uri in CALLBACKS or loop
    for r in registrados:
        if uri == r:
            return True
        q = urlsplit(r)
        if loop and q.scheme == "http" and q.hostname == p.hostname and q.path == p.path:   # Claude Code: porta qualquer
            return True
    return False


# ------------------------------------------------------------ registro (DCR)
@csrf_exempt
@require_POST
def registrar(request):
    try:
        d = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse({"error": "invalid_client_metadata"}, status=400)
    uris = d.get("redirect_uris") or []
    if not uris or not isinstance(uris, list) or len(uris) > 5 or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
        return JsonResponse({"error": "invalid_redirect_uri", "error_description": "Só o callback do Claude ou loopback."}, status=400)
    c = OAuthCliente.objects.create(client_id=secrets.token_urlsafe(24), nome=str(d.get("client_name") or "Claude")[:200], redirect_uris=uris)
    return _cors(JsonResponse({"client_id": c.client_id, "client_id_issued_at": int(c.criado.timestamp()), "client_name": c.nome,
                               "redirect_uris": uris, "token_endpoint_auth_method": "none",
                               "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}, status=201))


# ------------------------------------------------------------ autorização (login do ERP + permitir)
def autorizar(request):
    g = request.POST if request.method == "POST" else request.GET
    c = OAuthCliente.objects.filter(client_id=g.get("client_id", "")).first()
    uri = g.get("redirect_uri", "")
    if not c or not redirect_ok(uri, c.redirect_uris):
        return HttpResponseBadRequest("Cliente ou endereço de retorno inválido.")

    def volta(**kw):
        if g.get("state"):
            kw["state"] = g["state"]
        return HttpResponseRedirect(uri + ("&" if "?" in uri else "?") + urlencode(kw))
    if g.get("response_type") != "code":
        return volta(error="unsupported_response_type")
    if g.get("code_challenge_method") != "S256" or not (43 <= len(g.get("code_challenge", "")) <= 128):
        return volta(error="invalid_request", error_description="PKCE S256 obrigatório")
    if request.method == "POST":
        if request.POST.get("decisao") != "permitir":
            return volta(error="access_denied")
        cod = secrets.token_urlsafe(32)
        OAuthCodigo.objects.create(codigo_hash=h(cod), cliente=c, usuario=request.user, redirect_uri=uri, challenge=g["code_challenge"],
                                   expira=timezone.now() + timedelta(minutes=5))
        return volta(code=cod)
    from . import problemas as PB
    return render(request, "erp/oauth_permitir.html", dict(titulo="Conectar o Claude ao ERP", cliente=c, destino=urlsplit(uri).hostname,
                                                           loop=urlsplit(uri).hostname in ("localhost", "127.0.0.1"), campos=g.items(),
                                                           areas=PB.areas_do_usuario(request.user)))


# ------------------------------------------------------------ token
def _erro(e, desc="", status=400):
    return _cors(JsonResponse({"error": e, **({"error_description": desc} if desc else {})}, status=status))


def _emitir(cliente, usuario, anterior=None):
    acesso, renova = secrets.token_urlsafe(32), secrets.token_urlsafe(40)
    agora = timezone.now()
    if anterior:
        anterior.acesso_hash, anterior.refresh_hash = h(acesso), h(renova)
        anterior.acesso_expira, anterior.refresh_expira = agora + ACESSO, agora + RENOVA
        anterior.save()
    else:
        OAuthToken.objects.create(cliente=cliente, usuario=usuario, acesso_hash=h(acesso), refresh_hash=h(renova),
                                  acesso_expira=agora + ACESSO, refresh_expira=agora + RENOVA)
    r = JsonResponse({"access_token": acesso, "token_type": "Bearer", "expires_in": int(ACESSO.total_seconds()), "refresh_token": renova, "scope": ESCOPO})
    r["Cache-Control"] = "no-store"
    return _cors(r)


@csrf_exempt
@require_POST
def token(request):
    p = request.POST
    c = OAuthCliente.objects.filter(client_id=p.get("client_id", "")).first()
    if not c:
        return _erro("invalid_client", status=401)
    if p.get("grant_type") == "authorization_code":
        cod = OAuthCodigo.objects.filter(codigo_hash=h(p.get("code", "")), cliente=c).select_related("usuario").first()
        if not cod or cod.usado or cod.expira < timezone.now() or cod.redirect_uri != p.get("redirect_uri"):
            return _erro("invalid_grant")
        cod.usado = True
        cod.save(update_fields=["usado"])
        calc = base64.urlsafe_b64encode(hashlib.sha256(p.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
        if not hmac.compare_digest(calc, cod.challenge):
            return _erro("invalid_grant", "PKCE não confere")
        if not cod.usuario.is_active:
            return _erro("invalid_grant")
        return _emitir(c, cod.usuario)
    if p.get("grant_type") == "refresh_token":
        t = OAuthToken.objects.filter(refresh_hash=h(p.get("refresh_token", "")), cliente=c, revogado=False).select_related("usuario").first()
        if not t or t.refresh_expira < timezone.now() or not t.usuario.is_active:
            return _erro("invalid_grant")
        return _emitir(c, t.usuario, anterior=t)
    return _erro("unsupported_grant_type")


def usuario_do_token(request):
    a = request.headers.get("Authorization", "")
    if not a.startswith("Bearer "):
        return None
    t = OAuthToken.objects.filter(acesso_hash=h(a[7:].strip()), revogado=False).select_related("usuario").first()
    if not t or t.acesso_expira < timezone.now() or not t.usuario.is_active:
        return None
    OAuthToken.objects.filter(pk=t.pk).update(ultimo_uso=timezone.now(), usos=t.usos + 1)
    return t.usuario
