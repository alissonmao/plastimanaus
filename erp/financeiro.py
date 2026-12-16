"""Telas do Financeiro: contas a receber/pagar, inadimplência, fluxo projetado, DRE e extrato."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q
from django.shortcuts import get_object_or_404, render

from . import calculos as C
from . import planilhas as P
from .models import FluxoCaixa, Venda
from .views import GRANULARIDADES, _data, js, lista_get, mes_atual

Z = Decimal(0)
FAIXAS_VENCIDO = [(1, 30, "1–30 dias"), (31, 60, "31–60 dias"), (61, 90, "61–90 dias"), (91, 10**6, "Mais de 90 dias")]
FAIXAS_AVENCER = [(0, 0, "Vence hoje"), (1, 7, "1–7 dias"), (8, 30, "8–30 dias"), (31, 60, "31–60 dias"), (61, 10**6, "Mais de 60 dias")]


def _base():
    return FluxoCaixa.objects.filter(Q(data_pagamento__gte=C.DATA_MINIMA_FLUXO) | Q(data_pagamento=None, data_emissao__gte=C.DATA_MINIMA_FLUXO))


def _faixa(dias, faixas):
    for ini, fim, nome in faixas:
        if ini <= dias <= fim:
            return nome
    return faixas[-1][2]


def data_ref(r):
    """Data que manda no título: no contas a pagar, a previsão de pagamento (se houver); no a receber, o vencimento."""
    if r.valor_conta < 0 and r.data_previsao:
        return r.data_previsao
    return r.vencimento


def _status(r, hoje):
    if r.quitado:
        return "quitado"
    if r.saldo_aberto <= 0:
        return "quitado"
    v = data_ref(r)
    # "Atrasado" do Omie segue o vencimento; no a pagar com previsão, vale a previsão
    if v < hoje or ((r.situacao or "").startswith("Atrasado") and not (r.valor_conta < 0 and r.data_previsao)):
        return "atrasado"
    if v == hoje:
        return "hoje"
    return "avencer"


def _so_digitos(s):
    return "".join(ch for ch in (s or "") if ch.isdigit())


def _nf(s):
    return _so_digitos(s).lstrip("0")


def preencher_vendedor(rows):
    """r.vend = vendedor do título; sem ele, o da venda (mesma nota fiscal) ou o da última venda para o cliente.
    r.vend_origem diz de onde veio, para a tela mostrar quando é deduzido."""
    falta = [r for r in rows if not r.vendedor]
    for r in rows:
        r.vend, r.vend_origem = r.vendedor or "", "" if r.vendedor else None
    if not falta:
        return rows
    por_nf, por_doc, por_nome = {}, {}, {}
    for nf, doc, cli, v in Venda.objects.exclude(vendedor=None).exclude(vendedor="").order_by("data").values_list("nota_fiscal", "cnpj_cpf", "cliente", "vendedor"):
        if nf:
            por_nf[_nf(nf)] = v
        if doc:
            por_doc[_so_digitos(doc)] = v
        por_nome[(cli or "").strip().upper()] = v
    for r in falta:
        v = por_nf.get(_nf(r.numero_documento)) if r.numero_documento else None
        if v:
            r.vend, r.vend_origem = v, "da nota fiscal"
            continue
        v = por_doc.get(_so_digitos(r.cnpj_cpf)) if r.cnpj_cpf else None
        v = v or por_nome.get((r.fornecedor or "").strip().upper())
        if v:
            r.vend, r.vend_origem = v, "da última venda para o cliente"
    return rows


# ===================================================================== Contas a receber / pagar
def contas(request, natureza):
    receber = natureza == "receber"
    hoje = date.today()
    qs = _base().filter(valor_conta__gt=0) if receber else _base().filter(valor_conta__lt=0)
    situacao = request.GET.get("situacao", "aberto")
    busca = request.GET.get("q", "").strip()
    cats, contas_sel = lista_get(request, "categoria"), lista_get(request, "conta")
    venc_de, venc_ate = _data(request.GET.get("de"), None), _data(request.GET.get("ate"), None)
    if busca:
        qs = qs.filter(Q(fornecedor__icontains=busca) | Q(numero_documento__icontains=busca) | Q(cnpj_cpf__icontains=busca))
    if cats:
        qs = qs.filter(categoria__in=cats)
    if contas_sel:
        qs = qs.filter(conta_corrente__in=contas_sel)
    todos = list(qs)
    for r in todos:
        r.ref = data_ref(r)
        r.st = _status(r, hoje)
        r.dias = (hoje - r.ref).days
    if venc_de or venc_ate:
        todos = [r for r in todos if (not venc_de or r.ref >= venc_de) and (not venc_ate or r.ref <= venc_ate)]
    filtro = {"aberto": lambda r: r.st != "quitado", "atrasado": lambda r: r.st == "atrasado", "hoje": lambda r: r.st == "hoje",
              "avencer": lambda r: r.st == "avencer", "quitado": lambda r: r.st == "quitado", "todos": lambda r: True}[situacao]
    rows = sorted((r for r in todos if filtro(r)), key=lambda r: (r.ref, r.fornecedor))
    if receber:
        preencher_vendedor(todos)
        vend_sel = lista_get(request, "vendedor")
        if vend_sel:
            rows = [r for r in rows if r.vend in vend_sel]
    # Clique nos cards: "7"/"30" = a vencer nos próximos N dias; "mes" = pago/recebido no mês
    janela = request.GET.get("janela", "")
    mes_ini = hoje.replace(day=1)
    if janela in ("7", "30"):
        n = int(janela)
        rows = [r for r in rows if r.st == "avencer" and -n <= r.dias < 0]
    elif janela == "mes":
        rows = sorted((r for r in todos if r.data_pagamento and r.data_pagamento >= mes_ini), key=lambda r: (r.data_pagamento, r.fornecedor), reverse=True)
    else:
        janela = ""
    if receber and vend_sel:
        rows = [r for r in rows if r.vend in vend_sel]
    if request.GET.get("exportar"):
        return P.xlsx_response([{
            **({} if receber else {"Previsão de pagamento": r.ref}), "Vencimento": r.vencimento, "Emissão": r.data_emissao, "Pagamento": r.data_pagamento,
            "Cliente/Fornecedor": r.fornecedor, "CNPJ/CPF": r.cnpj_cpf, "Documento": r.numero_documento, "Parcela": r.parcela,
            **({"Vendedor": r.vend} if receber else {}),
            "Categoria": r.categoria, "Grupo": r.grupo, "Conta": r.conta_corrente, "Situação": r.situacao,
            "Valor": abs(r.valor_conta), "Pago": abs(r.valor_pago), "Em aberto": r.saldo_aberto} for r in rows],
            "contas-a-receber" if receber else "contas-a-pagar")

    abertos = [r for r in todos if r.st != "quitado"]
    k = dict(aberto=sum((r.saldo_aberto for r in abertos), Z),
             atrasado=sum((r.saldo_aberto for r in abertos if r.st == "atrasado"), Z),
             qtd_atrasado=sum(1 for r in abertos if r.st == "atrasado"),
             hoje=sum((r.saldo_aberto for r in abertos if r.st == "hoje"), Z),
             prox7=sum((r.saldo_aberto for r in abertos if r.st == "avencer" and -7 <= r.dias < 0), Z),
             prox30=sum((r.saldo_aberto for r in abertos if r.st == "avencer" and -30 <= r.dias < 0), Z))
    k["quitado_mes"] = sum((abs(r.valor_pago) for r in todos if r.data_pagamento and r.data_pagamento >= mes_ini), Z)
    k["qtd"] = len(rows)
    k["total_lista"] = sum((abs(r.valor_pago) if situacao == "quitado" or janela == "mes" else r.saldo_aberto for r in rows), Z)

    aging = defaultdict(lambda: [0, Z])
    for r in abertos:
        if r.st == "atrasado":
            nome = "Vencido " + _faixa(max(r.dias, 1), FAIXAS_VENCIDO)
        else:
            nome = "A vencer: " + _faixa(-r.dias, FAIXAS_AVENCER)
        aging[nome][0] += 1
        aging[nome][1] += r.saldo_aberto
    ordem = ["Vencido " + f[2] for f in reversed(FAIXAS_VENCIDO)] + ["A vencer: " + f[2] for f in FAIXAS_AVENCER]
    aging = [(n, *aging[n]) for n in ordem if n in aging]

    por_pessoa = defaultdict(lambda: [Z, Z, 0])
    for r in abertos:
        p = por_pessoa[r.fornecedor]
        p[0] += r.saldo_aberto
        p[2] += 1
        if r.st == "atrasado":
            p[1] += r.saldo_aberto
    top = sorted(por_pessoa.items(), key=lambda x: -x[1][0])[:15]

    # Vencimentos nos próximos 60 dias (por semana)
    sem = defaultdict(lambda: Z)
    for r in abertos:
        if r.st != "atrasado" and r.ref <= hoje + timedelta(days=60):
            sem[C.chave_periodo(r.ref, "semana")] += r.saldo_aberto
    chaves = sorted(sem)

    filtros_qs = request.GET.copy()
    for c in ("situacao", "janela", "exportar"):
        filtros_qs.pop(c, None)
    if not receber:   # marca boleto e comprovantes na lista do contas a pagar
        from .boletos import anexos
        anexos(rows[:500])
    ctx = dict(vend_sel=lista_get(request, "vendedor") if receber else [], op_vendedores=sorted({r.vend for r in todos if r.vend}) if receber else [], janela=janela, filtros_qs=filtros_qs.urlencode(), titulo="Contas a receber" if receber else "Contas a pagar", receber=receber, k=k, rows=rows[:500],
               truncado=len(rows) > 500, situacao=situacao, q=busca, de=venc_de, ate=venc_ate, cats=cats, contas_sel=contas_sel,
               op_categorias=sorted({r.categoria for r in todos}), op_contas=sorted({r.conta_corrente for r in todos if r.conta_corrente}),
               aging=aging, top=top, hoje=hoje,
               sem_vencimento=not any(r.data_vencimento for r in todos),
               graf=js(dict(aging=dict(labels=[a[0] for a in aging], valores=[float(a[2]) for a in aging]),
                            semanas=dict(labels=[C.rotulo_periodo(c, "semana") for c in chaves], valores=[float(sem[c]) for c in chaves]))))
    return render(request, "erp/fin_contas.html", ctx)


def receber(request):
    return contas(request, "receber")


def pagar(request):
    return contas(request, "pagar")


def titulo(request, pk):
    r = get_object_or_404(FluxoCaixa, pk=pk)
    r.st = _status(r, date.today())
    if not r.receber:
        from .boletos import anexos, sugestoes_dda
        anexos([r])
        sugestoes_dda([r])
    outros = list(FluxoCaixa.objects.filter(fornecedor=r.fornecedor).exclude(pk=r.pk).order_by("-data_emissao")[:30])
    if r.receber:
        preencher_vendedor([r, *outros])
    return render(request, "erp/fin_titulo.html", dict(titulo="Título", r=r, outros=outros, voltar=request.get_full_path()))


def atrasados(request):
    """Inadimplência: títulos a receber vencidos por cliente e por faixa de atraso."""
    hoje = date.today()
    rows = [r for r in _base().filter(valor_conta__gt=0) if _status(r, hoje) == "atrasado"]
    for r in rows:
        r.dias = (hoje - r.vencimento).days
    por_cli = defaultdict(lambda: dict(valor=Z, qtd=0, mais_antigo=hoje, faixas=defaultdict(lambda: Z), cnpj=""))
    for r in rows:
        c = por_cli[r.fornecedor]
        c["valor"] += r.saldo_aberto
        c["qtd"] += 1
        c["mais_antigo"] = min(c["mais_antigo"], r.vencimento)
        c["faixas"][_faixa(max(r.dias, 1), FAIXAS_VENCIDO)] += r.saldo_aberto
        c["cnpj"] = r.cnpj_cpf or c["cnpj"]
    clientes = sorted(por_cli.items(), key=lambda x: -x[1]["valor"])
    total = sum((c["valor"] for _, c in clientes), Z)
    faixas = [f[2] for f in FAIXAS_VENCIDO]
    tot_faixa = {f: sum((c["faixas"][f] for _, c in clientes), Z) for f in faixas}
    # Taxa de inadimplência: vencido ÷ total a receber com vencimento até hoje (no ano)
    vencidos_total = sum((abs(r.valor_conta) for r in _base().filter(valor_conta__gt=0) if r.vencimento <= hoje), Z)
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Cliente": n, "CNPJ/CPF": c["cnpj"], "Títulos": c["qtd"], "Vencido": c["valor"],
                                 "Mais antigo": c["mais_antigo"], **{f: c["faixas"][f] for f in faixas}} for n, c in clientes],
                               "inadimplencia")
    return render(request, "erp/fin_atrasados.html", dict(
        titulo="Inadimplência", clientes=clientes, total=total, qtd=len(rows), faixas=faixas, tot_faixa=tot_faixa,
        taxa=(total / vencidos_total) if vencidos_total else None, hoje=hoje,
        graf=js(dict(labels=faixas, valores=[float(tot_faixa[f]) for f in faixas]))))


# ===================================================================== Fluxo de caixa projetado
def fluxo_projetado(request):
    hoje = date.today()
    g = request.GET.get("g", "semana")
    if g not in dict(GRANULARIDADES):
        g = "semana"
    abrir = request.GET.get("abrir", "")
    det = []  # lançamentos do período clicado: (tipo, título, valor, observação)
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    contas_sel = lista_get(request, "conta")
    qs = _base()
    if contas_sel:
        qs = qs.filter(conta_corrente__in=contas_sel)
    per = defaultdict(lambda: dict(ent=Z, sai=Z, ent_prev=Z, sai_prev=Z, atraso_rec=Z, atraso_pag=Z))
    for r in qs:
        if r.data_pagamento and de <= r.data_pagamento <= ate and r.valor_pago:
            k = C.chave_periodo(r.data_pagamento, g)
            e = per[k]
            if k == abrir:
                det.append(("Entrada realizada" if r.valor_pago > 0 else "Saída realizada", r, abs(r.valor_pago), f"pago em {r.data_pagamento:%d/%m/%Y}"))
            if r.valor_pago > 0:
                e["ent"] += r.valor_pago
            else:
                e["sai"] += -r.valor_pago
        aberto = r.saldo_aberto
        if aberto > 0:
            v = r.vencimento
            if v < hoje:  # atrasado: entra como previsto no período atual
                k = C.chave_periodo(hoje, g)
                e = per[k]
                e["atraso_rec" if r.receber else "atraso_pag"] += aberto
                if k == abrir:
                    det.append(("A receber (atrasado)" if r.receber else "A pagar (atrasado)", r, aberto, f"venceu em {v:%d/%m/%Y}"))
            elif v <= ate:
                k = C.chave_periodo(v, g)
                e = per[k]
                e["ent_prev" if r.receber else "sai_prev"] += aberto
                if k == abrir:
                    det.append(("A receber" if r.receber else "A pagar", r, aberto, f"vence em {v:%d/%m/%Y}"))
    chaves = sorted(per)
    acc = Z
    linhas = []
    for c in chaves:
        e = per[c]
        saldo = e["ent"] + e["ent_prev"] - e["sai"] - e["sai_prev"]
        acc += saldo
        linhas.append(dict(chave=c, label=C.rotulo_periodo(c, g), saldo=saldo, acumulado=acc, **e))
    tot = {k: sum((l[k] for l in linhas), Z) for k in ["ent", "sai", "ent_prev", "sai_prev", "atraso_rec", "atraso_pag"]}
    # Detalhe do período clicado, agrupado por tipo
    ORDEM_DET = ["Entrada realizada", "A receber", "A receber (atrasado)", "Saída realizada", "A pagar", "A pagar (atrasado)"]
    grupos = []
    for tipo in ORDEM_DET:
        itens = sorted((d for d in det if d[0] == tipo), key=lambda d: -d[2])
        if itens:
            grupos.append(dict(tipo=tipo, entrada=tipo.startswith(("Entrada", "A receber")), itens=itens, total=sum((d[2] for d in itens), Z)))
    filtros_qs = request.GET.copy()
    for c in ("abrir", "g"):
        filtros_qs.pop(c, None)
    return render(request, "erp/fin_fluxo.html", dict(
        abrir=abrir, abrir_label=C.rotulo_periodo(abrir, g) if abrir and abrir in per else "", det_grupos=grupos,
        det_ent=sum((x["total"] for x in grupos if x["entrada"]), Z), det_sai=sum((x["total"] for x in grupos if not x["entrada"]), Z),
        det_saldo=sum((x["total"] if x["entrada"] else -x["total"] for x in grupos), Z),
        visoes=[("dia", "Diário"), ("semana", "Semanal"), ("mes", "Mensal")],
        base_url=js("?g=" + g + ("&" + filtros_qs.urlencode() if filtros_qs else "") + "&abrir="),
        filtros_qs=filtros_qs.urlencode(),
        titulo="Fluxo de caixa projetado", linhas=linhas, tot=tot, g=g, granularidades=GRANULARIDADES, de=de, ate=ate,
        contas_sel=contas_sel, op_contas=sorted(set(_base().exclude(conta_corrente=None).values_list("conta_corrente", flat=True))),
        graf=js(dict(labels=[l["label"] for l in linhas], chaves=[l["chave"] for l in linhas],
                     ent=[float(l["ent"]) for l in linhas], sai=[float(-l["sai"]) for l in linhas],
                     ent_prev=[float(l["ent_prev"]) for l in linhas], sai_prev=[float(-l["sai_prev"]) for l in linhas],
                     acumulado=[float(l["acumulado"]) for l in linhas]))))


# ===================================================================== DRE gerencial
def dre(request):
    """Receitas e despesas por grupo/categoria e mês. Caixa = valor pago na data do pagamento;
    competência = valor do título na data de emissão."""
    regime = request.GET.get("regime", "caixa")
    ano = int("".join(ch for ch in request.GET.get("ano", "") if ch.isdigit()) or date.today().year)
    linhas = defaultdict(lambda: defaultdict(lambda: Z))  # (tipo, grupo, categoria) -> mes -> valor
    # Clique num valor: lançamentos daquela conta (tipo/grupo/categoria) e mês
    dt, dg, dc = request.GET.get("dt", ""), request.GET.get("dg"), request.GET.get("dc")
    try:
        dm = int(request.GET.get("dm") or 0)
    except ValueError:
        dm = 0
    detalhe = [] if dt else None
    for r in _base():
        if regime == "caixa":
            d, v = r.data_pagamento, r.valor_pago
        else:
            d, v = r.data_emissao, r.valor_conta
        if not d or d.year != ano or not v:
            continue
        tipo = "Receitas" if r.valor_conta > 0 else "Despesas"
        g, c = r.grupo or "(sem grupo)", r.categoria or "(sem)"
        linhas[(tipo, g, c)][d.month] += v
        if dt and (dt == "Resultado" or tipo == dt) and (dg is None or g == dg) and (dc is None or c == dc) and (not dm or d.month == dm):
            detalhe.append((r, d, v))
    meses = sorted({m for v in linhas.values() for m in v})
    estrutura = []
    resultado = defaultdict(lambda: Z)
    for tipo in ["Receitas", "Despesas"]:
        grupos = defaultdict(list)
        for (t, g, c), vals in linhas.items():
            if t == tipo:
                grupos[g].append((c, vals))
        tot_tipo = defaultdict(lambda: Z)
        blocos = []
        for g, cats in grupos.items():
            tot_g = defaultdict(lambda: Z)
            for _, vals in cats:
                for m, v in vals.items():
                    tot_g[m] += v
            cats_fmt = sorted(([c, [(m, vals.get(m, Z)) for m in meses], sum(vals.values(), Z)] for c, vals in cats), key=lambda x: abs(x[2]), reverse=True)
            blocos.append([g, [(m, tot_g.get(m, Z)) for m in meses], sum(tot_g.values(), Z), cats_fmt])
            for m, v in tot_g.items():
                tot_tipo[m] += v
        blocos.sort(key=lambda b: abs(b[2]), reverse=True)
        for m, v in tot_tipo.items():
            resultado[m] += v
        estrutura.append(dict(tipo=tipo, blocos=blocos, totais=[(m, tot_tipo.get(m, Z)) for m in meses], total=sum(tot_tipo.values(), Z)))
    res = [resultado.get(m, Z) for m in meses]
    rec = [v for _, v in estrutura[0]["totais"]]
    margem = [(r / x) if x else None for r, x in zip(res, rec)]
    anos = sorted({d.year for d in _base().exclude(data_pagamento=None).values_list("data_pagamento", flat=True)} | {date.today().year})
    det = None
    if detalhe is not None:
        detalhe.sort(key=lambda x: (-abs(x[2]), x[1]))
        partes = [p for p in (dt if dt != "Resultado" else "Receitas e despesas", dg, dc) if p]
        det = dict(titulo=" › ".join(partes) + f" · {C.MESES[dm - 1] if dm else 'ano todo'}/{ano}", itens=detalhe,
                   total=sum((x[2] for x in detalhe), Z), data_txt="pagamento" if regime == "caixa" else "emissão")
    return render(request, "erp/fin_dre.html", dict(
        det=det, sel=dict(dt=dt, dg=dg, dc=dc, dm=dm),
        titulo="DRE gerencial", estrutura=estrutura, meses=[C.MESES[m - 1] for m in meses], res=res, res_total=sum(res, Z),
        margem=margem, regime=regime, ano=ano, anos=anos,
        graf=js(dict(labels=[C.MESES[m - 1] for m in meses], rec=[float(x) for x in rec],
                     desp=[float(v) for _, v in estrutura[1]["totais"]], res=[float(x) for x in res]))))


# ===================================================================== Extrato por conta corrente
def extrato(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    conta = request.GET.get("conta", "")
    base = _base().exclude(data_pagamento=None).exclude(valor_pago=0)
    contas = sorted(set(base.exclude(conta_corrente=None).values_list("conta_corrente", flat=True)))
    resumo = []
    for c in contas:
        q = [r for r in base.filter(conta_corrente=c, data_pagamento__range=(de, ate))]
        ent = sum((r.valor_pago for r in q if r.valor_pago > 0), Z)
        sai = sum((-r.valor_pago for r in q if r.valor_pago < 0), Z)
        resumo.append(dict(conta=c, ent=ent, sai=sai, saldo=ent - sai, qtd=len(q)))
    movs = []
    if conta:
        acc = Z
        for r in base.filter(conta_corrente=conta, data_pagamento__range=(de, ate)).order_by("data_pagamento", "valor_pago"):
            acc += r.valor_pago
            movs.append((r, acc))
        if request.GET.get("exportar"):
            return P.xlsx_response([{"Data": r.data_pagamento, "Cliente/Fornecedor": r.fornecedor, "Categoria": r.categoria,
                                     "Documento": r.numero_documento, "Valor": r.valor_pago, "Acumulado": a} for r, a in movs],
                                   f"extrato-{conta}")
    return render(request, "erp/fin_extrato.html", dict(
        titulo="Extrato por conta", resumo=resumo, contas=contas, conta=conta, movs=movs, de=de, ate=ate,
        tot=dict(ent=sum((x["ent"] for x in resumo), Z), sai=sum((x["sai"] for x in resumo), Z))))
