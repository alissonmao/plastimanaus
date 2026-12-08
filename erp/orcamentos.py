"""Orçamentos e pedidos de venda (Vendas → Orçamentos e pedidos). Tudo fica no ERP: nada é gravado no Omie.

Orçamento: cliente, itens com preço sugerido, custo, impostos e margem; situações aberto → enviado → aprovado | perdido
(com motivo) | cancelado. Aprovado vira um Pedido de venda no ERP com os mesmos itens e preços.
Preço sugerido de cada produto (como na PlasticPlus): último preço cobrado deste cliente; se nunca comprou, preço médio
dos últimos 90 dias; sem venda nenhuma, o custo ÷ (1 − margem alvo). Custo por kg = custo em uso (Financeiro → Custos:
operacional + matéria-prima, média dos 3 meses fechados); custo unitário = custo por kg × kg por unidade.
Kg por unidade: o histórico de vendas (kg ÷ quantidade) ou o peso líquido do produto no Omie.
Vendedor (perfil com vendedor ligado) vê e mexe só nos dele. O documento sai pelo navegador (Imprimir → PDF).
"""
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import calculos as C
from . import planilhas as P
from . import problemas as PB
from .models import (SIT_ORC, SIT_PED, UNIDADES, CustoConfig, FluxoCaixa, HistoricoVenda, Orcamento, OrcamentoItem, PedidoOmie,
                     PedidoVenda, PedidoVendaItem, ProdutoOmie, Venda)
from .views import _data, mes_atual

Z = Decimal(0)
VALIDADE_DIAS = 7


def _dec(s, padrao=None):
    s = (str(s or "")).strip().replace("R$", "").replace(" ", "")
    if not s:
        return padrao
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        return padrao


def _cod(produto):
    m = re.match(r"\s*([^\s-]+)\s*-\s*", produto or "")
    return m.group(1) if m else ""


def _quem(user):
    return user.get_full_name() or user.username


def _vend(user):
    return PB.vendedor_do_usuario(user)


def _escopo(qs, user):
    v = _vend(user)
    return qs.filter(vendedor=v) if v else qs


def _pode(obj, user):
    v = _vend(user)
    if v and obj.vendedor != v:
        raise PermissionDenied


# ------------------------------------------------------------ preço sugerido
def kg_por_unidade(produto):
    cod = _cod(produto)
    q = Venda.objects.filter(produto=produto).exclude(kg=None).exclude(quantidade=None).exclude(quantidade=0)
    a = q.aggregate(kg=Sum("kg"), qt=Sum("quantidade"))
    if a["kg"] and a["qt"]:
        return a["kg"] / a["qt"]
    p = ProdutoOmie.objects.filter(codigo=cod).first() if cod else None
    return p.peso_liquido if p and p.peso_liquido else None


def sugestao(cliente, produto, hoje=None):
    """{'preco', 'origem', 'kg_un', 'custo_kg', 'custo_unit', 'impostos'} para um produto e cliente."""
    from .custos import custo_kg_em_uso, preco_sugerido
    hoje = hoje or date.today()
    cfg = CustoConfig.atual()
    em_uso = custo_kg_em_uso()
    kg_un = kg_por_unidade(produto)
    custo_kg = em_uso["total_kg"]
    custo_unit = (custo_kg * kg_un) if custo_kg is not None and kg_un else (custo_kg if custo_kg is not None and kg_un is None else None)
    preco, origem = None, ""
    ult = Venda.objects.filter(produto=produto, cliente=cliente).exclude(valor_unitario=None).order_by("-data").first() if cliente else None
    if ult:
        preco, origem = ult.valor_unitario, f"último preço deste cliente ({ult.data:%d/%m/%Y})"
    else:
        a = Venda.objects.filter(produto=produto, data__gte=hoje - timedelta(days=90)).exclude(quantidade=None).aggregate(t=Sum("total"), q=Sum("quantidade"))
        if a["q"]:
            preco, origem = a["t"] / a["q"], "preço médio dos últimos 90 dias"
        elif custo_unit is not None:
            preco, origem = preco_sugerido(custo_unit, cfg.margem), f"custo + margem de {cfg.margem:.0f}%"
    return dict(preco=preco.quantize(Decimal("0.0001")) if preco is not None else None, origem=origem,
                kg_un=kg_un.quantize(Decimal("0.0001")) if kg_un else None, custo_kg=custo_kg,
                custo_unit=custo_unit.quantize(Decimal("0.0001")) if custo_unit is not None else None, impostos=cfg.impostos_venda)


