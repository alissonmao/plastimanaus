"""Faturamento → Todas as notas emitidas, Notas canceladas e Notas devolvidas (NF-e do Omie) e a DANFE de cada nota."""
from datetime import timedelta

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from . import planilhas as P
from .models import NotaFiscalOmie as N
from .views import periodo

DIAS_NOVA = 7   # cancelamento visto há até 7 dias: aparece como "novo" e gera o alerta em Problemas


def _filtros(request, campo_data):
    de, ate = periodo(request, N, campo_data)
    busca = request.GET.get("q", "").strip()
    return de, ate, busca


def _buscar(qs, busca):
    if busca:
        qs = qs.filter(Q(numero__icontains=busca) | Q(cliente__icontains=busca) | Q(cnpj_cpf__icontains=busca)
                       | Q(chave__icontains=busca) | Q(pedido__icontains=busca) | Q(vendedor__icontains=busca))
    return qs


def _exportar(rows, nome):
    return P.xlsx_response([{"Emissão": n.emissao, "NF": n.numero, "Série": n.serie, "Situação": n.get_situacao_display(),
                             "Cancelada em": n.cancelada_em, "Cliente": n.cliente, "CNPJ/CPF": n.cnpj_cpf, "Cidade": n.cidade,
                             "UF": n.estado, "Vendedor": n.vendedor, "Pedido": n.pedido, "Itens": n.itens, "Valor": n.valor,
                             "Chave de acesso": n.chave} for n in rows], nome)


def emitidas(request):
    de, ate, busca = _filtros(request, "emissao")
    sit = request.GET.get("situacao", "")
    base = _buscar(N.objects.filter(tipo="saida", emissao__range=(de, ate)), busca)
    qs = base.filter(situacao=sit) if sit in dict(N.SITUACOES) else base
    rows = list(qs.order_by("-emissao", "-numero")[:1000])
    if request.GET.get("exportar"):
        return _exportar(qs.order_by("-emissao", "-numero"), "notas-emitidas")
    por_sit = {r["situacao"]: r for r in base.values("situacao").annotate(n=Count("id"), v=Sum("valor"))}
    resumo = [dict(cod=c, rotulo=r, n=(por_sit.get(c) or {}).get("n", 0), v=(por_sit.get(c) or {}).get("v") or 0)
              for c, r in N.SITUACOES]
    return render(request, "erp/notas_lista.html", dict(
        titulo="Todas as notas fiscais emitidas", rows=rows, truncado=len(rows) == 1000, de=de, ate=ate, q=busca, sit=sit,
        SITUACOES=N.SITUACOES, resumo=resumo, total=sum(r["n"] for r in resumo), canceladas=False))


def canceladas(request):
    de, ate, busca = _filtros(request, "cancelada_em")
    # pelo dia do cancelamento (se o Omie não informou, pela emissão)
    qs = _buscar(N.objects.filter(situacao=N.CANCELADA, tipo="saida").filter(
        Q(cancelada_em__range=(de, ate)) | Q(cancelada_em=None, emissao__range=(de, ate))), busca).order_by("-cancelada_em", "-emissao", "-numero")
    if request.GET.get("exportar"):
        return _exportar(qs, "notas-canceladas")
    rows = list(qs[:1000])
    limite = timezone.now() - timedelta(days=DIAS_NOVA)
    for n in rows:
        n.nova = bool(n.cancelamento_visto_em and n.cancelamento_visto_em >= limite)
    return render(request, "erp/notas_lista.html", dict(
        titulo="Notas canceladas", rows=rows, truncado=len(rows) == 1000, de=de, ate=ate, q=busca, canceladas=True,
        total=len(rows), valor=sum((n.valor for n in rows), 0), novas=sum(1 for n in rows if n.nova)))


def devolvidas(request):
    """Notas de devolução de cliente (NF-e de entrada com finalidade devolução) e a nota de venda que cada uma devolve."""
    de, ate, busca = _filtros(request, "emissao")
    qs = _buscar(N.objects.filter(tipo="entrada", situacao=N.DEVOLUCAO, emissao__range=(de, ate)), busca).order_by("-emissao", "-numero")
    if request.GET.get("exportar"):
        return _exportar(qs, "notas-devolvidas")
    rows = list(qs[:1000])
    chaves = [n.nf_referenciada for n in rows if n.nf_referenciada]
    originais = {o.chave: o for o in N.todos.filter(chave__in=chaves, tipo="saida")} if chaves else {}
    limite = timezone.now() - timedelta(days=DIAS_NOVA)
    for n in rows:
        n.original = originais.get(n.nf_referenciada)
        n.nova = bool(n.devolucao_vista_em and n.devolucao_vista_em >= limite)
    return render(request, "erp/notas_devolvidas.html", dict(
        titulo="Notas devolvidas", rows=rows, truncado=len(rows) == 1000, de=de, ate=ate, q=busca,
        total=len(rows), valor=sum((n.valor for n in rows), 0), novas=sum(1 for n in rows if n.nova)))


