"""Sistema → Clientes ocultos (só administrador) e o seletor Todas · 01 · 02."""
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import ocultos as O
from .models import ClienteOculto


def _so_admin(request):
    if not request.user.is_staff:
        raise PermissionDenied


def escolher(request):
    """?f=todas|sem|so (Todas · 01 · 02). Só o administrador troca; os demais ficam sempre em 01."""
    _so_admin(request)
    f = request.GET.get("f", O.SEM)
    request.session[O.SESSAO] = f if f in O.MODOS else O.SEM
    volta = request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(volta, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        volta = "/"
    return redirect(volta)


def tela(request):
    _so_admin(request)
    busca = request.GET.get("q", "").strip()
    marcados = list(ClienteOculto.objects.all())
    ja = {n for c in marcados for n in (c.nomes or [])}
    achados = [dict(r, marcado=r["nome"] in ja) for r in O.buscar(busca)] if busca else []
    return render(request, "erp/clientes_ocultos.html", dict(titulo="Clientes ocultos", marcados=marcados, busca=busca,
                                                             achados=achados))


@require_POST
def acao(request):
    _so_admin(request)
    a = request.POST.get("acao")
    if a == "ocultar":
        nomes = [n.strip() for n in request.POST.getlist("nome") if n.strip()]
        for nome in nomes:
            todos, docs = O.expandir(nome)
            c, novo = ClienteOculto.objects.get_or_create(nome=nome[:300], defaults=dict(criado_por=request.user))
            c.nomes, c.docs = todos, docs
            c.save()
        if nomes:
            messages.success(request, f"{len(nomes)} cliente(s) marcado(s): somem das telas na opção 01 e aparecem sozinhos na 02.")
        else:
            messages.error(request, "Marque pelo menos um cliente.")
    elif a == "mostrar":
        n, _ = ClienteOculto.objects.filter(pk=request.POST.get("id")).delete()
        if n:
            messages.success(request, "Cliente voltou a aparecer em todas as opções.")
    elif a == "atualizar":
        for c in ClienteOculto.objects.all():   # pega grafias e CNPJs novos que chegaram do Omie
            c.nomes, c.docs = O.expandir(c.nome)
            c.save()
        messages.success(request, "Nomes e CNPJs dos clientes marcados atualizados.")
    O.limpar()
    volta = request.POST.get("q", "")
    return redirect(reverse("clientes_ocultos") + ("?" + urlencode({"q": volta}) if volta else ""))