def api_sugestao(request):
    s = sugestao(request.GET.get("cliente", ""), request.GET.get("produto", ""))
    return JsonResponse({k: (str(v) if isinstance(v, Decimal) else v) for k, v in s.items()})


def catalogo():
    """Produtos para escolher: os vendidos (com código) e os do Omie ativos."""
    nomes = set(Venda.objects.values_list("produto", flat=True).distinct())
    for cod, desc in ProdutoOmie.objects.filter(inativo=False).values_list("codigo", "descricao"):
        if not any(n.startswith(f"{cod} -") for n in nomes):
            nomes.add(f"{cod} - {desc}")
    return sorted(n for n in nomes if n)


def clientes():
    """{nome: cnpj} dos clientes conhecidos (vendas, pedidos do Omie e contas a receber)."""
    out = {}
    for n, d in Venda.objects.values_list("cliente", "cnpj_cpf").distinct():
        if n:
            out.setdefault(n, d or "")
    for n, d in PedidoOmie.objects.values_list("cliente", "cnpj_cpf").distinct():
        if n:
            out.setdefault(n, d or "")
    for n, d in FluxoCaixa.objects.filter(valor_conta__gt=0).values_list("fornecedor", "cnpj_cpf").distinct():
        if n:
            out.setdefault(n, d or "")
    return out


def vendedores():
    s = set(Venda.objects.exclude(vendedor=None).exclude(vendedor="").values_list("vendedor", flat=True))
    s |= set(Orcamento.objects.exclude(vendedor="").values_list("vendedor", flat=True))
    return sorted(s, key=C.sem_acento)


# ------------------------------------------------------------ orçamentos
def _hist(quem, texto, orc=None, ped=None):
    HistoricoVenda.objects.create(orcamento=orc, pedido=ped, quem=quem, texto=texto[:300])


def lista(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    sit, vend, q = request.GET.get("sit", ""), request.GET.get("v", ""), request.GET.get("q", "").strip()
    qs = _escopo(Orcamento.objects.prefetch_related("itens"), request.user).filter(data__range=(de, ate))
    abertos_todos = _escopo(Orcamento.objects.prefetch_related("itens"), request.user).filter(situacao__in=["aberto", "enviado"])
    if sit:
        qs = qs.filter(situacao=sit)
    if vend and not _vend(request.user):
        qs = qs.filter(vendedor=vend)
    if q:
        qs = qs.filter(Q(cliente__icontains=q) | Q(numero__icontains=q) | Q(itens__produto__icontains=q)).distinct()
    rows = list(qs)
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Número": o.numero, "Data": o.data, "Cliente": o.cliente, "Vendedor": o.vendedor, "Situação": o.get_situacao_display(),
                                 "Total": o.total, "Kg": o.kg, "Motivo da perda": o.motivo_perda} for o in rows], "orcamentos")
    dec = [o for o in rows if o.situacao in ("aprovado", "perdido")]
    k = dict(abertos=sum(1 for o in abertos_todos), abertos_valor=sum((o.total for o in abertos_todos), Z),
             aprovados=sum(1 for o in rows if o.situacao == "aprovado"), aprovados_valor=sum((o.total for o in rows if o.situacao == "aprovado"), Z),
             perdidos=sum(1 for o in rows if o.situacao == "perdido"), perdidos_valor=sum((o.total for o in rows if o.situacao == "perdido"), Z),
             conversao=(sum(1 for o in dec if o.situacao == "aprovado") / len(dec)) if dec else None,
             vencidos=sum(1 for o in abertos_todos if o.validade and o.validade < date.today()))
    return render(request, "erp/orc_lista.html", dict(titulo="Orçamentos", rows=rows, k=k, de=de, ate=ate, sit=sit, vend=vend, q=q,
                                                       SIT=SIT_ORC, vendedores=[] if _vend(request.user) else vendedores(), hoje=date.today()))


