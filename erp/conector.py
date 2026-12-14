"""Sistema → Conector do Claude: como ligar o ERP ao Claude (claude.ai, app, Claude Code) e quem está conectado."""
import secrets
from datetime import timedelta

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from .mcp import FERRAMENTAS
from .models import OAuthCliente, OAuthToken
from .oauth import base, h

# Chave do painel (14/12): o painel alissonia.cloud consulta o conector sozinho (CFO e Empresas), sem login nem "Permitir".
# É um OAuthToken comum, do administrador que gerou, com validade longa: aparece em "Conexões ativas" e desliga no mesmo botão.
PAINEL = "Painel alissonia.cloud"


def gerar_chave_painel(usuario):
    """Desliga a chave anterior do painel e cria uma nova. Devolve a chave (só aparece uma vez)."""
    cli, _ = OAuthCliente.objects.get_or_create(nome=PAINEL, defaults=dict(client_id="painel-" + secrets.token_urlsafe(16), redirect_uris=[]))
    OAuthToken.objects.filter(cliente=cli, revogado=False).update(revogado=True)
    chave = "pm_painel_" + secrets.token_urlsafe(32)
    agora = timezone.now()
    OAuthToken.objects.create(cliente=cli, usuario=usuario, acesso_hash=h(chave), acesso_expira=agora + timedelta(days=3650),
                              refresh_hash=h(secrets.token_urlsafe(32)), refresh_expira=agora + timedelta(days=3650))
    return chave


def tela(request):
    qs = OAuthToken.objects.filter(revogado=False, refresh_expira__gt=timezone.now()).select_related("usuario", "cliente")
    if not request.user.is_staff:
        qs = qs.filter(usuario=request.user)
    chave = None
    if request.method == "POST" and request.POST.get("acao") == "painel":
        if not request.user.is_staff:
            messages.error(request, "Só o administrador gera a chave do painel.")
            return redirect("conector_claude")
        chave = gerar_chave_painel(request.user)
        qs = qs.all()
    elif request.method == "POST":
        t = qs.filter(pk=request.POST.get("pk")).first()
        if t:
            t.revogado = True
            t.save(update_fields=["revogado"])
            messages.success(request, f"Conexão de {t.usuario.get_full_name() or t.usuario.username} desligada. O Claude perde o acesso na hora.")
        return redirect("conector_claude")
    return render(request, "erp/conector_claude.html", dict(titulo="Conector do Claude", url=base(request) + "/mcp", conexoes=list(qs), chave_painel=chave,
                                                           ferramentas=[f["schema"] for f in FERRAMENTAS.values()]))
