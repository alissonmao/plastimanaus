"""Tela Problemas para resolver (só lê os dados; dispensar apenas esconde por um tempo)."""
import sys
import threading
import time
from datetime import timedelta

from django.contrib import messages
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import problemas as PB
from .models import DispensaProblema

CACHE_SEG = 300


def _chave(user):
    from .empresas import sufixo
    return f"problemas-criticos-{user.pk}{sufixo()}"


def _versao():
    """Muda quando alguém dispensa ou devolve um problema (as dispensas valem para todos)."""
    return cache.get("problemas-versao") or 0


def _invalidar():
    cache.set("problemas-versao", time.time(), None)


def _chave_res(user):
    from .empresas import sufixo
    return f"problemas-res-{user.pk}-{_versao()}{sufixo()}"


def _recalcular(user):
    res, disp = PB.conferir(user)
    agora = time.time()
    try:
        cache.set(_chave_res(user), (res, disp, agora), 24 * 3600)
    except Exception:  # resultado que não dá para guardar: segue sem cache
        pass
    n = sum(1 for r in res if r.regra.gravidade == PB.CRITICO)
    cache.set(_chave(user), (n, agora), 24 * 3600)
    return n


def resultados(user, forcar=False):
    """Resultados da última conferência (até 5 min); mais velhos são devolvidos na hora e recalculados em segundo plano."""
    v = None if forcar else cache.get(_chave_res(user))
    if not v:
        _recalcular(user)
        v = cache.get(_chave_res(user))
        if not v:
            res, disp = PB.conferir(user)
            return res, disp, time.time()
    elif time.time() - v[2] > CACHE_SEG:
        _recalcular_fundo(user)
    return v


def _recalcular_fundo(user):
    """Recalcula fora da requisição: a página não espera as regras rodarem."""
    if "test" in sys.argv:  # nos testes, calcula na hora
        _recalcular(user)
        return
    if not cache.add(f"{_chave(user)}-rodando", 1, 120):
        return  # outro processo já está recalculando

    def rodar():
        from django.db import connection
        try:
            _recalcular(user)
        except Exception:
            pass
        finally:
            cache.delete(f"{_chave(user)}-rodando")
            connection.close()
    import contextvars
    threading.Thread(target=contextvars.copy_context().run, args=(rodar,), daemon=True).start()  # leva junto o filtro de empresa


def criticos(user):
    """Contagem de críticos para o menu. Devolve o último valor na hora e, se tiver mais de 5 minutos, recalcula em segundo plano."""
    v = cache.get(_chave(user))
    if not isinstance(v, tuple):
        if "test" in sys.argv:  # nos testes (sem cache), calcula na hora
            return _recalcular(user)
        _recalcular_fundo(user)
        return None  # primeira vez: o sino aparece sem número até o cálculo terminar
    n, quando = v
    if time.time() - quando > CACHE_SEG:
        _recalcular_fundo(user)
    return n


def _link(rg):
    if not rg.link:
        return ""
    rota, _, arg = rg.link.partition(":")
    try:
        return reverse(rota, args=[arg] if arg else [])
    except NoReverseMatch:
        return ""


def tela(request):
    res, disp, quando = resultados(request.user, forcar=bool(request.GET.get("agora")))
    areas_user = PB.areas_do_usuario(request.user)
    area = request.GET.get("area", "")
    com_regra = {rg.area for rg in PB.REGRAS}
    por_area = {a: sum(1 for r in res if r.regra.area == a) for a in PB.AREAS if a in areas_user and a in com_regra}
    ver_disp = request.GET.get("ver") == "dispensados"
    lista = disp if ver_disp else [r for r in res if not area or r.regra.area == area]
    for r in lista:
        r.grav_rotulo, r.grav_prazo = PB.GRAVIDADES[r.regra.gravidade]
        r.url = _link(r.regra)
        r.itens_vis = r.itens[:300]
    cont = {g: sum(1 for r in res if r.regra.gravidade == g) for g in PB.GRAVIDADES}
    return render(request, "erp/problemas.html", dict(
        tempos=sorted(PB.ULTIMOS_TEMPOS.items(), key=lambda x: -x[1]) if request.user.is_staff else [],
        titulo="Problemas para resolver", lista=lista, cont=cont, n_disp=len(disp), por_area=por_area, area=area,
        ver_disp=ver_disp, total=len(res), conferido=timezone.localtime(timezone.datetime.fromtimestamp(quando, tz=timezone.get_current_timezone())), vendedor=PB.vendedor_do_usuario(request.user)))


def _voltar(request):
    v = request.POST.get("voltar", "")
    return redirect(v if v.startswith("/problemas/") else "problemas")


@require_POST
def dispensar(request):
    regra = request.POST.get("regra", "")
    rg = next((r for r in PB.REGRAS if r.id == regra), None)
    if not rg or rg.area not in PB.areas_do_usuario(request.user):
        raise Http404
    dias = 7 if request.POST.get("dias") == "7" else 1
    volta = timezone.localdate() + timedelta(days=dias)
    DispensaProblema.objects.filter(regra=regra, volta_em__gt=timezone.localdate()).delete()
    DispensaProblema.objects.create(regra=regra, volta_em=volta, usuario=request.user)
    cache.delete(_chave(request.user))
    _invalidar()
    messages.success(request, f"“{rg.nome}” dispensado. Volta em {volta:%d/%m/%Y} se o problema continuar.")
    return _voltar(request)


@require_POST
def desfazer(request, pk):
    d = get_object_or_404(DispensaProblema, pk=pk)
    rg = next((r for r in PB.REGRAS if r.id == d.regra), None)
    if not rg or rg.area not in PB.areas_do_usuario(request.user):
        raise Http404
    d.delete()
    cache.delete(_chave(request.user))
    _invalidar()
    messages.success(request, f"“{rg.nome}” voltou para a lista.")
    return _voltar(request)