def _ler_itens(post, com_custo=True):
    """Itens do formulário (linhas sem produto, quantidade ou preço são ignoradas)."""
    out = []
    g = lambda k, i: (post.getlist(k)[i] if i < len(post.getlist(k)) else "")  # noqa: E731
    for i, prod in enumerate(post.getlist("produto")):
        prod = prod.strip()
        qt, preco = _dec(g("quantidade", i)), _dec(g("preco", i))
        if not prod or not qt or preco is None:
            continue
        kw = dict(ordem=i, produto=prod[:300], unidade=g("unidade", i) if g("unidade", i) in dict(UNIDADES) else "kg",
                  quantidade=qt, kg_unidade=_dec(g("kg_unidade", i)), preco=preco)
        if com_custo:
            kw.update(preco_sugerido=_dec(g("preco_sugerido", i)), origem_sugerido=(g("origem", i) or "")[:80],
                      custo_unit=_dec(g("custo_unit", i)), impostos_pct=_dec(g("impostos", i), Z))
        out.append(kw)
    return out


CAMPOS_ORC = ["cliente", "cnpj_cpf", "contato", "telefone", "email", "cidade", "vendedor", "condicao_pagamento", "prazo_entrega", "frete", "observacao"]


def form(request, pk=None):
    orc = get_object_or_404(Orcamento, pk=pk) if pk else None
    if orc:
        _pode(orc, request.user)
        if orc.situacao not in ("aberto", "enviado"):
            messages.error(request, "Só orçamento aberto ou enviado pode ser alterado. Use Duplicar para fazer um novo.")
            return redirect("orc_ver", pk=orc.pk)
    if request.method == "POST":
        itens = _ler_itens(request.POST)
        if not (request.POST.get("cliente") or "").strip() or not itens:
            messages.error(request, "Informe o cliente e pelo menos um item com quantidade e preço.")
            return render(request, "erp/orc_form.html", _ctx_form(request, orc, request.POST))
        with transaction.atomic():
            novo = orc is None
            if novo:
                orc = Orcamento(numero=(Orcamento.objects.aggregate(m=Max("numero"))["m"] or 0) + 1, criado_por=request.user)
            for c in CAMPOS_ORC:
                setattr(orc, c, (request.POST.get(c) or "").strip())
            if _vend(request.user):
                orc.vendedor = _vend(request.user)
            orc.data = _data(request.POST.get("data"), date.today())
            orc.validade = _data(request.POST.get("validade"), orc.data + timedelta(days=VALIDADE_DIAS))
            orc.save()
            orc.itens.all().delete()
            OrcamentoItem.objects.bulk_create([OrcamentoItem(orcamento=orc, **kw) for kw in itens])
            _hist(_quem(request.user), "Orçamento criado" if novo else "Orçamento alterado", orc=orc)
        messages.success(request, f"Orçamento {orc.numero} salvo.")
        return redirect("orc_ver", pk=orc.pk)
    return render(request, "erp/orc_form.html", _ctx_form(request, orc, None))


def _ctx_form(request, orc, post):
    cli = clientes()
    itens = []
    if orc and orc.pk:
        itens = list(orc.itens.all())
    dup = request.GET.get("duplicar")
    base = None
    if dup and not orc:
        base = get_object_or_404(Orcamento, pk=dup)
        _pode(base, request.user)
        itens = list(base.itens.all())
    return dict(titulo=f"Orçamento {orc.numero}" if orc and orc.pk else "Novo orçamento", o=orc or base, itens=itens, UNIDADES=UNIDADES,
                produtos=catalogo(), clientes_json=json.dumps(cli, ensure_ascii=False), clientes=sorted(cli, key=C.sem_acento),
                vendedores=vendedores(), vend_fixo=_vend(request.user), hoje=date.today(),
                validade=date.today() + timedelta(days=VALIDADE_DIAS), impostos=CustoConfig.atual().impostos_venda,
                url_sugestao=reverse("orc_sugestao"))


