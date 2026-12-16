"""Custos (Financeiro → Custos): custo operacional por kg, painel de margem e classificação das contas.

Custo operacional do mês = o que foi PAGO no mês (data de pagamento) nas contas a pagar do Omie, por categoria, classificado:
  - Fábrica: mão de obra da produção, energia, manutenção, insumos da produção, água, gás;
  - Despesas da empresa: administrativo, comercial, logística, impostos sobre a operação, financeiras;
  - Matéria-prima e embalagem: fica fora do operacional (entra no custo do produto pelo consumo);
  - Fora do custo: investimento, empréstimo, transferência, distribuição de lucro.
  Mais depreciação e provisão de 13º/férias (Custos → parâmetros), somadas à fábrica.
Categoria sem classificação: a classe é sugerida pelo nome (o financeiro confere e salva em Classificação das contas).
Custo por kg = (fábrica + despesas) ÷ kg OK do mês (da extrusão, por padrão, para não contar duas vezes a bobina que vira
sacola no corte). O valor usado no custo dos produtos e no orçamento é a média dos últimos 3 meses fechados (soma dos custos
÷ soma dos kg), para a folha paga num mês não fazer o custo pular. Matéria-prima por kg = matéria-prima paga ÷ kg no mesmo
período. Preço sugerido = custo ÷ (1 − margem alvo).
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.models import Sum
from django.shortcuts import redirect, render

from . import calculos as C
from . import problemas as PB
from .models import CLASSES_CUSTO, Apontamento, CustoClasse, CustoConfig, FluxoCaixa, Venda

Z = Decimal(0)
CEM = Decimal(100)
NOMES = dict(CLASSES_CUSTO)
PALAVRAS = [
    ("materia_prima", ("MATERIA PRIMA", "RESINA", "POLIETILENO", "PIGMENTO", "MASTER", "ADITIVO", "EMBALAG", "TUBETE", "CAIXA DE PAPELAO")),
    ("fora", ("EMPREST", "FINANCIAMENTO", "INVESTIM", "TRANSFER", "IMOBILIZ", "DISTRIBUI", "LUCRO", "AQUISICAO", "COMPRA DE MAQ",
              "COMPRA DE VEIC", "APLICACAO", "CONSORCIO", "ESTORNO", "ADIANTAMENTO A SOCIO")),
    ("fabrica", ("ENERGIA", "MANUTEN", "PECA", "SALARI", "FOLHA", "FGTS", "INSS", "AGUA", "GAS", "OLEO", "FERRAMENT", "EPI",
                 "PRODUC", "SEGURANCA DO TRAB", "MAQUINA", "LUBRIFIC", "FACA", "CLICHE", "HORA EXTRA", "FERIAS", "13", "RESCIS",
                 "VALE TRANSPORTE", "ALIMENTACAO", "REFEICAO")),
]


def sugerir(categoria):
    n = C.sem_acento(categoria or "").upper()
    for classe, palavras in PALAVRAS:
        if any(p in n for p in palavras):
            return classe
    return "despesas"


def _valido(r):
    cat, sit = C.sem_acento(r.categoria), C.sem_acento(r.situacao)
    return not ("cancel" in sit or "estorn" in sit or cat in PB.CATEGORIAS_FORA)


def limites(m):
    ini = date(int(m[:4]), int(m[5:7]), 1)
    return ini, (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def kg_produzido(ini, fim, base="extrusao"):
    """Kg OK do período. Base extrusão: só os setores de extrusão; sem apontamento de extrusão no período, todos os setores."""
    qs = Apontamento.objects.filter(data__range=(ini, fim))
    if base == "extrusao":
        kg = qs.filter(maquina__familia__setor__processo="extrusao").aggregate(s=Sum("ok_kg"))["s"]
        if kg:
            return kg
    return qs.aggregate(s=Sum("ok_kg"))["s"] or Z


def calcular(m, cfg=None, classes=None):
    """Custo operacional do mês m ("2026-11")."""
    cfg = cfg or CustoConfig.atual()
    classes = classes if classes is not None else {c.categoria: c for c in CustoClasse.objects.all()}
    ini, fim = limites(m)
    por_cat = defaultdict(lambda: [Z, 0])
    for r in FluxoCaixa.objects.filter(data_pagamento__range=(ini, fim), valor_pago__lt=0):
        if not _valido(r):
            continue
        a = por_cat[r.categoria or "(sem categoria)"]
        a[0] += -r.valor_pago
        a[1] += 1
    tot = {k: Z for k in NOMES}
    linhas = []
    for cat, (v, n) in sorted(por_cat.items(), key=lambda x: -x[1][0]):
        c = classes.get(cat)
        classe = c.classe if c else sugerir(cat)
        pct = (c.pct_fabrica if c else CEM) / CEM
        if classe == "fabrica" and pct < 1:
            tot["fabrica"] += v * pct
            tot["despesas"] += v * (1 - pct)
        else:
            tot[classe] += v
        linhas.append(dict(categoria=cat, n=n, valor=v, classe=classe, classe_rot=NOMES[classe], conferida=bool(c),
                           pct=c.pct_fabrica if c else CEM))
    tot["fabrica"] += cfg.depreciacao + cfg.provisao
    kg = kg_produzido(ini, fim, cfg.base_kg)
    op = tot["fabrica"] + tot["despesas"]
    return dict(mes=m, ini=ini, kg=kg, fabrica=tot["fabrica"], despesas=tot["despesas"], materia_prima=tot["materia_prima"],
                fora=tot["fora"], operacional=op, por_kg=(op / kg) if kg else None, fabrica_kg=(tot["fabrica"] / kg) if kg else None,
                despesas_kg=(tot["despesas"] / kg) if kg else None, mp_kg=(tot["materia_prima"] / kg) if kg else None,
                depreciacao=cfg.depreciacao, provisao=cfg.provisao, contas=linhas, sem_conferir=sum(1 for x in linhas if not x["conferida"]))


def meses_fechados(n, hoje=None):
    d = (hoje or date.today()).replace(day=1)
    out = []
    for _ in range(n):
        d = (d - timedelta(days=1)).replace(day=1)
        out.append(d.strftime("%Y-%m"))
    return out


def media(cfg=None, hoje=None):
    """Média dos últimos N meses FECHADOS (soma dos custos ÷ soma dos kg)."""
    cfg = cfg or CustoConfig.atual()
    classes = {c.categoria: c for c in CustoClasse.objects.all()}
    meses = [calcular(m, cfg, classes) for m in meses_fechados(cfg.meses_media, hoje)]
    kg = sum((x["kg"] for x in meses), Z)
    op = sum((x["operacional"] for x in meses), Z)
    mp = sum((x["materia_prima"] for x in meses), Z)
    return dict(meses=meses, kg=kg, operacional=op, por_kg=(op / kg) if kg else None, mp_kg=(mp / kg) if kg else None,
                total_kg=((op + mp) / kg) if kg else None,
                fabrica_kg=(sum((x["fabrica"] for x in meses), Z) / kg) if kg else None,
                despesas_kg=(sum((x["despesas"] for x in meses), Z) / kg) if kg else None, margem=cfg.margem)


def limpar_custo_kg():
    """Apaga o custo por kg guardado (o geral e o de cada empresa)."""
    from .empresas import lista
    cache.delete_many(["custo-kg-em-uso"] + [f"custo-kg-em-uso-emp{i}" for i, _ in lista()])


def custo_kg_em_uso():
    """{'op_kg', 'mp_kg', 'total_kg', 'margem'} para o orçamento e o painel (guardado por 10 minutos)."""
    from .empresas import sufixo
    chave = f"custo-kg-em-uso{sufixo()}"
    v = cache.get(chave)
    if v is None:
        md = media()
        total = (md["por_kg"] or Z) + (md["mp_kg"] or Z) if (md["por_kg"] or md["mp_kg"]) else None
        v = dict(op_kg=md["por_kg"], mp_kg=md["mp_kg"], total_kg=total, margem=md["margem"])
        cache.set(chave, v, 600)
    return v


def preco_sugerido(custo, margem_pct):
    if custo is None:
        return None
    m = Decimal(margem_pct) / CEM
    return custo / (1 - m) if m < 1 else None


# ------------------------------------------------------------ telas
def _so_admin(request):
    if not (request.user.is_staff or "Financeiro" in PB.areas_do_usuario(request.user)):
        raise PermissionDenied


def operacional(request):
    _so_admin(request)
    hoje = date.today()
    cfg = CustoConfig.atual()
    m = request.GET.get("mes") or hoje.strftime("%Y-%m")
    try:
        limites(m)
    except (ValueError, IndexError):
        m = hoje.strftime("%Y-%m")
    if request.method == "POST" and request.user.is_staff:
        for campo in ("margem", "depreciacao", "provisao"):
            try:
                setattr(cfg, campo, Decimal((request.POST.get(campo) or "0").replace(".", "").replace(",", ".")))
            except Exception:
                messages.error(request, f"Valor inválido em {campo}.")
                return redirect(request.get_full_path())
        cfg.meses_media = max(1, min(12, int(request.POST.get("meses_media") or 3)))
        cfg.base_kg = request.POST.get("base_kg") if request.POST.get("base_kg") in ("extrusao", "todos") else "extrusao"
        cfg.save()
        limpar_custo_kg()
        messages.success(request, "Parâmetros salvos.")
        return redirect(request.get_full_path())
    c = calcular(m, cfg)
    md = media(cfg)
    opcoes, d = [], hoje.replace(day=1)
    for _ in range(12):
        opcoes.append((d.strftime("%Y-%m"), f"{C.MESES[d.month - 1]}/{d.year}"))
        d = (d - timedelta(days=1)).replace(day=1)
    return render(request, "erp/custo_operacional.html", dict(
        titulo="Custo operacional", c=c, md=md, cfg=cfg, mes=m, meses=opcoes,
        sugerido_op=preco_sugerido((md["por_kg"] or Z) + (md["mp_kg"] or Z) if md["por_kg"] else None, cfg.margem)))


def painel(request):
    """Kg produzido × vendido, custo e preço por kg e margem, mês a mês e por produto (no mês escolhido)."""
    _so_admin(request)
    hoje = date.today()
    cfg = CustoConfig.atual()
    classes = {c.categoria: c for c in CustoClasse.objects.all()}
    meses = []
    d = hoje.replace(day=1)
    for _ in range(6):
        m = d.strftime("%Y-%m")
        c = calcular(m, cfg, classes)
        ini, fim = limites(m)
        v = Venda.objects.filter(data__range=(ini, fim)).aggregate(t=Sum("total"), kg=Sum("kg"))
        preco = (v["t"] / v["kg"]) if v["kg"] else None
        custo = ((c["por_kg"] or Z) + (c["mp_kg"] or Z)) if c["por_kg"] is not None else None
        meses.append(dict(mes=f"{C.MESES[ini.month - 1]}/{str(ini.year)[2:]}", kg=c["kg"], vendido=v["kg"] or Z, receita=v["t"] or Z,
                          op_kg=c["por_kg"], mp_kg=c["mp_kg"], custo_kg=custo, preco_kg=preco,
                          margem=((preco - custo) / preco) if preco and custo is not None else None))
        d = (d - timedelta(days=1)).replace(day=1)
    meses.reverse()
    em_uso = custo_kg_em_uso()
    ini = hoje.replace(day=1) - timedelta(days=90)
    prods = defaultdict(lambda: [Z, Z, set()])
    for nome, simp, t, kg, cli in Venda.objects.filter(data__gte=ini).values_list("produto", "produto_simplificado", "total", "kg", "cliente"):
        p = prods[simp or nome]
        p[0] += t or Z
        p[1] += kg or Z
        p[2].add(cli)
    linhas = []
    custo = em_uso["total_kg"]
    for nome, (t, kg, clis) in sorted(prods.items(), key=lambda x: -x[1][0]):
        if not kg:
            continue
        preco = t / kg
        linhas.append(dict(nome=nome, receita=t, kg=kg, preco_kg=preco, clientes=len(clis),
                           margem=((preco - custo) / preco) if custo is not None else None,
                           sugerido=preco_sugerido(custo, cfg.margem)))
    return render(request, "erp/custo_painel.html", dict(titulo="Painel de custos", meses=meses, linhas=linhas[:80], em_uso=em_uso, cfg=cfg))


def classificacao(request):
    _so_admin(request)
    hoje = date.today()
    ini = hoje - timedelta(days=365)
    tot = defaultdict(lambda: [Z, 0])
    for cat, v in FluxoCaixa.objects.filter(data_pagamento__gte=ini, valor_pago__lt=0).values_list("categoria", "valor_pago"):
        a = tot[cat or "(sem categoria)"]
        a[0] += -v
        a[1] += 1
    classes = {c.categoria: c for c in CustoClasse.objects.all()}
    if request.method == "POST":
        if not request.user.is_staff:
            raise PermissionDenied
        n = 0
        for cat in tot:
            k = request.POST.get(f"c::{cat}")
            if k not in NOMES:
                continue
            try:
                pct = Decimal((request.POST.get(f"p::{cat}") or "100").replace(",", "."))
            except Exception:
                pct = CEM
            CustoClasse.objects.update_or_create(categoria=cat, defaults=dict(classe=k, pct_fabrica=max(Z, min(CEM, pct)), por=request.user))
            n += 1
        limpar_custo_kg()
        messages.success(request, f"{n} categorias salvas.")
        return redirect("custo_classificacao")
    linhas = [dict(categoria=cat, valor=v, n=n, classe=(classes[cat].classe if cat in classes else sugerir(cat)),
                   pct=classes[cat].pct_fabrica if cat in classes else CEM, conferida=cat in classes)
              for cat, (v, n) in sorted(tot.items(), key=lambda x: -x[1][0])]
    return render(request, "erp/custo_classificacao.html", dict(titulo="Classificação das contas", linhas=linhas, classes=CLASSES_CUSTO,
                                                                 sem=sum(1 for l in linhas if not l["conferida"])))


# ------------------------------------------------------------ rotina e sino
from .rotina import tarefa  # noqa: E402

tarefa("custo_operacional", "Financeiro", "Todo mês", "Fechar o custo operacional do mês e conferir o custo por kg.")
tarefa("custo_classificacao", "Financeiro", "Todo mês", "Classificar as categorias novas do Omie (fábrica, despesas, matéria-prima ou fora).")


@PB.regra("custo_sem_classe", "Categorias pagas sem classificação no custo", "Financeiro", PB.SABER,
          "Em Financeiro → Custos → Classificação das contas, escolha a classe de cada categoria e salve.", fonte="financeiro",
          link="custo_classificacao")
def r_custo_sem_classe(ctx):
    ini = ctx.hoje - timedelta(days=90)
    cats = set(FluxoCaixa.objects.filter(data_pagamento__gte=ini, valor_pago__lt=0).values_list("categoria", flat=True))
    sem = sorted(c for c in cats - set(CustoClasse.objects.values_list("categoria", flat=True)) if c)
    if not sem:
        return None
    itens = [dict(categoria=c, sugerida=NOMES[sugerir(c)]) for c in sem]
    return PB.Resultado(f"{PB.plural(len(itens), 'categoria sem classificação', 'categorias sem classificação')} no custo operacional",
                        "O sistema está usando a classe sugerida pelo nome; confira para o custo por kg ficar certo.", itens,
                        [("categoria", "Categoria", "txt"), ("sugerida", "Sugerida", "txt")], None, extra=dict(sem_valor=True))
