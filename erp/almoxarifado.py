"""Almoxarifado (Compras e estoque → Almoxarifado): uso e consumo que não está no Omie (peças, EPI, limpeza, ferramentas...).

Decisões (iguais às da Rainha): a saída é do almoxarife (ele entrega e dá a baixa; quem pediu confirma depois que recebeu,
sem travar a baixa). Item "sai direto do estoque" com saldo disponível: a solicitação vai direto para o almoxarifado
(reservado na hora), sem passar pelo comprador. Entrada sem pedido é permitida com motivo e fica sinalizada; sobra no
inventário também. Disponível = saldo − reservas abertas. Peça de manutenção: item ligado às máquinas onde serve; a saída
pode dizer a máquina.
Custo médio: recalculado em cada entrada com custo (média ponderada).
"""
from collections import defaultdict

from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from .seguro import voltar as voltar_seguro
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import planilhas as P
from . import problemas as PB
from .models import CAT_ITEM, ItemEstoque, Maquina, MovimentoAlmox, ReservaAlmox, Solicitacao
from .orcamentos import _dec
from .views import _data, mes_atual

Z = Decimal(0)


def saldos(ids=None):
    """{item_id: (saldo, reservado, disponível)}"""
    q = MovimentoAlmox.objects.all()
    r = ReservaAlmox.objects.filter(aberta=True)
    if ids is not None:
        q, r = q.filter(item_id__in=ids), r.filter(item_id__in=ids)
    s = dict(q.values_list("item_id").annotate(s=Sum("quantidade")))
    res = dict(r.values_list("item_id").annotate(s=Sum("quantidade")))
    out = {}
    for i in set(s) | set(res) | set(ids or []):
        a, b = s.get(i) or Z, res.get(i) or Z
        out[i] = (a, b, a - b)
    return out


def disponivel(item_id):
    return saldos([item_id]).get(item_id, (Z, Z, Z))[2]


def entrada(item, qt, user, custo=None, **kw):
    """Grava a entrada e recalcula o custo médio."""
    if custo:
        s = saldos([item.pk]).get(item.pk, (Z, Z, Z))[0]
        base = max(s, Z)
        item.custo_medio = ((base * (item.custo_medio or Z)) + qt * custo) / (base + qt) if base + qt else custo
        item.save(update_fields=["custo_medio"])
    return MovimentoAlmox.objects.create(item=item, tipo="entrada", quantidade=qt, custo_unit=custo, por=user, **kw)


def _quem(u):
    return u.get_full_name() or u.username


# ------------------------------------------------------------ telas
def estoque(request):
    q, cat, so = request.GET.get("q", "").strip(), request.GET.get("cat", ""), request.GET.get("so", "")
    itens = ItemEstoque.objects.filter(ativo=True).prefetch_related("maquinas")
    if q:
        itens = itens.filter(Q(descricao__icontains=q) | Q(codigo__icontains=q) | Q(codigo_fabricante__icontains=q) | Q(local__icontains=q))
    if cat:
        itens = itens.filter(categoria=cat)
    itens = list(itens)
    sd = saldos([i.pk for i in itens])
    for i in itens:
        i.saldo, i.reservado, i.disp = sd.get(i.pk, (Z, Z, Z))
        i.abaixo = i.estoque_minimo and i.disp < i.estoque_minimo
        i.valor = i.saldo * (i.custo_medio or Z)
    if so == "abaixo":
        itens = [i for i in itens if i.abaixo]
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Código": i.codigo, "Item": i.descricao, "Categoria": i.get_categoria_display(), "Unidade": i.unidade,
                                 "Saldo": i.saldo, "Reservado": i.reservado, "Disponível": i.disp, "Mínimo": i.estoque_minimo,
                                 "Custo médio": i.custo_medio, "Local": i.local} for i in itens], "almoxarifado")
    return render(request, "erp/alm_estoque.html", dict(
        titulo="Estoque de uso e consumo", itens=itens, q=q, cat=cat, so=so, CAT=CAT_ITEM, valor=sum((i.valor for i in itens), Z),
        abaixo=sum(1 for i in itens if i.abaixo), maquinas=Maquina.objects.filter(ativo=True)))