def ver(request, pk):
    o = get_object_or_404(Orcamento.objects.prefetch_related("itens", "historico"), pk=pk)
    _pode(o, request.user)
    itens = list(o.itens.all())
    custo = sum(((i.custo_unit or Z) * i.quantidade for i in itens if i.custo_unit is not None), Z)
    liquido = sum((i.total * (1 - (i.impostos_pct or Z) / 100) for i in itens), Z)
    tem_custo = all(i.custo_unit is not None for i in itens) and itens
    return render(request, "erp/orc_ver.html", dict(titulo=f"Orçamento {o.numero}", o=o, itens=itens, hoje=date.today(),
                                                    margem=((liquido - custo) / o.total) if tem_custo and o.total else None,
                                                    pedido=getattr(o, "pedido", None)))


def doc(request, pk):
    o = get_object_or_404(Orcamento.objects.prefetch_related("itens"), pk=pk)
    _pode(o, request.user)
    return render(request, "erp/orc_doc.html", dict(o=o, itens=list(o.itens.all()), esconder_angel=True))


def _novo_pedido(o, user):
    p = PedidoVenda.objects.create(numero=(PedidoVenda.objects.aggregate(m=Max("numero"))["m"] or 0) + 1, orcamento=o, cliente=o.cliente,
                                   cnpj_cpf=o.cnpj_cpf, contato=o.contato, telefone=o.telefone, cidade=o.cidade, vendedor=o.vendedor,
                                   condicao_pagamento=o.condicao_pagamento, frete=o.frete, observacao=o.observacao, criado_por=user)
    for i in o.itens.all():
        PedidoVendaItem.objects.create(pedido=p, ordem=i.ordem, produto=i.produto, unidade=i.unidade, quantidade=i.quantidade,
                                       kg_unidade=i.kg_unidade, preco=i.preco)
    return p


@require_POST
def acao(request, pk):
    o = get_object_or_404(Orcamento, pk=pk)
    _pode(o, request.user)
    a, quem = request.POST.get("acao"), _quem(request.user)
    with transaction.atomic():
        if a == "enviar" and o.situacao == "aberto":
            o.situacao, o.enviado_em = "enviado", timezone.now()
            _hist(quem, f"Enviado ao cliente ({request.POST.get('meio') or 'marcado à mão'})", orc=o)
        elif a == "aprovar" and o.situacao in ("aberto", "enviado"):
            o.situacao, o.decidido_em = "aprovado", timezone.now()
            o.save()
            p = _novo_pedido(o, request.user)
            _hist(quem, f"Aprovado pelo cliente: virou o pedido {p.numero}", orc=o)
            _hist(quem, f"Pedido criado a partir do orçamento {o.numero}", ped=p)
            messages.success(request, f"Orçamento aprovado. Pedido de venda {p.numero} criado.")
            return redirect("ped_ver", pk=p.pk)
        elif a == "perder" and o.situacao in ("aberto", "enviado"):
            o.situacao, o.decidido_em = "perdido", timezone.now()
            o.motivo_perda = (request.POST.get("motivo") or "Não informado")[:200]
            _hist(quem, f"Perdido: {o.motivo_perda}", orc=o)
        elif a == "cancelar" and o.situacao in ("aberto", "enviado"):
            o.situacao, o.decidido_em = "cancelado", timezone.now()
            _hist(quem, "Cancelado", orc=o)
        elif a == "reabrir" and o.situacao in ("perdido", "cancelado"):
            o.situacao, o.motivo_perda, o.decidido_em = "aberto", "", None
            _hist(quem, "Reaberto", orc=o)
        else:
            messages.error(request, "Essa ação não vale para a situação atual do orçamento.")
            return redirect("orc_ver", pk=o.pk)
        o.save()
    return redirect("orc_ver", pk=o.pk)


