"""Duas (ou mais) empresas no Omie, cada uma com a sua inscrição estadual e as suas chaves da API.

- Os dados vindos do Omie (e as planilhas) guardam a empresa de origem.
- As telas mostram todas juntas; o filtro "Empresa" no menu lateral (guardado na sessão do usuário) mostra só uma.
- O filtro vale para a requisição inteira: o middleware põe a empresa escolhida em `atual()` e os gerenciadores
  `objects` dos modelos do Omie filtram por ela. Sem empresa escolhida (ou fora de uma requisição, como a
  sincronização agendada e o conector do Claude), nada é filtrado.
"""
import contextvars

from django.db import models

SESSAO = "empresa_omie"
_atual = contextvars.ContextVar("empresa_omie", default=None)


def atual():
    """id da empresa escolhida no filtro (None = todas)."""
    return _atual.get()


def definir(empresa_id):
    return _atual.set(empresa_id)


def resetar(token):
    _atual.reset(token)


def sufixo():
    """Para chaves de cache de telas que dependem do filtro."""
    from . import ocultos
    e = atual()
    return (f"-emp{e}" if e else "") + ocultos.sufixo()


class PorEmpresa(models.Manager):
    """Gerenciador que respeita o filtro de empresa da requisição."""
    def get_queryset(self):
        qs = super().get_queryset()
        e = atual()
        return qs.filter(empresa_id=e) if e else qs


class EmpresaMiddleware:
    """Lê da sessão a empresa escolhida no filtro e aplica durante a requisição."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        e = None
        if getattr(request, "user", None) is not None and request.user.is_authenticated:
            try:
                e = int(request.session.get(SESSAO) or 0) or None
            except (TypeError, ValueError):
                e = None
        token = definir(e)
        try:
            return self.get_response(request)
        finally:
            resetar(token)


def principal_id():
    """Empresa à qual pertencem as planilhas importadas e os dados de antes da segunda empresa."""
    from .models import EmpresaOmie
    return EmpresaOmie.objects.order_by("ordem", "id").values_list("id", flat=True).first()


_CACHE_LISTA = "empresas-omie-lista"


def lista():
    """[(id, codigo)] das empresas, guardado por 60 s (usado em toda página)."""
    from django.core.cache import cache
    v = cache.get(_CACHE_LISTA)
    if v is None:
        from .models import EmpresaOmie
        v = list(EmpresaOmie.objects.order_by("ordem", "id").values_list("id", "codigo"))
        cache.set(_CACHE_LISTA, v, 60)
    return v


def limpar_lista():
    from django.core.cache import cache
    cache.delete(_CACHE_LISTA)


def codigo_de(empresa_id):
    return dict(lista()).get(empresa_id, "")


def contexto(request):
    """Seletor Todas / 201 / 301 no topo das páginas (só aparece com duas empresas ou mais)."""
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    emps = lista()
    if len(emps) < 2:
        return {}
    return {"empresas_omie": [dict(id=i, codigo=c) for i, c in emps], "empresa_sel": atual()}