def item_form(request, pk=None):
    it = get_object_or_404(ItemEstoque, pk=pk) if pk else ItemEstoque()
    if request.method == "POST":
        it.codigo = request.POST.get("codigo", "").strip()[:40]
        it.descricao = request.POST.get("descricao", "").strip()[:200]
        it.unidade = request.POST.get("unidade", "un").strip()[:10] or "un"
        it.categoria = request.POST.get("categoria") if request.POST.get("categoria") in dict(CAT_ITEM) else "outros"
        it.estoque_minimo = _dec(request.POST.get("estoque_minimo"), Z)
        it.local = request.POST.get("local", "").strip()[:120]
        it.codigo_fabricante = request.POST.get("codigo_fabricante", "").strip()[:80]
        it.retirada_direta = bool(request.POST.get("retirada_direta"))
        it.ativo = bool(request.POST.get("ativo")) if pk else True
        if not it.descricao:
            messages.error(request, "Informe a descrição.")
        else:
            it.save()
            it.maquinas.set(Maquina.objects.filter(pk__in=request.POST.getlist("maquinas")))
            ini = _dec(request.POST.get("saldo_inicial"))
            if not pk and ini:
                entrada(it, ini, request.user, _dec(request.POST.get("custo")), motivo="Saldo inicial", sem_pedido=False)
            messages.success(request, f"Item {it.descricao} salvo.")
            return redirect("alm_estoque")
    return render(request, "erp/alm_item.html", dict(titulo="Item do almoxarifado" if pk else "Novo item do almoxarifado", it=it, CAT=CAT_ITEM,
                                                     maquinas=Maquina.objects.filter(ativo=True), sel=set(it.maquinas.values_list("pk", flat=True)) if pk else set()))


@require_POST
def movimentar(request):
    """Entrada sem pedido, saída avulsa ou devolução."""
    it = get_object_or_404(ItemEstoque, pk=request.POST.get("item"))
    tipo, qt = request.POST.get("tipo"), _dec(request.POST.get("quantidade"))
    if not qt or qt <= 0:
        messages.error(request, "Informe a quantidade.")
        return redirect(voltar_seguro(request, "alm_estoque"))
    kw = dict(pessoa=request.POST.get("pessoa", "")[:120], setor=request.POST.get("setor", "")[:80],
              maquina=Maquina.objects.filter(pk=request.POST.get("maquina") or None).first(), motivo=request.POST.get("motivo", "")[:200],
              nota_fiscal=request.POST.get("nota_fiscal", "")[:40])
    if tipo == "entrada":
        if not kw["motivo"]:
            messages.error(request, "Entrada sem pedido precisa de motivo.")
            return redirect(voltar_seguro(request, "alm_estoque"))
        entrada(it, qt, request.user, _dec(request.POST.get("custo")), sem_pedido=True, **kw)
        messages.success(request, f"Entrada de {qt} {it.unidade} de {it.descricao} (sem pedido, sinalizada).")
    elif tipo == "saida":
        if qt > disponivel(it.pk):
            messages.error(request, f"Disponível de {it.descricao}: {disponivel(it.pk)} {it.unidade}. A saída passa do disponível.")
            return redirect(voltar_seguro(request, "alm_estoque"))
        MovimentoAlmox.objects.create(item=it, tipo="saida", quantidade=-qt, custo_unit=it.custo_medio, por=request.user, **kw)
        messages.success(request, f"Saída de {qt} {it.unidade} de {it.descricao}.")
    elif tipo == "devolucao":
        MovimentoAlmox.objects.create(item=it, tipo="devolucao", quantidade=qt, custo_unit=it.custo_medio, por=request.user, **kw)
        messages.success(request, f"Devolução de {qt} {it.unidade} de {it.descricao}.")
    return redirect(voltar_seguro(request, "alm_estoque"))


def entregas(request):
    """Reservas abertas: o que já está separado e falta entregar para quem pediu."""
    res = list(ReservaAlmox.objects.filter(aberta=True).select_related("item", "solicitacao__solicitante").order_by("em"))
    por_sol = defaultdict(list)
    for r in res:
        por_sol[r.solicitacao].append(r)
    confirmar = Solicitacao.objects.filter(situacao="entregue").select_related("solicitante")[:50]
    return render(request, "erp/alm_entregas.html", dict(titulo="Entregas do almoxarifado", grupos=list(por_sol.items()), confirmar=confirmar))


@require_POST
def entregar(request, sol_pk):
    sol = get_object_or_404(Solicitacao, pk=sol_pk)
    with transaction.atomic():
        for r in sol.reservas.filter(aberta=True).select_related("item"):
            MovimentoAlmox.objects.create(item=r.item, tipo="saida", quantidade=-r.quantidade, custo_unit=r.item.custo_medio, solicitacao=sol,
                                          pessoa=request.POST.get("pessoa") or (sol.solicitante and _quem(sol.solicitante)) or "",
                                          setor=sol.setor, por=request.user, motivo=f"Solicitação {sol.numero}")
            r.aberta = False
            r.save()
        sol.situacao, sol.entregue_em = "entregue", timezone.now()
        sol.save()
    messages.success(request, f"Solicitação {sol.numero} entregue. Quem pediu confirma o recebimento na tela de solicitações.")
    return redirect("alm_entregas")