def funil(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    qs = _escopo(Orcamento.objects.prefetch_related("itens"), request.user).filter(data__range=(de, ate))
    por = defaultdict(lambda: dict(criados=0, valor=Z, enviados=0, aprovados=0, aprovado_valor=Z, perdidos=0, abertos=0, motivos=defaultdict(int)))
    for o in qs:
        a = por[o.vendedor or "(sem vendedor)"]
        a["criados"] += 1
        a["valor"] += o.total
        if o.enviado_em or o.situacao != "aberto":
            a["enviados"] += 1
        if o.situacao == "aprovado":
            a["aprovados"] += 1
            a["aprovado_valor"] += o.total
        elif o.situacao == "perdido":
            a["perdidos"] += 1
            a["motivos"][o.motivo_perda or "Não informado"] += 1
        elif o.situacao in ("aberto", "enviado"):
            a["abertos"] += 1
    linhas = []
    for v, a in sorted(por.items(), key=lambda x: -x[1]["valor"]):
        dec = a["aprovados"] + a["perdidos"]
        linhas.append(dict(vendedor=v, **{k: a[k] for k in ("criados", "valor", "enviados", "aprovados", "aprovado_valor", "perdidos", "abertos")},
                           conversao=(a["aprovados"] / dec) if dec else None, motivos=sorted(a["motivos"].items(), key=lambda x: -x[1])))
    motivos = defaultdict(int)
    for l in linhas:
        for m, n in l["motivos"]:
            motivos[m] += n
    tot = {k: sum(l[k] for l in linhas) for k in ("criados", "enviados", "aprovados", "perdidos", "abertos")}
    tot["valor"] = sum((l["valor"] for l in linhas), Z)
    tot["aprovado_valor"] = sum((l["aprovado_valor"] for l in linhas), Z)
    return render(request, "erp/orc_funil.html", dict(titulo="Funil de orçamentos", linhas=linhas, tot=tot, de=de, ate=ate,
                                                       motivos=sorted(motivos.items(), key=lambda x: -x[1])))


# ------------------------------------------------------------ pedidos de venda
def ped_lista(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    sit, q = request.GET.get("sit", ""), request.GET.get("q", "").strip()
    qs = _escopo(PedidoVenda.objects.prefetch_related("itens"), request.user)
    if sit:
        qs = qs.filter(situacao=sit)
    else:
        qs = qs.filter(Q(data__range=(de, ate)) | Q(situacao__in=["aberto", "producao"]))
    if q:
        qs = qs.filter(Q(cliente__icontains=q) | Q(numero__icontains=q)).distinct()
    rows = list(qs)
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Número": p.numero, "Data": p.data, "Previsão": p.previsao_entrega, "Cliente": p.cliente, "Vendedor": p.vendedor,
                                 "Situação": p.get_situacao_display(), "Total": p.total, "NF": p.nota_fiscal} for p in rows], "pedidos-venda")
    k = {s: (sum(1 for p in rows if p.situacao == s), sum((p.total for p in rows if p.situacao == s), Z)) for s, _ in SIT_PED}
    return render(request, "erp/ped_lista.html", dict(titulo="Pedidos de venda", rows=rows, k=k, SIT=SIT_PED, sit=sit, q=q, de=de, ate=ate, hoje=date.today()))


def ped_ver(request, pk):
    p = get_object_or_404(PedidoVenda.objects.prefetch_related("itens", "historico"), pk=pk)
    _pode(p, request.user)
    return render(request, "erp/ped_ver.html", dict(titulo=f"Pedido de venda {p.numero}", p=p, itens=list(p.itens.all()), SIT=SIT_PED))


@require_POST
def ped_acao(request, pk):
    p = get_object_or_404(PedidoVenda, pk=pk)
    _pode(p, request.user)
    nova = request.POST.get("situacao")
    if nova in dict(SIT_PED) and nova != p.situacao:
        ant = p.get_situacao_display()
        p.situacao = nova
        if request.POST.get("nota_fiscal"):
            p.nota_fiscal = request.POST["nota_fiscal"][:40]
        _hist(_quem(request.user), f"Situação: {ant} → {p.get_situacao_display()}" + (f" (NF {p.nota_fiscal})" if p.nota_fiscal and nova == "faturado" else ""), ped=p)
    prev = _data(request.POST.get("previsao_entrega"), None)
    if prev and prev != p.previsao_entrega:
        p.previsao_entrega = prev
        _hist(_quem(request.user), f"Previsão de entrega: {prev:%d/%m/%Y}", ped=p)
    p.save()
    return redirect("ped_ver", pk=p.pk)


def ped_doc(request, pk):
    p = get_object_or_404(PedidoVenda.objects.prefetch_related("itens"), pk=pk)
    _pode(p, request.user)
    return render(request, "erp/orc_doc.html", dict(o=p, itens=list(p.itens.all()), pedido=True, esconder_angel=True))