def danfe(request, pk):
    """Abre a DANFE (PDF) da nota no Omie para conferência."""
    from . import omie
    nota = get_object_or_404(N, pk=pk)
    try:
        return redirect(omie.url_danfe(nota))
    except Exception as e:  # chaves, rede, nota sem código
        messages.error(request, f"Não foi possível abrir a DANFE da NF {nota.numero}: {e}")
        volta = reverse("fat_canceladas") if nota.situacao == N.CANCELADA else (
            reverse("fat_devolvidas") if nota.devolucao_de_cliente else reverse("fat_emitidas"))
        return redirect(volta)


# ===================================================================== alerta em Problemas para resolver
from . import problemas as PB  # noqa: E402


@PB.regra("nf_cancelada", "Nota fiscal cancelada", "Vendas", PB.CRITICO,
          "Confira o motivo do cancelamento com o faturamento e o vendedor (e se a nota foi substituída por outra). "
          "Depois de conferir, use \"Dispensar\" para tirar o aviso.", fonte="vendas", link="fat_canceladas")
def r_nf_cancelada(ctx):
    limite = timezone.now() - timedelta(days=DIAS_NOVA)
    rows = list(N.objects.filter(situacao=N.CANCELADA, tipo="saida", cancelamento_visto_em__gte=limite).order_by("-cancelamento_visto_em"))
    if ctx.vendedor:
        rows = [n for n in rows if n.vendedor == ctx.vendedor]
    if not rows:
        return None
    itens = [dict(nf=n.numero, cliente=n.cliente, emissao=n.emissao, cancelada=n.cancelada_em, vendedor=n.vendedor, valor=n.valor)
             for n in rows]
    return PB.Resultado(PB.plural(len(itens), "nota fiscal cancelada", "notas fiscais canceladas") + " nos últimos 7 dias",
                        "Notas que o Omie mostrou canceladas desde a última conferência. Veja a DANFE em Faturamento → Notas canceladas.",
                        itens, [("nf", "NF", "txt"), ("cliente", "Cliente", "txt"), ("emissao", "Emissão", "data"),
                                ("cancelada", "Cancelada em", "data"), ("vendedor", "Vendedor", "txt"), ("valor", "Valor", "brl")],
                        sum((i["valor"] for i in itens), 0))


@PB.regra("nf_devolvida", "Nota fiscal de devolução de cliente", "Vendas", PB.CRITICO,
          "Confira com o vendedor o motivo da devolução (qualidade, preço, pedido errado) e se a mercadoria voltou ao estoque. "
          "Depois de conferir, use \"Dispensar\" para tirar o aviso.", fonte="vendas", link="fat_devolvidas")
def r_nf_devolvida(ctx):
    limite = timezone.now() - timedelta(days=DIAS_NOVA)
    rows = list(N.objects.filter(tipo="entrada", situacao=N.DEVOLUCAO, devolucao_vista_em__gte=limite).order_by("-devolucao_vista_em"))
    if ctx.vendedor:
        rows = [n for n in rows if n.vendedor == ctx.vendedor]
    if not rows:
        return None
    chaves = [n.nf_referenciada for n in rows if n.nf_referenciada]
    originais = {o.chave: o.numero for o in N.todos.filter(chave__in=chaves, tipo="saida")} if chaves else {}
    itens = [dict(nf=n.numero, cliente=n.cliente, emissao=n.emissao, original=originais.get(n.nf_referenciada, ""), valor=n.valor)
             for n in rows]
    return PB.Resultado(PB.plural(len(itens), "nota de devolução de cliente", "notas de devolução de clientes") + " nos últimos 7 dias",
                        "Clientes devolveram mercadoria. Veja a DANFE em Faturamento → Notas devolvidas.",
                        itens, [("nf", "NF devolução", "txt"), ("cliente", "Cliente", "txt"), ("emissao", "Emissão", "data"),
                                ("original", "NF de venda devolvida", "txt"), ("valor", "Valor", "brl")],
                        sum((i["valor"] for i in itens), 0))