def movimentos(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    tipo, q, so = request.GET.get("tipo", ""), request.GET.get("q", "").strip(), request.GET.get("so", "")
    qs = MovimentoAlmox.objects.filter(data__range=(de, ate)).select_related("item", "maquina", "por", "solicitacao", "pedido")
    if tipo:
        qs = qs.filter(tipo=tipo)
    if q:
        qs = qs.filter(Q(item__descricao__icontains=q) | Q(pessoa__icontains=q) | Q(setor__icontains=q) | Q(maquina__descricao__icontains=q))
    if so == "sem_pedido":
        qs = qs.filter(sem_pedido=True)
    rows = list(qs[:1000])
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Data": m.data, "Item": m.item.descricao, "Tipo": m.get_tipo_display(), "Quantidade": m.quantidade,
                                 "Custo": m.custo_unit, "Pessoa": m.pessoa, "Setor": m.setor, "Máquina": m.maquina.descricao if m.maquina else "",
                                 "Motivo": m.motivo, "Sem pedido": "sim" if m.sem_pedido else ""} for m in rows], "almox-movimentos")
    saidas = [m for m in rows if m.quantidade < 0]
    por_setor = defaultdict(lambda: Z)
    por_maq = defaultdict(lambda: Z)
    for m in saidas:
        v = -m.quantidade * (m.custo_unit or Z)
        por_setor[m.setor or "(sem setor)"] += v
        if m.maquina:
            por_maq[m.maquina.descricao] += v
    return render(request, "erp/alm_movimentos.html", dict(
        titulo="Movimentações do almoxarifado", rows=rows, de=de, ate=ate, tipo=tipo, q=q, so=so, TIPOS=MovimentoAlmox._meta.get_field("tipo").choices,
        por_setor=sorted(por_setor.items(), key=lambda x: -x[1]), por_maq=sorted(por_maq.items(), key=lambda x: -x[1]),
        consumo=sum((-m.quantidade * (m.custo_unit or Z) for m in saidas), Z)))


def inventario(request):
    itens = list(ItemEstoque.objects.filter(ativo=True))
    sd = saldos([i.pk for i in itens])
    for i in itens:
        i.saldo = sd.get(i.pk, (Z, Z, Z))[0]
    if request.method == "POST":
        n = 0
        with transaction.atomic():
            for i in itens:
                contado = _dec(request.POST.get(f"c{i.pk}"))
                if contado is None or contado == i.saldo:
                    continue
                dif = contado - i.saldo
                MovimentoAlmox.objects.create(item=i, tipo="ajuste", quantidade=dif, custo_unit=i.custo_medio, por=request.user,
                                              motivo=(request.POST.get("motivo") or "Inventário")[:200], sem_pedido=dif > 0)
                n += 1
        messages.success(request, f"Inventário gravado: {n} item(ns) ajustado(s).")
        return redirect("alm_inventario")
    return render(request, "erp/alm_inventario.html", dict(titulo="Inventário do almoxarifado", itens=itens))


# ------------------------------------------------------------ Hoje, rotina e sino
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("alm_entregas", "Estoque", "Durante o dia", "Entregar o que está separado para as solicitações e dar a baixa.")
tarefa("alm_estoque", "Estoque", "Toda semana", "Ver os itens abaixo do mínimo e abrir solicitação de compra.")
tarefa("alm_inventario", "Estoque", "Todo mês", "Fazer o inventário do almoxarifado e gravar as diferenças.")


@fila
def f_entregas(user):
    if "Estoque" not in PB.areas_do_usuario(user):
        return None
    n = ReservaAlmox.objects.filter(aberta=True).values("solicitacao").distinct().count()
    return dict(titulo="Solicitações separadas para entregar", n=n, url=reverse("alm_entregas"))


@PB.regra("almox_abaixo_minimo", "Item do almoxarifado abaixo do mínimo", "Estoque", PB.ATENCAO,
          "Abra uma solicitação de compra para os itens abaixo do mínimo (Compras → Solicitações).", fonte="estoque", link="alm_estoque")
def r_almox_minimo(ctx):
    itens = list(ItemEstoque.objects.filter(ativo=True, estoque_minimo__gt=0))
    if not itens:
        return None
    sd = saldos([i.pk for i in itens])
    baixos = [dict(item=i.descricao, disp=sd.get(i.pk, (Z, Z, Z))[2], minimo=i.estoque_minimo, un=i.unidade) for i in itens
              if sd.get(i.pk, (Z, Z, Z))[2] < i.estoque_minimo]
    if not baixos:
        return None
    return PB.Resultado(f"{PB.plural(len(baixos), 'item do almoxarifado abaixo', 'itens do almoxarifado abaixo')} do mínimo",
                        "Disponível (saldo − reservado) menor que o estoque mínimo cadastrado.", baixos,
                        [("item", "Item", "txt"), ("disp", "Disponível", "int"), ("minimo", "Mínimo", "int"), ("un", "Unid.", "txt")],
                        None, extra=dict(sem_valor=True))