# ------------------------------------------------------------ Hoje, rotina e sino
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("orc_lista", "Vendas", "Durante o dia", "Fazer os orçamentos pedidos e dar retorno nos enviados (aprovar, perder ou renovar).")
tarefa("ped_lista", "Vendas", "Durante o dia", "Acompanhar os pedidos de venda abertos e em produção e atualizar a previsão de entrega.")
tarefa("orc_funil", "Vendas", "Toda semana", "Ver a conversão de orçamentos por vendedor e os motivos de perda.")


@fila
def f_orcamentos(user):
    if "Vendas" not in PB.areas_do_usuario(user):
        return None
    qs = _escopo(Orcamento.objects.prefetch_related("itens"), user).filter(situacao="enviado")
    rows = list(qs)
    return dict(titulo="Orçamentos enviados esperando resposta", n=len(rows), valor=sum((o.total for o in rows), Z),
                url=reverse("orc_lista") + "?sit=enviado&de=2000-01-01&ate=2100-01-01")


@fila
def f_pedidos(user):
    if "Vendas" not in PB.areas_do_usuario(user) and "Produção" not in PB.areas_do_usuario(user):
        return None
    rows = list(_escopo(PedidoVenda.objects.prefetch_related("itens"), user).filter(situacao__in=["aberto", "producao"]))
    return dict(titulo="Pedidos de venda para produzir e entregar", n=len(rows), valor=sum((p.total for p in rows), Z), url=reverse("ped_lista"))


@PB.regra("orcamento_sem_retorno", "Orçamento enviado há mais de 7 dias sem resposta", "Vendas", PB.ATENCAO,
          "Ligue para o cliente: aprove (vira pedido), marque como perdido com o motivo ou renove a validade.",
          fonte="vendas", link="orc_lista")
def r_orcamento_sem_retorno(ctx):
    qs = Orcamento.objects.prefetch_related("itens").filter(situacao="enviado", enviado_em__date__lt=ctx.hoje - timedelta(days=7))
    if ctx.vendedor:
        qs = qs.filter(vendedor=ctx.vendedor)
    rows = list(qs)
    if not rows:
        return None
    itens = [dict(numero=o.numero, cliente=o.cliente, vendedor=o.vendedor, enviado=o.enviado_em.date(), valor=o.total) for o in rows]
    return PB.Resultado(f"{PB.plural(len(itens), 'orçamento enviado', 'orçamentos enviados')} há mais de 7 dias sem resposta",
                        "Quanto mais tempo sem retorno, menor a chance de fechar.", itens,
                        [("numero", "Nº", "int"), ("cliente", "Cliente", "txt"), ("vendedor", "Vendedor", "txt"), ("enviado", "Enviado em", "data"),
                         ("valor", "Valor", "brl")], sum((i["valor"] for i in itens), Z))


@PB.regra("pedido_venda_atrasado", "Pedido de venda com entrega atrasada", "Vendas", PB.CRITICO,
          "Veja com a produção a nova data, avise o cliente e atualize a previsão de entrega no pedido.", fonte="vendas", link="ped_lista")
def r_pedido_venda_atrasado(ctx):
    qs = PedidoVenda.objects.prefetch_related("itens").filter(situacao__in=["aberto", "producao"], previsao_entrega__lt=ctx.hoje)
    if ctx.vendedor:
        qs = qs.filter(vendedor=ctx.vendedor)
    rows = list(qs)
    if not rows:
        return None
    itens = [dict(numero=p.numero, cliente=p.cliente, previsao=p.previsao_entrega, dias=(ctx.hoje - p.previsao_entrega).days, valor=p.total) for p in rows]
    return PB.Resultado(f"{PB.plural(len(itens), 'pedido de venda atrasado', 'pedidos de venda atrasados')}",
                        "A previsão de entrega já passou e o pedido não foi faturado nem entregue.", itens,
                        [("numero", "Nº", "int"), ("cliente", "Cliente", "txt"), ("previsao", "Previsão", "data"), ("dias", "Dias de atraso", "int"),
                         ("valor", "Valor", "brl")], sum((i["valor"] for i in itens), Z))
