"""Sistema → Conector do Claude: como ligar o ERP ao Claude (claude.ai, app, Claude Code) e quem está conectado."""
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from .mcp import FERRAMENTAS
from .models import OAuthToken
from .oauth import base


def tela(request):
    qs = OAuthToken.objects.filter(revogado=False, refresh_expira__gt=timezone.now()).select_related("usuario", "cliente")
    if not request.user.is_staff:
        qs = qs.filter(usuario=request.user)
    if request.method == "POST":
        t = qs.filter(pk=request.POST.get("pk")).first()
        if t:
            t.revogado = True
            t.save(update_fields=["revogado"])
            messages.success(request, f"Conexão de {t.usuario.get_full_name() or t.usuario.username} desligada. O Claude perde o acesso na hora.")
        return redirect("conector_claude")
    return render(request, "erp/conector_claude.html", dict(titulo="Conector do Claude", url=base(request) + "/mcp", conexoes=list(qs),
                                                           ferramentas=[f["schema"] for f in FERRAMENTAS.values()]))
