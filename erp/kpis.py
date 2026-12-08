"""Relatórios e KPIs (Gestão → Relatórios e KPIs): clientes, produtos, financeiro, produção e saúde dos dados, mês a mês.

Fonte: Faturamento (Venda: notas do Omie + planilha, já cruzadas), Entradas e Saídas (FluxoCaixa), apontamentos e cadastros.
Regras (as mesmas da Rainha, adaptadas): base ativa = comprou nos 90 dias antes do início do mês; perdido = a última compra
completou 90 dias dentro do mês; reativado = voltou depois de mais de 90 dias; "caindo" = cliente regular (comprou em 2 dos
3 meses anteriores) que comprou menos de 60% da média desses meses (no mês corrente, pelo ritmo dos dias úteis).
Financeiro: pago pela data de pagamento, aberto pelo vencimento; transferência, rendimento, estorno e cancelado ficam fora.
Toda tela abre no mês atual e aceita ?mes=AAAA-MM e ?csv=1 (planilha da lista principal).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.shortcuts import render
from django.utils import timezone

from . import calculos as C
from . import planilhas as P
from . import problemas as PB
from .models import Apontamento, FluxoCaixa, Maquina, PedidoOmie, ProdutoOmie, SaldoContaOmie, Venda
from .views import js

Z = Decimal(0)
DIAS_INATIVO = 90


# ------------------------------------------------------------------ período
def mes_param(request):
    hoje = timezone.localdate()
    m = request.GET.get("mes", "")
    try:
        ini = date(int(m[:4]), int(m[5:7]), 1)
    except (ValueError, IndexError):
        ini = hoje.replace(day=1)
    fim = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return ini, fim, hoje


def mes_anterior(ini):
    return (ini - timedelta(days=1)).replace(day=1)


def dias_uteis(de, ate):
    """Segunda a sábado (a fábrica fatura no sábado)."""
    n, d = 0, de
    while d <= ate:
        if d.weekday() < 6:
            n += 1
        d += timedelta(days=1)
    return n


def opcoes_meses(hoje, n=18):
    out, d = [], hoje.replace(day=1)
    for _ in range(n):
        out.append((d.strftime("%Y-%m"), f"{C.MESES[d.month - 1]}/{d.year}"))
        d = mes_anterior(d)
    return out


def _ctx(request, titulo, ini, hoje, **kw):
    return dict(titulo=titulo, mes=ini.strftime("%Y-%m"), meses=opcoes_meses(hoje), rot_mes=f"{C.MESES[ini.month - 1]}/{ini.year}", **kw)


# ------------------------------------------------------------------ clientes
def calcular_clientes(vendas, ini, fim, hoje):
    """vendas = [(data, cliente, total, nota)]. Devolve indicadores e listas do mês."""
    fim_ef = min(fim, hoje)
    compras = defaultdict(list)  # cliente -> [(data, total)]
    for d, cli, tot, _ in vendas:
        compras[cli or "(sem cliente)"].append((d, tot or Z))
    for v in compras.values():
        v.sort()
    no_mes = {c: [x for x in v if ini <= x[0] <= fim] for c, v in compras.items()}
    compradores = {c for c, v in no_mes.items() if v}
    fat_cli = {c: sum((t for _, t in no_mes[c]), Z) for c in compradores}
    faturado = sum(fat_cli.values(), Z)
    notas = {(cli, nota) for d, cli, _, nota in vendas if ini <= d <= fim and nota}
    base_de = ini - timedelta(days=DIAS_INATIVO)
    base = {c for c, v in compras.items() if any(base_de <= d < ini for d, _ in v)}
    novos = sorted((c for c in compradores if compras[c][0][0] >= ini), key=lambda c: -fat_cli[c])
    reativados = []
    for c in compradores:
        primeira_mes = no_mes[c][0][0]
        antes = [d for d, _ in compras[c] if d < primeira_mes]
        if antes and (primeira_mes - antes[-1]).days > DIAS_INATIVO:
            reativados.append((c, antes[-1]))
    perdidos = []
    for c, v in compras.items():
        ate_fim = [d for d, _ in v if d <= fim_ef]
        if not ate_fim:
            continue
        ult = ate_fim[-1]
        vira = ult + timedelta(days=DIAS_INATIVO)
        if ini <= vira <= fim_ef:
            val = sum((t for d, t in v if ult - timedelta(days=DIAS_INATIVO) <= d <= ult), Z)
            perdidos.append((c, ult, val))
    perdidos.sort(key=lambda x: -x[2])
    ant = mes_anterior(ini)
    ant_fim = ini - timedelta(days=1)
    comp_ant = {c for c, v in compras.items() if any(ant <= d <= ant_fim for d, _ in v)}
    retencao = (len(comp_ant & compradores) / len(comp_ant)) if comp_ant else None
    # ABC
    ordem = sorted(compradores, key=lambda c: -fat_cli[c])
    abc, acc = {}, Z
    for c in ordem:
        acc += fat_cli[c]
        abc[c] = "A" if faturado and acc / faturado <= Decimal("0.80") else ("B" if faturado and acc / faturado <= Decimal("0.95") else "C")
    if ordem and abc[ordem[0]] != "A":
        abc[ordem[0]] = "A"
    # caindo
    meses3 = []
    d = ini
    for _ in range(3):
        d = mes_anterior(d)
        meses3.append((d, (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)))
    ritmo = Decimal(1)
    if ini <= hoje <= fim:
        tot_du, dec_du = dias_uteis(ini, fim), dias_uteis(ini, hoje)
        ritmo = Decimal(dec_du) / Decimal(tot_du) if tot_du else Decimal(1)
    caindo = []
    for c, v in compras.items():
        por_mes = [sum((t for dd, t in v if a <= dd <= b), Z) for a, b in meses3]
        if sum(1 for x in por_mes if x > 0) < 2:
            continue
        media = sum(por_mes, Z) / 3
        esperado = media * ritmo
        atual = fat_cli.get(c, Z)
        if esperado > 0 and atual < esperado * Decimal("0.6"):
            caindo.append((c, media, atual, (atual / esperado) if esperado else None))
    caindo.sort(key=lambda x: -(x[1] - x[2]))
    pos = len(base & compradores)
    return dict(
        compradores=len(compradores), faturado=faturado, ticket_cliente=(faturado / len(compradores)) if compradores else None,
        notas=len(notas), ticket_nota=(faturado / len(notas)) if notas else None, base=len(base), positivados=pos,
        positivacao=(pos / len(base)) if base else None, n_novos=len(novos), n_reativados=len(reativados), n_perdidos=len(perdidos),
        retencao=retencao, n_caindo=len(caindo),
        abc={k: sum(1 for c in compradores if abc[c] == k) for k in "ABC"},
        top=[(c, fat_cli[c], abc[c], (fat_cli[c] / faturado) if faturado else None) for c in ordem[:30]],
        novos=[(c, fat_cli[c]) for c in novos], reativados=sorted(reativados, key=lambda x: -fat_cli[x[0]]),
        perdidos=perdidos, caindo=caindo,
    )


def clientes(request):
    ini, fim, hoje = mes_param(request)
    vend = PB.vendedor_do_usuario(request.user) or request.GET.get("v", "")
    qs = Venda.objects.all()
    if vend:
        qs = qs.filter(vendedor=vend)
    vendas = list(qs.values_list("data", "cliente", "total", "nota_fiscal"))
    k = calcular_clientes(vendas, ini, fim, hoje)
    if request.GET.get("csv"):
        return P.xlsx_response([{"Cliente": c, "Faturado": v, "Curva": a, "Participação": p} for c, v, a, p in k["top"]], "kpi-clientes")
    # evolução de 12 meses
    serie, d = [], ini
    for _ in range(12):
        f = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        ms = [x for x in vendas if d <= x[0] <= f]
        serie.append((f"{C.MESES[d.month - 1]}/{str(d.year)[2:]}", float(sum((x[2] or Z for x in ms), Z)), len({x[1] for x in ms})))
        d = mes_anterior(d)
    serie.reverse()
    vendedores = [] if PB.vendedor_do_usuario(request.user) else sorted(v for v in Venda.objects.exclude(vendedor=None).exclude(vendedor="").values_list("vendedor", flat=True).distinct())
    return render(request, "erp/kpi_clientes.html", _ctx(request, "KPIs de clientes", ini, hoje, k=k, vend=vend, vendedores=vendedores,
                                                        graf=js(dict(labels=[s[0] for s in serie], fat=[s[1] for s in serie], cli=[s[2] for s in serie]))))


# ------------------------------------------------------------------ produtos
def produtos(request):
    ini, fim, hoje = mes_param(request)
    ant = mes_anterior(ini)
    linha = request.GET.get("linha", "")
    vend = PB.vendedor_do_usuario(request.user)
    qs = Venda.objects.filter(data__range=(ant, fim))
    if vend:
        qs = qs.filter(vendedor=vend)
    if linha:
        qs = qs.filter(linha=linha)
    agg = defaultdict(lambda: dict(fat=Z, kg=Z, qtd=Z, clientes=set(), ant=Z, linha=""))
    for d, prod, tot, kg, qtd, cli, lin, simp in qs.values_list("data", "produto", "total", "kg", "quantidade", "cliente", "linha", "produto_simplificado"):
        nome = simp or prod
        a = agg[nome]
        a["linha"] = lin
        if d >= ini:
            a["fat"] += tot or Z
            a["kg"] += kg or Z
            a["qtd"] += qtd or Z
            a["clientes"].add(cli)
        else:
            a["ant"] += tot or Z
    total = sum((a["fat"] for a in agg.values()), Z)
    total_cli = len({c for a in agg.values() for c in a["clientes"]})
    linhas, acc = [], Z
    for nome, a in sorted(agg.items(), key=lambda x: -x[1]["fat"]):
        if not a["fat"] and not a["ant"]:
            continue
        acc += a["fat"]
        curva = "A" if total and acc / total <= Decimal("0.80") else ("B" if total and acc / total <= Decimal("0.95") else "C")
        linhas.append(dict(nome=nome, linha=a["linha"], fat=a["fat"], kg=a["kg"], rs_kg=(a["fat"] / a["kg"]) if a["kg"] else None,
                           clientes=len(a["clientes"]), penetracao=(len(a["clientes"]) / total_cli) if total_cli else None,
                           part=(a["fat"] / total) if total else None, curva=curva if a["fat"] else "—",
                           var=((a["fat"] - a["ant"]) / a["ant"]) if a["ant"] else None))
    if request.GET.get("csv"):
        return P.xlsx_response([{"Produto": l["nome"], "Linha": l["linha"], "Faturado": l["fat"], "Kg": l["kg"], "R$/kg": l["rs_kg"],
                                 "Clientes": l["clientes"], "Curva": l["curva"], "Variação": l["var"]} for l in linhas], "kpi-produtos")
    kg_tot = sum((l["kg"] for l in linhas), Z)
    return render(request, "erp/kpi_produtos.html", _ctx(
        request, "KPIs de produtos", ini, hoje, linhas=linhas, total=total, kg_tot=kg_tot, rs_kg=(total / kg_tot) if kg_tot else None,
        n_prod=sum(1 for l in linhas if l["fat"]), linha=linha,
        op_linhas=sorted(x for x in Venda.objects.values_list("linha", flat=True).distinct() if x)))


# ------------------------------------------------------------------ financeiro
def _valido(r):
    cat, sit = C.sem_acento(r.categoria), C.sem_acento(r.situacao)
    return not (cat in PB.CATEGORIAS_FORA or "transfer" in cat or "cancel" in sit or "estorn" in sit)


def _media_dias(pares):
    tot = sum((v for _, v in pares), Z)
    return (sum((Decimal(d) * v for d, v in pares), Z) / tot) if tot else None


def calcular_financeiro(titulos, ini, fim, hoje, saldo, faturado):
    fim_ef = min(fim, hoje)
    pagos = [r for r in titulos if r.data_pagamento and ini <= r.data_pagamento <= fim and r.valor_pago]
    rec = [r for r in pagos if r.valor_pago > 0]
    pag = [r for r in pagos if r.valor_pago < 0]
    recebido = sum((r.valor_pago for r in rec), Z)
    pago = -sum((r.valor_pago for r in pag), Z)
    pmr = _media_dias([((r.data_pagamento - r.data_emissao).days, r.valor_pago) for r in rec])
    pmp = _media_dias([((r.data_pagamento - r.data_emissao).days, -r.valor_pago) for r in pag])
    rec_atraso = sum((r.valor_pago for r in rec if r.vencimento and r.data_pagamento > r.vencimento), Z)
    pag_atraso = -sum((r.valor_pago for r in pag if r.vencimento and r.data_pagamento > r.vencimento), Z)
    abertos = [r for r in titulos if not r.quitado and r.saldo_aberto > 0]
    a_rec = [r for r in abertos if r.receber]
    a_pag = [r for r in abertos if not r.receber]
    carteira = sum((r.saldo_aberto for r in a_rec), Z)
    vencido = sum((r.saldo_aberto for r in a_rec if r.vencimento < hoje), Z)
    pagar = sum((r.saldo_aberto for r in a_pag), Z)
    pagar_venc = sum((r.saldo_aberto for r in a_pag if r.vencimento < hoje), Z)
    rec30 = sum((r.saldo_aberto for r in a_rec if hoje <= r.vencimento <= hoje + timedelta(days=30)), Z)
    pag30 = sum((r.saldo_aberto for r in a_pag if hoje <= r.vencimento <= hoje + timedelta(days=30)), Z)
    du = dias_uteis(ini, fim_ef) if fim_ef >= ini else 0
    pago_dia = (pago / du) if du else None
    return dict(recebido=recebido, pago=pago, resultado=recebido - pago, faturado=faturado, pmr=pmr, pmp=pmp,
                rec_atraso=(rec_atraso / recebido) if recebido else None, pag_atraso=(pag_atraso / pago) if pago else None,
                carteira=carteira, vencido=vencido, inadimplencia=(vencido / carteira) if carteira else None,
                pagar=pagar, pagar_venc=pagar_venc, saldo=saldo,
                dias_caixa=(saldo / pago_dia) if saldo is not None and pago_dia else None,
                folga30=(saldo + rec30 - pagar_venc - pag30) if saldo is not None else None, rec30=rec30, pag30=pag30)


def financeiro(request):
    ini, fim, hoje = mes_param(request)
    titulos = [r for r in FluxoCaixa.objects.filter(data_emissao__gte=C.DATA_MINIMA_FLUXO) if _valido(r)]
    saldos = list(SaldoContaOmie.objects.filter(fluxo_caixa=True))
    saldo = sum((s.saldo for s in saldos), Z) if saldos else None
    faturado = Venda.objects.filter(data__range=(ini, fim)).aggregate(s=Sum("total"))["s"] or Z
    k = calcular_financeiro(titulos, ini, fim, hoje, saldo, faturado)
    serie, d = [], ini
    for _ in range(6):
        f = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        rec = sum((r.valor_pago for r in titulos if r.data_pagamento and d <= r.data_pagamento <= f and r.valor_pago > 0), Z)
        pag = -sum((r.valor_pago for r in titulos if r.data_pagamento and d <= r.data_pagamento <= f and r.valor_pago < 0), Z)
        serie.append((f"{C.MESES[d.month - 1]}/{str(d.year)[2:]}", rec, pag))
        d = mes_anterior(d)
    serie.reverse()
    return render(request, "erp/kpi_financeiro.html", _ctx(request, "KPIs financeiros", ini, hoje, k=k, serie=serie,
                                                          graf=js(dict(labels=[s[0] for s in serie], rec=[float(s[1]) for s in serie], pag=[float(s[2]) for s in serie]))))


# ------------------------------------------------------------------ produção
def producao(request):
    ini, fim, hoje = mes_param(request)
    ap = Apontamento.objects.filter(data__range=(ini, fim))
    a = ap.aggregate(ok=Sum("ok_kg"), apara=Sum("apara_kg"), alca=Sum("alca_kg"), borra=Sum("borra_kg"), mil=Sum("qtd_milheiro"), n=Count("id"))
    ok = a["ok"] or Z
    perdas = (a["apara"] or Z) + (a["alca"] or Z) + (a["borra"] or Z)
    vendido = Venda.objects.filter(data__range=(ini, fim)).aggregate(kg=Sum("kg"))["kg"] or Z
    por_setor = []
    for x in ap.values("maquina__familia__setor__nome").annotate(ok=Sum("ok_kg"), apara=Sum("apara_kg"), alca=Sum("alca_kg"), borra=Sum("borra_kg")).order_by("-ok"):
        p = (x["apara"] or Z) + (x["alca"] or Z) + (x["borra"] or Z)
        por_setor.append((x["maquina__familia__setor__nome"] or "(sem setor)", x["ok"] or Z, p, (p / ((x["ok"] or Z) + p)) if (x["ok"] or Z) + p else None))
    por_maq = []
    for x in ap.values("maquina__descricao").annotate(ok=Sum("ok_kg"), apara=Sum("apara_kg"), alca=Sum("alca_kg"), borra=Sum("borra_kg"), n=Count("id")).order_by("-ok"):
        p = (x["apara"] or Z) + (x["alca"] or Z) + (x["borra"] or Z)
        por_maq.append((x["maquina__descricao"], x["ok"] or Z, p, (p / ((x["ok"] or Z) + p)) if (x["ok"] or Z) + p else None, x["n"]))
    parados = ap.filter(ok_kg=0, apara_kg=0, alca_kg=0, borra_kg=0).count()
    return render(request, "erp/kpi_producao.html", _ctx(
        request, "KPIs de produção", ini, hoje, ok=ok, perdas=perdas, pct=(perdas / (ok + perdas)) if ok + perdas else None,
        milheiros=a["mil"] or Z, n=a["n"], parados=parados, vendido=vendido, cobertura=(vendido / ok) if ok else None,
        por_setor=por_setor, por_maq=por_maq))


# ------------------------------------------------------------------ saúde dos dados
def checagens(hoje=None):
    """O que está faltando ou errado e distorce os números: [(título, qtd, valor, onde corrigir, url)]."""
    hoje = hoje or timezone.localdate()
    d90, d365 = hoje - timedelta(days=90), hoje - timedelta(days=365)
    out = []
    v = Venda.objects.filter(data__gte=d90)
    sem_v = v.filter(vendedor__isnull=True) | v.filter(vendedor="")
    out.append(("Vendas sem vendedor (90 dias)", sem_v.count(), sem_v.aggregate(s=Sum("total"))["s"],
                "No Omie: cadastro do cliente → aba Vendedor, e no pedido.", "fat_vendedores"))
    sem_kg = v.filter(kg__isnull=True)
    out.append(("Itens vendidos sem peso (90 dias)", sem_kg.count(), sem_kg.aggregate(s=Sum("total"))["s"],
                "No Omie: peso líquido no cadastro do produto (sem peso, o R$/kg e o custo por kg ficam errados).", "est_produtos"))
    t = FluxoCaixa.objects.filter(data_emissao__gte=d365)
    sem_doc = t.filter(cnpj_cpf__isnull=True) | t.filter(cnpj_cpf="")
    out.append(("Títulos sem CNPJ/CPF (12 meses)", sem_doc.count(), None,
                "No Omie: CNPJ/CPF no cadastro do cliente ou fornecedor (o DDA e a conciliação casam pelo CNPJ).", "fin_pagar"))
    sem_cat = t.filter(categoria__in=["(sem)", ""])
    out.append(("Títulos sem categoria (12 meses)", sem_cat.count(), sem_cat.aggregate(s=Sum("valor_conta"))["s"],
                "No Omie: categoria no lançamento (sem ela a DRE e o custo operacional não classificam).", "fin_dre"))
    sem_venc = t.exclude(omie_codigo=None).filter(data_vencimento__isnull=True)
    out.append(("Títulos do Omie sem vencimento", sem_venc.count(), None, "Rodar a sincronização em Sistema → Integração Omie.", "omie"))
    out.append(("Produtos ativos sem peso no Omie", ProdutoOmie.objects.filter(inativo=False, peso_liquido=0).count(), None,
                "No Omie: peso líquido no cadastro do produto.", "est_produtos"))
    ap = Apontamento.objects.filter(data__gte=hoje - timedelta(days=30))
    sem_op = ap.filter(op__isnull=True) | ap.filter(op="")
    out.append(("Apontamentos sem OP (30 dias)", sem_op.count(), None, "No apontamento: informar a OP.", "apontamentos"))
    out.append(("Máquinas ativas sem capacidade", Maquina.objects.filter(ativo=True, capacidade_kg_h__isnull=True).count(), None,
                "Cadastros → Máquinas: capacidade em kg/h (sem ela a utilização não é calculada).", None))
    ped = PedidoOmie.objects.atuais(hoje).filter(vendedor="")
    out.append(("Pedidos atuais sem vendedor", ped.count(), ped.aggregate(s=Sum("valor_total"))["s"],
                "No Omie: vendedor no pedido.", "fat_pedidos"))
    return out


def saude(request):
    from django.urls import reverse
    linhas = []
    for titulo, n, valor, onde, rota in checagens():
        url = None
        if rota:
            try:
                url = reverse(rota)
            except Exception:
                url = None
        if rota is None:
            url = "/cadastros/maquinas/"
        linhas.append(dict(titulo=titulo, n=n, valor=valor, onde=onde, url=url))
    return render(request, "erp/kpi_saude.html", dict(titulo="Saúde dos dados", linhas=linhas, ok=sum(1 for l in linhas if not l["n"])))
