"""Clientes ocultos (Sistema → Clientes ocultos) e o seletor Todas · 01 · 02 ao lado do seletor de empresas.

- Todas: mostra todos os clientes.
- 01: esconde os clientes marcados (é o padrão, e é sempre assim para quem não é administrador).
- 02: mostra só os clientes marcados.

Como o filtro de empresa (erp/empresas.py), vale para a requisição inteira: o middleware põe o modo em `modo()` e os
gerenciadores `objects` dos modelos com cliente filtram por ele. Um cliente é reconhecido pelo nome ou pelo CNPJ/CPF
(o cadastro guarda todas as grafias do nome e todos os documentos achados nos dados).
Fora de uma requisição (sincronização com o Omie, rotinas agendadas) nada é filtrado. Gravações (POST) também não são
filtradas, para que importações e sincronizações feitas pela tela enxerguem tudo; só as leituras do Claude e do Angel
(que chegam por POST) seguem o modo.
"""
import contextvars
import re
from contextlib import contextmanager

from django.db import models
from django.db.models import Q

TODAS, SEM, SO = "todas", "sem", "so"
MODOS = {TODAS: "Todas", SEM: "01", SO: "02"}
SESSAO = "clientes_filtro"
_modo = contextvars.ContextVar("clientes_filtro", default=None)
_CACHE = "clientes-ocultos-v2"

# Gravações que só leem (assistentes): seguem o modo mesmo sendo POST
POST_LEITURA = ("/mcp", "/secretaria/api/angel/", "/secretaria/angel/")


def modo():
    """None (sem filtro), 'todas', 'sem' ou 'so'."""
    return _modo.get()


def definir(m):
    return _modo.set(m)


def resetar(token):
    _modo.reset(token)


@contextmanager
def sem_filtro():
    tok = _modo.set(None)
    try:
        yield
    finally:
        _modo.reset(tok)


def so_digitos(doc):
    return re.sub(r"\D", "", doc or "")


def listas():
    """(nomes, documentos) de todos os clientes ocultos, guardado por 60 s e limpo ao salvar."""
    from django.core.cache import cache
    v = cache.get(_CACHE)
    if v is None:
        from .models import ClienteOculto
        nomes, docs = set(), set()
        for c in ClienteOculto.objects.all():
            nomes.update(n for n in (c.nomes or []) if n)
            docs.update(d for d in (c.docs or []) if d)
        v = (frozenset(nomes), frozenset(docs))
        cache.set(_CACHE, v, 60)
    return v


def limpar():
    from django.core.cache import cache
    cache.delete(_CACHE)


def sufixo():
    """Para chaves de cache de telas que dependem do filtro (somado ao sufixo da empresa)."""
    m = modo()
    if m in (None, TODAS):
        return ""
    import hashlib
    nomes, docs = listas()   # a lista entra na chave: mudou a lista, as telas guardadas não valem mais
    h = hashlib.md5("|".join(sorted(nomes) + ["#"] + sorted(docs)).encode()).hexdigest()[:8]
    return f"-cli{m}{h}"


def _q(campo_nome, campo_doc, nomes, docs):
    q = Q(**{f"{campo_nome}__in": nomes}) if nomes else Q(pk__in=[])
    if campo_doc and docs:
        q |= Q(**{f"{campo_doc}__in": docs})
    return q


def filtrar(qs, campo_nome, campo_doc=None):
    m = modo()
    if m not in (SEM, SO):
        return qs
    nomes, docs = listas()
    if not nomes and not docs:
        return qs.none() if m == SO else qs
    q = _q(campo_nome, campo_doc, nomes, docs)
    return qs.filter(q) if m == SO else qs.exclude(q)


def filtrar_apontamentos(qs):
    """Apontamento não tem cliente: vem pela OP (número) → cliente da OP."""
    m = modo()
    if m not in (SEM, SO):
        return qs
    from .models import OrdemProducao
    nomes, _ = listas()
    ops = list(OrdemProducao._base_manager.filter(cliente__nome__in=nomes).values_list("numero", flat=True)) if nomes else []
    if not ops:
        return qs.none() if m == SO else qs
    return qs.filter(op__in=ops) if m == SO else qs.exclude(op__in=ops)


class OcultaClientes(models.Manager):
    """Gerenciador que respeita o filtro de clientes ocultos. Uso: OcultaClientes("cliente", "cnpj_cpf")."""

    def __init__(self, campo_nome="cliente", campo_doc=None):
        super().__init__()
        self.campo_nome, self.campo_doc = campo_nome, campo_doc

    def get_queryset(self):
        return filtrar(super().get_queryset(), self.campo_nome, self.campo_doc)


def com_filtro(base):
    """Junta o filtro de clientes a outro gerenciador (ex.: o de empresa). Uso: com_filtro(Visiveis)("cliente", "cnpj_cpf")."""
    return type(f"{base.__name__}OcultaClientes", (OcultaClientes, base), {})


class ApontamentosVisiveis(models.Manager):
    def get_queryset(self):
        return filtrar_apontamentos(super().get_queryset())


# ------------------------------------------------------------------ requisição

def modo_do_usuario(request):
    """Administrador escolhe (padrão 01); os demais ficam sempre em 01."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        m = request.session.get(SESSAO) or SEM
        return m if m in MODOS else SEM
    return SEM


class ClientesMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        le = request.method in ("GET", "HEAD", "OPTIONS") or request.path.startswith(POST_LEITURA)
        token = definir(modo_do_usuario(request) if le else None)
        try:
            return self.get_response(request)
        finally:
            resetar(token)


def contexto(request):
    """Seletor Todas · 01 · 02 (só para administrador e só quando há clientes marcados)."""
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.is_staff:
        return {}
    try:
        nomes, docs = listas()
    except Exception:  # tabela ainda não criada (antes do migrate)
        return {}
    if not nomes and not docs:
        return {}
    return {"clientes_modos": list(MODOS.items()), "clientes_sel": modo_do_usuario(request)}


# ------------------------------------------------------------------ cadastro

FONTES = [  # (modelo, campo do nome, campo do documento) onde aparecem nomes de clientes
    ("Venda", "cliente", "cnpj_cpf"),
    ("PedidoOmie", "cliente", "cnpj_cpf"),
    ("Orcamento", "cliente", "cnpj_cpf"),
    ("PedidoVenda", "cliente", "cnpj_cpf"),
    ("VendaPlasti", "cliente", None),
    ("Cliente", "nome", None),
]


def _base(nome_modelo):
    from django.apps import apps
    return apps.get_model("erp", nome_modelo)._base_manager


def buscar(texto, limite=60):
    """Clientes achados nos dados (sem filtro) cujo nome ou documento contém o texto: [{nome, doc}]."""
    texto = (texto or "").strip()
    if len(texto) < 2:
        return []
    dig = so_digitos(texto)
    vistos = {}
    for modelo, cn, cd in FONTES:
        q = Q(**{f"{cn}__icontains": texto})
        if cd and len(dig) >= 4:
            q |= Q(**{f"{cd}__icontains": dig})
        campos = [cn] + ([cd] if cd else [])
        for r in _base(modelo).filter(q).values(*campos).distinct()[:limite]:
            nome = (r[cn] or "").strip()
            if nome and nome not in vistos:
                vistos[nome] = (r.get(cd) or "") if cd else ""
            elif nome and cd and not vistos[nome] and r.get(cd):
                vistos[nome] = r[cd]
    return [dict(nome=n, doc=d) for n, d in sorted(vistos.items())][:limite]


def expandir(nome):
    """Todas as grafias e documentos do cliente: o nome escolhido, os documentos dele e os nomes com esses documentos."""
    nomes, docs = {nome.strip()}, set()
    for _ in range(2):   # nome → documentos → outros nomes com os mesmos documentos
        for modelo, cn, cd in FONTES:
            if not cd:
                continue
            m = _base(modelo)
            docs.update(d for d in m.filter(**{f"{cn}__in": nomes}).exclude(**{cd: ""}).exclude(**{f"{cd}__isnull": True})
                        .values_list(cd, flat=True).distinct() if d)
            if docs:
                nomes.update(n for n in m.filter(**{f"{cd}__in": docs}).values_list(cn, flat=True).distinct() if n)
    # o mesmo documento escrito com e sem pontuação
    for d in list(docs):
        docs.add(so_digitos(d))
    docs.discard("")
    # Entradas e saídas guardam o cliente no campo "fornecedor": os nomes com os mesmos documentos também entram
    fluxo = _base("FluxoCaixa")
    if docs:
        nomes.update(n for n in fluxo.filter(cnpj_cpf__in=docs).values_list("fornecedor", flat=True).distinct() if n)
    return sorted(nomes), sorted(docs)
