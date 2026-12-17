import json
from collections import defaultdict
from decimal import Decimal
from datetime import date, timedelta

from django import forms
from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from . import calculos as C
from . import planilhas as P
from .models import (Apontamento, Cliente, Cor, FluxoCaixa, Maquina, Medida, MetaVendedor, OrdemProducao, Produto,
                     Setor, TipoSacola, Turno, Venda, VendaPlasti)
from .cadastros import CADASTROS

GRANULARIDADES = [("dia", "Dia"), ("semana", "Semana"), ("mes", "Mês"), ("trimestre", "Trimestre"), ("ano", "Ano")]


def _data(s, padrao):
    try:
        return date.fromisoformat(s) if s else padrao
    except ValueError:
        return padrao


def mes_atual(hoje=None):
    """Padrão de todas as telas e relatórios: do dia 1 ao último dia do mês atual."""
    hoje = hoje or date.today()
    ini = hoje.replace(day=1)
    return ini, (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def periodo(request, modelo, campo, padrao_dias=None):
    """Lê ?de=&ate=; sem filtro abre no mês atual."""
    ini_padrao, fim_padrao = mes_atual()
    de = _data(request.GET.get("de"), ini_padrao)
    ate = _data(request.GET.get("ate"), fim_padrao)
    if de > ate:
        de, ate = ate, de
    return de, ate


def lista_get(request, nome):
    return [v for v in request.GET.getlist(nome) if v]


def js(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


# ===================================================================== Produção
def _lookups():
    return dict(turnos=list(Turno.objects.all()),
                maquinas=list(Maquina.objects.select_related("familia__setor")),
                produtos=list(Produto.objects.all()), cores=list(Cor.objects.all()),
                tipos=list(TipoSacola.objects.all()))


def _op_cliente():
    return {o.numero.strip(): o.cliente.nome for o in OrdemProducao.objects.select_related("cliente")}


def _linhas_producao(request, padrao_dias=6):
    de, ate = periodo(request, Apontamento, "data", padrao_dias)
    qs = (Apontamento.objects.filter(data__range=(de, ate))
          .select_related("turno", "maquina__familia__setor", "produto", "cor", "tipo_sacola"))
    setores = lista_get(request, "setor")
    maquinas = lista_get(request, "maquina")
    turnos = lista_get(request, "turno")
    produtos = lista_get(request, "produto")
    if setores:
        qs = qs.filter(maquina__familia__setor_id__in=setores)
    if maquinas:
        qs = qs.filter(maquina_id__in=maquinas)
    if turnos:
        qs = qs.filter(turno_id__in=turnos)
    if produtos:
        qs = qs.filter(produto_id__in=produtos)
    linhas = C.enriquecer(qs, _op_cliente())
    filtros = dict(de=de, ate=ate, setores=setores, maquinas=maquinas, turnos=turnos, produtos=produtos,
                   op_setores=Setor.objects.filter(ativo=True), op_maquinas=Maquina.objects.filter(ativo=True),
                   op_turnos=Turno.objects.filter(ativo=True), op_produtos=Produto.objects.filter(ativo=True))
    return linhas, filtros


AP_COLS = ["data", "turno_id", "turno", "maquina_id", "maquina", "maquinaCodigo", "familia", "setor", "processo", "produto", "cor", "tipo",
           "cliente", "op", "ok", "apara", "alca", "borra", "perdas", "total", "qtd_milheiro", "cap", "horasDisp", "horasOk", "horasPerdas",
           "horasTrab", "largura_mm", "descricao"]
AP_NUM = {"ok", "apara", "alca", "borra", "perdas", "total", "qtd_milheiro", "cap", "horasDisp", "horasOk", "horasPerdas", "horasTrab", "largura_mm"}


def dashboard(request):
    """Chão de Fábrica - Produção: igual ao Lovable. O período vem da URL; os outros filtros e os gráficos rodam no navegador."""
    de, ate = _data(request.GET.get("de"), mes_atual()[0]), _data(request.GET.get("ate"), mes_atual()[1])
    if de > ate:
        de, ate = ate, de
    qs = (Apontamento.objects.filter(data__range=(de, ate)).order_by("data", "created_at")
          .select_related("turno", "maquina__familia__setor", "produto", "cor", "tipo_sacola"))
    linhas = C.enriquecer(qs, _op_cliente())
    rows = [dict(data=l.a.data.isoformat(), turno_id=str(l.a.turno_id), turno=l.turno, maquina_id=str(l.a.maquina_id), maquina=l.maquina,
                 maquinaCodigo=l.maquina_codigo, familia=l.familia, setor=l.setor, processo=l.processo, produto=l.produto, cor=l.cor, tipo=l.tipo,
                 cliente=l.cliente, op=l.a.op, ok=l.ok, apara=l.apara, alca=l.alca, borra=l.borra, perdas=l.perdas, total=l.total,
                 qtd_milheiro=C.f(l.a.qtd_milheiro), cap=l.cap, horasDisp=l.horas_disp, horasOk=l.horas_ok, horasPerdas=l.horas_perdas,
                 horasTrab=l.horas_trab, largura_mm=(C.f(l.a.largura_mm) if l.a.largura_mm is not None else None), descricao=l.descricao)
            for l in linhas]
    maquinas = Maquina.objects.select_related("familia__setor")
    look = dict(
        setores=[dict(nome=s.nome, processo=s.processo) for s in Setor.objects.all().order_by("nome")],
        maquinas=[dict(id=str(m.pk), descricao=m.descricao, codigo=m.codigo, ativo=m.ativo, cap=C.f(m.capacidade_kg_h) if m.capacidade_kg_h else None,
                       setor=m.familia.setor.nome, processo=m.familia.setor.processo) for m in maquinas],
        turnos=[dict(id=str(t.pk), codigo=t.codigo, horas=t.horas) for t in Turno.objects.all().order_by("codigo")],
        clientes=list(Cliente.objects.order_by("nome").values_list("nome", flat=True)),
        cores=list(Cor.objects.order_by("nome").values_list("nome", flat=True)),
        tipos=list(TipoSacola.objects.order_by("created_at").values_list("nome", flat=True)),
        larguras=[C.f(v) for v in Medida.objects.filter(tipo="largura").values_list("valor", flat=True)],
    )
    ctx = dict(titulo="Chão de Fábrica - Produção", de=de, ate=ate, n_apont=len(rows),
               dados=dict(rows=empacotar(rows, AP_COLS, AP_NUM), look=look, de=de.isoformat(), ate=ate.isoformat()))
    return render(request, "erp/dashboard.html", ctx)


class ApontamentoForm(forms.ModelForm):
    class Meta:
        model = Apontamento
        exclude = ["created_by"]
        widgets = {"data": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "observacao": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["maquina"].queryset = Maquina.objects.filter(ativo=True)
        self.fields["turno"].queryset = Turno.objects.filter(ativo=True)
        # Largura, comprimento e espessura: lista das medidas ativas (Cadastros > Medidas)
        chave = lambda v: format(Decimal(v).normalize(), "f")  # noqa: E731
        for campo, tipo, casas in [("largura_mm", "largura", 0), ("comprimento_mm", "comprimento", 0), ("espessura_mm", "espessura", 4)]:
            antigo = self.fields[campo]
            valores = list(Medida.objects.filter(tipo=tipo, ativo=True).values_list("valor", flat=True))
            atual = getattr(self.instance, campo, None)
            if atual is not None and chave(atual) not in {chave(v) for v in valores}:
                valores = sorted(valores + [atual])
            rot = lambda v: f"{Decimal(v):,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")  # noqa: E731
            self.fields[campo] = forms.TypedChoiceField(
                label=antigo.label, required=False, coerce=Decimal, empty_value=None,
                choices=[("", "—")] + [(chave(v), rot(v)) for v in valores])
            if atual is not None:
                self.initial[campo] = chave(atual)


def apontamentos(request):
    linhas, filtros = _linhas_producao(request)
    if request.GET.get("exportar"):
        return P.xlsx_response([_exportar_ap(l) for l in linhas], "apontamentos")
    return render(request, "erp/apontamentos.html", dict(
        titulo="Apontamentos", linhas=list(reversed(linhas)), tot=C.totalizar(linhas), filtros=filtros))


def _exportar_ap(r):
    pct = lambda n: (n / r.total) if r.total else None  # noqa: E731
    a = r.a
    return {"Data": a.data, "Dia Semana": C.DIAS_SEMANA[a.data.weekday()], "Turno": r.turno, "Setor": r.setor,
            "Família": r.familia, "Código máquina": r.maquina_codigo, "Máquina": r.maquina, "Produto": r.produto,
            "Cor": r.cor, "Tipo": r.tipo, "Largura mm": a.largura_mm, "Comprimento mm": a.comprimento_mm,
            "Espessura mm": a.espessura_mm, "OP": a.op or "", "Cliente": r.cliente, "Produzido OK kg": r.ok,
            "Apara kg": r.apara, "Alça kg": r.alca, "Borra kg": r.borra, "Total perdas kg": r.perdas,
            "Total geral kg": r.total, "KG por milheiro": r.kg_milheiro, "Qtd milheiro": a.qtd_milheiro,
            "%OK": pct(r.ok), "%Perdas": pct(r.perdas), "Cap. kg/h": r.cap, "Horas disp.": r.horas_disp,
            "Horas trab.": r.horas_trab, "Utilização %": r.util, "Descrição": r.descricao, "Observação": a.observacao or ""}


def apontamento_form(request, pk=None):
    obj = get_object_or_404(Apontamento, pk=pk) if pk else None
    form = ApontamentoForm(request.POST or None, instance=obj, initial={} if obj else {"data": date.today()})
    if request.method == "POST":
        if "excluir" in request.POST and obj:
            obj.delete()
            messages.success(request, "Apontamento excluído.")
            return redirect("apontamentos")
        if form.is_valid():
            ap = form.save(commit=False)
            if not obj:
                ap.created_by = request.user
            ap.save()
            messages.success(request, "Apontamento salvo.")
            return redirect("apontamentos")
    return render(request, "erp/form.html", dict(titulo="Apontamento", form=form, obj=obj, voltar=reverse("apontamentos")))


def apontamentos_importar(request):
    """Importa a planilha de produção: novos entram, existentes (data+turno+máquina+produto+OP) são atualizados."""
    ctx = dict(titulo="Importar apontamentos", modelo="Aba Input com colunas DATA, Turno, Máquina/Cód. máq., Produto, Cor, Tipo, Lar, Comp, Esp, OP, OK, Apara, Alça, Borra, Qtd milheiro, Obs, Cliente.")
    if request.method == "POST" and request.FILES.get("arquivo"):
        rows, erros, ops = P.ler_apontamentos(request.FILES["arquivo"], _lookups())
        novos = atualizados = 0
        with transaction.atomic():
            for op, cli in ops:
                if not OrdemProducao.objects.filter(numero=op).exists():
                    c, _ = Cliente.objects.get_or_create(nome=cli)
                    OrdemProducao.objects.create(numero=op, cliente=c)
            usados = set()
            for r in rows:
                cand = (Apontamento.objects.filter(data=r["data"], turno=r["turno"], maquina=r["maquina"],
                                                   produto=r["produto"], op=r["op"]).exclude(pk__in=usados).first())
                if cand:
                    for k, v in r.items():
                        setattr(cand, k, v)
                    cand.save(); usados.add(cand.pk); atualizados += 1
                else:
                    ap = Apontamento.objects.create(created_by=request.user, **r)
                    usados.add(ap.pk); novos += 1
        messages.success(request, f"{novos} novos, {atualizados} atualizados.")
        ctx["erros"] = erros
    return render(request, "erp/importar.html", ctx)


def relatorios(request):
    linhas, filtros = _linhas_producao(request, padrao_dias=30)
    opcoes = {"setor": "Setor", "maquina": "Máquina", "turno": "Turno", "produto": "Produto", "cor": "Cor",
              "tipo": "Tipo de sacola", "cliente": "Cliente", "dia": "Dia", "dia_semana": "Dia da semana", "op": "OP"}
    por = request.GET.get("por", "maquina")
    chaves = {"dia": lambda l: l.a.data.strftime("%Y-%m-%d"),
              "dia_semana": lambda l: f"{l.a.data.weekday()} {C.DIAS_SEMANA[l.a.data.weekday()]}",
              "op": lambda l: l.a.op or ""}
    chave = chaves.get(por, lambda l: getattr(l, por, ""))
    grupos = sorted(C.agrupar(linhas, chave), key=lambda g: g["grupo"] if por in ("dia", "dia_semana") else -g["total"])
    if request.GET.get("exportar"):
        return P.xlsx_response([{opcoes.get(por, por): g["grupo"], "OK kg": g["ok"], "Apara kg": g["apara"],
                                 "Alça kg": g["alca"], "Borra kg": g["borra"], "Perdas kg": g["perdas"],
                                 "Total kg": g["total"], "% Perdas": g["pct_perdas"], "Utilização": g["util"],
                                 "Apontamentos": g["n"]} for g in grupos], f"relatorio-{por}")
    return render(request, "erp/relatorios.html", dict(titulo="Relatórios", filtros=filtros, grupos=grupos,
                                                       tot=C.totalizar(linhas), opcoes=opcoes, por=por))


# ===================================================================== Vendas Omie
VENDA_COLS = ["data", "cliente", "produto", "linha", "quantidade", "valor_unitario", "total", "kg", "familia", "descricao", "grupo", "cor",
              "produto_simplificado", "nota_fiscal", "tipo_documento", "orcamento", "bairro", "cidade", "estado", "vendedor", "cnpj_cpf", "unidade"]
VENDA_NUM = {"quantidade", "valor_unitario", "total", "kg"}


def empacotar(rows, cols, numericas):
    """Colunas + dicionário de textos: deixa o JSON das telas bem menor que uma lista de objetos."""
    dic, idx = [], {}
    strs = [i for i, c in enumerate(cols) if c not in numericas]

    def cod(v):
        if v is None or v == "":
            return None
        v = str(v)
        if v not in idx:
            idx[v] = len(dic)
            dic.append(v)
        return idx[v]
    out = []
    for r in rows:
        linha = []
        for i, c in enumerate(cols):
            v = getattr(r, c) if not isinstance(r, dict) else r.get(c)
            if c in numericas:
                linha.append(None if v is None else round(float(v), 4))
            else:
                linha.append(cod(v.isoformat() if hasattr(v, "isoformat") else v))
        out.append(linha)
    return dict(cols=cols, dic=dic, strs=strs, rows=out)


def vendas(request):
    """Faturamento base Omie: igual ao Lovable — a página recebe todos os itens e filtra/calcula no navegador."""
    if not request.GET.get("exportar"):
        from django.core.cache import cache
        from django.db.models import Count, Max
        a = Venda.todos.aggregate(n=Count("id"), c=Max("created_at"))
        n_esc = Venda.todos.filter(sobreposto=True).count()
        from .empresas import sufixo
        chave = f"vendas-pacote-{a['n']}-{a['c'].timestamp() if a['c'] else 0}-{n_esc}{sufixo()}"
        ctx = cache.get(chave)
        if ctx is None:
            rows = list(Venda.objects.all().order_by("data", "id"))
            n_omie = sum(1 for r in rows if r.origem == "omie")
            ctx = dict(titulo="Faturamento base Omie", n_itens=len(rows), n_omie=n_omie, n_planilha=len(rows) - n_omie,
                       n_guardados=n_esc, dados=empacotar(rows, VENDA_COLS, VENDA_NUM))
            cache.set(chave, ctx, 3600)
        return render(request, "erp/vendas.html", ctx)
    rows = list(Venda.objects.all().order_by("data", "id"))
    if request.GET.get("exportar"):
        campos = [f.name for f in Venda._meta.fields if f.name not in ("id", "created_at")]
        return P.xlsx_response([{c: getattr(r, c) for c in campos} for r in rows], "vendas")
    n_omie = sum(1 for r in rows if r.origem == "omie")
    ctx = dict(titulo="Faturamento base Omie", n_itens=len(rows), n_omie=n_omie, n_planilha=len(rows) - n_omie,
               n_guardados=Venda.todos.filter(sobreposto=True).count(), dados=empacotar(rows, VENDA_COLS, VENDA_NUM))
    return render(request, "erp/vendas.html", ctx)


def _importar_substituindo(request, tipo, leitor, titulo, modelo_txt, voltar):
    """Importa a planilha cruzando com o Omie (erp/fontes.py) e mostra a análise do cruzamento."""
    from . import fontes
    ctx = dict(titulo=titulo, modelo=modelo_txt, voltar=voltar)
    if request.method == "POST" and request.FILES.get("arquivo"):
        rows, erros = leitor(request.FILES["arquivo"])
        if rows:
            a = fontes.importar_planilha(tipo, rows)
            msg = (f"{a['importados']} registros da planilha importados de {a['de']:%d/%m/%Y} a {a['ate']:%d/%m/%Y} "
                   f"({a['apagados']} da planilha anterior substituídos). ")
            if a["escondidos"]:
                msg += f"{a['escondidos']} ficaram guardados sem aparecer, porque o Omie já cobre esses dias. "
            msg += f"{a['usados']} estão valendo nas telas."
            messages.success(request, msg)
            ctx["analise"] = a
        else:
            messages.error(request, "Nenhuma linha válida encontrada.")
        ctx["erros"] = erros
    return render(request, "erp/importar.html", ctx)


def vendas_importar(request):
    return _importar_substituindo(request, "vendas", P.ler_vendas, "Importar faturamento Omie",
                                  'Planilha com a aba "Base de Dados" (Data, Cliente, Produto, Linha, Quantidade, Valor unitário, Total, Kg…). '
                                  "Substitui só a planilha importada antes no mesmo período. Nos dias que o Omie já sincronizou, "
                                  "valem os dados do Omie (os recibos da planilha sempre entram).", reverse("vendas"))


# ===================================================================== Vendas Plasti
def vendas_plasti(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    vend_sel = lista_get(request, "vendedor")
    pagamento = request.GET.get("pagamento", "")
    qs = VendaPlasti.objects.filter(data_pedido__range=(de, ate))
    if vend_sel:
        qs = qs.filter(vendedor__in=vend_sel)
    if pagamento:
        qs = qs.filter(forma_pagamento=pagamento)
    busca = request.GET.get("q", "").strip()
    if busca:
        qs = qs.filter(cliente__icontains=busca)
    pedidos = list(qs)
    metas = [m for m in MetaVendedor.objects.all() if not vend_sel or m.vendedor in vend_sel]
    meses = set(C.meses_no_intervalo(de, ate))
    metas_per = [m for m in metas if (m.mes.year, m.mes.month) in meses]
    meta = sum(C.f(m.meta) for m in metas_per)
    total = sum(C.f(p.valor) for p in pedidos)
    vista = sum(C.f(p.valor) for p in pedidos if "vista" in p.forma_pagamento.lower())
    kpis = dict(total=total, pedidos=len(pedidos), ticket=total / len(pedidos) if pedidos else None,
                clientes=len({p.cliente for p in pedidos}), meta=meta, atingimento=total / meta if meta else None,
                pct_vista=vista / total if total else None)
    real_meta = defaultdict(lambda: [0.0, 0.0])
    for m in metas_per:
        real_meta[m.vendedor][1] += C.f(m.meta)
    for p in pedidos:
        real_meta[p.vendedor][0] += C.f(p.valor)
    vendedores = sorted(([v, r, mt, r / mt if mt else None] for v, (r, mt) in real_meta.items()), key=lambda x: -x[1])
    g = request.GET.get("g", "dia")
    serie = C.serie_plasti(pedidos, metas, de, ate, g)
    rk_cli = C.ranking(pedidos, lambda p: p.cliente, valor=lambda p: C.f(p.valor))[:15]
    rk_pag = C.ranking(pedidos, lambda p: p.forma_pagamento, valor=lambda p: C.f(p.valor))
    ctx = dict(titulo="Vendas base Plasti Manaus", de=de, ate=ate, g=g, granularidades=GRANULARIDADES, kpis=kpis,
               vendedores=vendedores, rk_cli=rk_cli, pedidos=pedidos[::-1][:200], vend_sel=vend_sel, pagamento=pagamento, q=busca,
               op_vendedores=VendaPlasti.objects.values_list("vendedor", flat=True).distinct().order_by("vendedor"),
               op_pagamentos=VendaPlasti.objects.values_list("forma_pagamento", flat=True).distinct().order_by("forma_pagamento"),
               graf=js(dict(serie=serie, pag=dict(labels=[x["nome"] for x in rk_pag], valores=[round(x["total"], 2) for x in rk_pag]))))
    return render(request, "erp/vendas_plasti.html", ctx)


# ===================================================================== Fluxo de caixa
LANC_COLS = [("data_emissao", "Emissão"), ("data_pagamento", "Data pagto/receb."), ("fornecedor", "Cliente/Fornecedor"),
             ("categoria", "Categoria"), ("grupo", "Grupo"), ("situacao", "Situação"), ("tipo", "Tipo"),
             ("valor_conta", "Valor da conta"), ("valor_pago", "Pago/Recebido")]
LANC_POR_PAGINA = 50


def _somar_meses(mes, n):
    a, m = divmod(int(mes[:4]) * 12 + int(mes[5:7]) - 1 + n, 12)
    return f"{a}-{m + 1:02d}"


def _limites_mes(mes):
    import calendar
    a, m = int(mes[:4]), int(mes[5:7])
    return date(a, m, 1), date(a, m, calendar.monthrange(a, m)[1])


def _atalho_das_datas(de, ate, meses):
    """Como o Lovable: reconhece um mês inteiro, os últimos 3/6 meses ou o ano atual a partir das datas escolhidas."""
    if not (de and ate):
        return "custom"
    m = de.strftime("%Y-%m")
    if de.day == 1 and _limites_mes(m)[1] == ate and m in meses:
        return f"m:{m}"
    ult = meses[-1] if meses else date.today().strftime("%Y-%m")
    fim = _limites_mes(ult)[1]
    if ate == fim and de == _limites_mes(_somar_meses(ult, -2))[0]:
        return "u3"
    if ate == fim and de == _limites_mes(_somar_meses(ult, -5))[0]:
        return "u6"
    y = date.today().year
    if de == date(y, 1, 1) and ate == date(y, 12, 31):
        return "ano"
    return "custom"


def _periodo_fluxo(request, meses):
    """Atalhos do Lovable: todo período, um mês, últimos 3/6 meses, ano atual ou datas livres. Vazio = todo período."""
    at = request.GET.get("at", "")
    ult = meses[-1] if meses else date.today().strftime("%Y-%m")
    if at.startswith("m:") and len(at) == 9:
        return (*_limites_mes(at[2:]), at)
    if at in ("u3", "u6"):
        return _limites_mes(_somar_meses(ult, -2 if at == "u3" else -5))[0], _limites_mes(ult)[1], at
    if at == "ano":
        y = date.today().year
        return date(y, 1, 1), date(y, 12, 31), at
    if at == "todos":
        return None, None, at
    de, ate = _data(request.GET.get("de"), None), _data(request.GET.get("ate"), None)
    if de and ate and de > ate:
        de, ate = ate, de
    if de and de < C.DATA_MINIMA_FLUXO:
        de = C.DATA_MINIMA_FLUXO
    if not (de or ate):  # sem filtro: mês atual
        m = date.today().strftime("%Y-%m")
        return (*_limites_mes(m), f"m:{m}")
    return de, ate, _atalho_das_datas(de, ate, meses)


def _rot_periodo(de, ate):
    """Rótulo do período como no Lovable: "out/26" para um mês inteiro, senão "01/11/26 a 17/11/26"."""
    if not (de or ate):
        return ""
    if de and ate and de.day == 1 and _limites_mes(de.strftime("%Y-%m"))[1] == ate:
        return C.rotulo_mes(de.strftime("%Y-%m"))
    return f"{de.strftime('%d/%m/%y') if de else 'início'} a {ate.strftime('%d/%m/%y') if ate else 'fim'}"


def _milhar(n):
    return f"{n:,}".replace(",", ".")


def _rotulo_status(sel, opcoes, compacto):
    """Texto do botão de Status do Lovable: "Status: Todos", "Status: 3" ou "Status: 3 selecionados"."""
    c = len([s for s in opcoes if not sel or s in sel])
    if c == len(opcoes):
        return "Status: Todos"
    return f"Status: {c}" if compacto else f"Status: {c} selecionado{'' if c == 1 else 's'}"


def fluxo_caixa(request):
    from . import fluxo_visao as V
    todos = [r for r in FluxoCaixa.objects.all() if C.data_ref(r) >= C.DATA_MINIMA_FLUXO]
    meses = sorted({C.data_ref(r).strftime("%Y-%m") for r in todos} | {date.today().strftime("%Y-%m")})  # mês atual sempre na lista
    de, ate, atalho = _periodo_fluxo(request, meses)
    grupos_sel, contas_sel, status_sel = lista_get(request, "grupo"), lista_get(request, "conta"), lista_get(request, "st")
    todas_sit = sorted({r.situacao for r in todos}, key=C.sem_acento)

    def base(r, com_periodo=True, com_status=True):
        d = C.data_ref(r)
        return not ((com_periodo and ((de and d < de) or (ate and d > ate)))
                    or (grupos_sel and r.grupo not in grupos_sel)
                    or (contas_sel and (r.conta_corrente or "") not in contas_sel)
                    or (com_status and status_sel and r.situacao not in status_sel))
    rows = [r for r in todos if base(r)]
    if request.GET.get("exportar"):
        campos = [f.name for f in FluxoCaixa._meta.fields if f.name not in ("id", "created_at")]
        return P.xlsx_response([{c: getattr(r, c) for c in campos} for r in rows], "fluxo-caixa")

    # Categoria: um filtro só, como no Lovable (vale para "Evolução por categoria" e para "Lançamentos"); "lcat" é o nome antigo.
    cats_get = lista_get(request, "cat") + [c for c in lista_get(request, "lcat") if c not in lista_get(request, "cat")]

    # ---- Lançamentos (tabela)
    l_tipo, busca = request.GET.get("tipo", "todos"), request.GET.get("q", "").strip()
    l_tipo = l_tipo if l_tipo in ("todos", "entradas", "gastos") else "todos"
    l_cat_op = sorted({r.categoria for r in rows}, key=C.sem_acento)
    l_cats = [c for c in cats_get if c in l_cat_op]
    ordem = request.GET.get("ord", "data_emissao")
    ordem = ordem if ordem in dict(LANC_COLS) else "data_emissao"
    asc = request.GET.get("asc") == "1"
    tabela = [r for r in rows if (not l_cats or r.categoria in l_cats)
              and (l_tipo == "todos" or (l_tipo == "entradas" and C.f(r.valor_conta) > 0) or (l_tipo == "gastos" and C.f(r.valor_conta) < 0))
              and (not busca or busca.lower() in (r.fornecedor or "").lower() or busca.lower() in (r.categoria or "").lower())]
    def chave_ord(r):
        v = getattr(r, ordem)
        if ordem.startswith("valor"):
            return (1, C.f(v))
        return (0, "") if v in (None, "") else (1, C.sem_acento(v) if isinstance(v, str) else v)
    tabela.sort(key=chave_ord, reverse=not asc)
    filtros_txt = dict(periodo=_rot_periodo(de, ate) or "Todo período", status=", ".join(status_sel) or "Todos",
                       conta=", ".join(contas_sel) or "Todas", grupo=", ".join(grupos_sel) or "Todos",
                       categoria=", ".join(l_cats) or "Todas", busca=busca,
                       tipo={"entradas": "Entradas", "gastos": "Gastos"}.get(l_tipo, "Todos"))
    baixar = request.GET.get("baixar")
    if baixar == "xlsx":
        return P.xlsx_response([{t: (C.f(getattr(r, k)) if k.startswith("valor") else getattr(r, k)) for k, t in LANC_COLS} for r in tabela],
                               "lancamentos")
    if baixar == "pdf":
        return render(request, "erp/fluxo_lancamentos_pdf.html", dict(
            colunas=LANC_COLS, linhas=tabela, filtros=filtros_txt, total_conta=sum(C.f(r.valor_conta) for r in tabela),
            total_pago=sum(C.f(r.valor_pago) for r in tabela), gerado=timezone.localtime()))
    paginas = max(1, -(-len(tabela) // LANC_POR_PAGINA))
    try:
        pag = min(max(int(request.GET.get("p", "1")), 1), paginas)
    except ValueError:
        pag = 1

    # ---- Gráficos
    g = request.GET.get("g", "mes")
    g = g if g in dict(GRANULARIDADES) else "mes"
    meses_rows = sorted({C.data_ref(r).strftime("%Y-%m") for r in rows})
    mes = request.GET.get("mes")
    mes = mes if mes in meses_rows else (meses_rows[-1] if meses_rows else "")
    datas = sorted(C.data_ref(r) for r in rows)
    per = None
    if (de or ate) and datas:
        modo, pontos = V.serie_periodo(rows, de or datas[0], ate or datas[-1])
        per = dict(modo=modo, rotulo=_rot_periodo(de or datas[0], ate or datas[-1]))
    else:
        modo = "dia" if g == "dia" else "mes"
        pontos = V.serie_granularidade(rows, g, mes if g == "dia" else None)
    g_evo = (per["modo"] if per else ("dia" if g == "dia" else g))
    rot_g = {"dia": "dia", "semana": "semana", "trimestre": "trimestre", "ano": "ano"}.get(g, "mês")
    if per:
        t_serie = f"Entradas x Gastos por {'dia' if per['modo'] == 'dia' else 'mês'} — {per['rotulo']} (R$)"
    elif g == "dia":
        t_serie = f"Entradas x Gastos por dia — {C.rotulo_mes(mes) if mes else ''} (R$)"
    else:
        t_serie = f"Entradas x Gastos por {rot_g} (R$)"
    if per:
        saldo = [dict(chave=p["chave"], label=p["label"], v=p["saldoAcum"]) for p in pontos]
    else:
        saldo = [dict(chave=p["chave"], label=p["label"], v=p["saldoAcum"]) for p in V.serie_granularidade(rows, g)]
    modo_ab = request.GET.get("ab", "receber")
    modo_ab = modo_ab if modo_ab in ("receber", "pagar", "ambos") else "receber"
    rows_aberto = [r for r in todos if base(r, com_periodo=False, com_status=False)]
    aberto = V.aberto_por_data(rows_aberto, modo_ab, status_sel or None, de, ate)
    gastos_grupo = V.ranking(rows, lambda r: r.grupo, -1)
    for x in gastos_grupo:
        x["cor"] = V.cor_grupo(x["nome"])
    cat_op = sorted({r.categoria for r in rows if C.f(r.valor_pago) < 0}, key=C.sem_acento)
    cats_sel = [c for c in cats_get if c in cat_op]
    rows_cat = [r for r in rows if r.categoria in cats_sel] if cats_sel else rows
    evo_grupo = V.gastos_por_periodo(rows, lambda r: r.grupo, 6, g_evo)
    evo_cat = V.gastos_por_periodo(rows_cat, lambda r: r.categoria, 10, g_evo)
    top_cat = V.ranking(rows, lambda r: r.categoria, -1)
    top_cli = V.ranking(rows, lambda r: r.fornecedor, 1)
    top_forn = V.ranking(rows, lambda r: r.fornecedor, -1)
    rows_sit = [r for r in rows if not per or (de or datas[0]) <= C.data_ref(r) <= (ate or datas[-1])]
    sit_tipo = V.por_situacao_tipo(rows_sit)

    def titulo(nome, sufixo, extra=""):
        r = f"{nome} — {extra}" if extra else nome
        return f"{r} — {per['rotulo']} {sufixo}".strip() if per else f"{r} {sufixo}".strip()

    st_aberto_op = [s for s in todas_sit if (s or "").strip() not in ("Pago", "Recebido")]
    tipo_txt = {"entradas": "Entradas", "gastos": "Gastos"}.get(l_tipo, "")
    qs = request.GET.copy()
    for k in ("ord", "asc", "p", "baixar", "exportar"):
        qs.pop(k, None)
    qs_base = qs.urlencode()
    cab = [dict(k=k, t=t, num=k.startswith("valor"), seta=("▲" if asc else "▼") if k == ordem else "",
                url=f"?{qs_base}&ord={k}&asc={'0' if (k == ordem and asc) else '1'}") for k, t in LANC_COLS]
    qs_pag = f"{qs_base}&ord={ordem}&asc={'1' if asc else '0'}"
    kpis = C.kpis_fluxo(rows)
    tom = lambda v: "" if v is None or v == 0 else ("danger" if v < 0 else "positive")

    ctx = dict(titulo="Entradas e Saídas base Omie", kpis=kpis, tom_saldo=tom(kpis["saldo"]), tom_margem=tom(kpis["margem"]),
               de=de, ate=ate, atalho=atalho, meses=meses, n_total=len(todos), n_filtrados=len(rows),
               rot_meses=[(m, C.rotulo_mes(m)) for m in meses], g=g, granularidades=GRANULARIDADES,
               rot_per_btn="Todo" if atalho == "todos" else (_rot_periodo(de, ate) or "Personalizado"),
               data_min=(datas[0] if datas else (C.data_ref(todos[0]) if todos else None)), data_max=(datas[-1] if datas else None),
               mes=mes, rot_meses_rows=[(m, C.rotulo_mes(m)) for m in meses_rows], mostrar_mes=(not per and g == "dia"),
               grupos_sel=grupos_sel, contas_sel=contas_sel, status_sel=status_sel,
               op_grupos=sorted({r.grupo for r in todos}, key=C.sem_acento),
               op_contas=sorted({r.conta_corrente for r in todos if r.conta_corrente}, key=C.sem_acento),
               op_status=[(s, V.cor_situacao(s)) for s in todas_sit], todas_sit="|".join(todas_sit),
               st_realizados="|".join(V.realizadas(todas_sit)), st_aberto="|".join(V.em_aberto(todas_sit)),
               st_label=_rotulo_status(status_sel, todas_sit, False), st_label_c=_rotulo_status(status_sel, todas_sit, True),
               op_status_ab=[(s, V.cor_situacao(s)) for s in st_aberto_op], st_ab_lista="|".join(st_aberto_op),
               st_label_ab=_rotulo_status(status_sel, st_aberto_op, False),
               t_serie=t_serie, t_saldo=(f"Saldo acumulado — {per['rotulo']} (R$)" if per else "Saldo acumulado (R$)"),
               t_sit=(f"Contas por situação — {per['rotulo']} (R$ e %)" if per else "Contas por situação (R$ e %)"),
               t_gastos_grupo=titulo("Gastos por grupo", "(R$ e %)"), t_entradas_grupo=titulo("Entradas por grupo", "(R$ e %)"),
               t_evo_grupo=titulo("Evolução dos gastos por grupo", "(R$)"),
               t_cats=f"{titulo('Categorias de gasto', '(R$ e %)')} · {_milhar(len(top_cat))}",
               t_evo_cat=titulo("Evolução dos gastos por categoria", "(R$)"),
               t_cli=f"{titulo('Clientes (maiores entradas)', '')} · {_milhar(len(top_cli))}",
               t_forn=f"{titulo('Fornecedores (maiores gastos)', '')} · {_milhar(len(top_forn))}",
               t_lanc=f"{titulo('Lançamentos', '', tipo_txt)} · {_milhar(len(tabela))}",
               modo_ab=modo_ab, aberto=aberto, cat_op=cat_op, cats_sel=cats_sel,
               sit_tipo=sit_tipo, sit_pares=[("Rec", "Contas a Receber por situação", sit_tipo["receber"]), ("Pag", "Contas a Pagar por situação", sit_tipo["pagar"])],
               situacoes=V.por_situacao(rows), entradas_gc=V.entradas_grupo_categoria(rows),
               lanc_cab=cab, qs_pag=qs_pag, qs_base=qs_base, lancamentos=tabela[(pag - 1) * LANC_POR_PAGINA: pag * LANC_POR_PAGINA], n_lanc=len(tabela),
               pag=pag, paginas=paginas, ordem=ordem, asc=asc, l_tipo=l_tipo, l_cats=l_cats, busca=busca, l_cat_op=l_cat_op,
               graf=js(dict(modo=modo, serie=pontos, saldo=saldo, saldoDia=bool(per and per["modo"] == "dia"),
                            gastosGrupo=gastos_grupo, entradas=V.entradas_grupo_categoria(rows), evoGrupo=evo_grupo,
                            corGrupo={s: V.cor_grupo(s) for s in evo_grupo["series"]}, evoCat=evo_cat, gEvo=g_evo,
                            cats=top_cat, cli=top_cli, forn=top_forn, sitTipo=sit_tipo, aberto=aberto, modoAb=modo_ab,
                            cat=V.CAT, cinza=V.CINZA)))
    return render(request, "erp/fluxo_caixa.html", ctx)


def fluxo_importar(request):
    return _importar_substituindo(request, "fluxo", P.ler_fluxo, "Importar entradas e saídas Omie",
                                  "Exportação de contas a pagar/receber do Omie com Fornecedor/Cliente, Categoria, Data emissão, "
                                  "Data pagamento, Grupo, Situação, Tipo, Valor conta, Valor pago, Conta corrente. "
                                  "Substitui só a planilha importada antes no mesmo período. Nos dias que o Omie já sincronizou, "
                                  "valem os dados do Omie.", reverse("fluxo_caixa"))


# ===================================================================== Cadastros genéricos
def cadastro_lista(request, nome):
    cfg = CADASTROS[nome]
    objs = cfg["model"].objects.all()
    for rel in cfg.get("select", []):
        objs = objs.select_related(rel)
    linhas = [[c(o) if callable(c) else getattr(o, c) for _, c in cfg["colunas"]] for o in objs]
    return render(request, "erp/cadastro_lista.html", dict(
        titulo=cfg["titulo"], nome=nome, colunas=[t for t, _ in cfg["colunas"]], itens=list(zip(objs, linhas))))


def cadastro_form(request, nome, pk=None):
    cfg = CADASTROS[nome]
    Form = forms.modelform_factory(cfg["model"], fields=cfg["campos"], widgets=cfg.get("widgets"))
    obj = get_object_or_404(cfg["model"], pk=pk) if pk else None
    form = Form(request.POST or None, instance=obj)
    voltar = reverse("cadastro", args=[nome])
    if request.method == "POST":
        if "excluir" in request.POST and obj:
            try:
                obj.delete()
                messages.success(request, "Registro excluído.")
            except Exception:
                messages.error(request, "Não é possível excluir: o registro está em uso. Desative-o.")
            return redirect(voltar)
        if form.is_valid():
            form.save()
            messages.success(request, "Registro salvo.")
            return redirect(voltar)
    return render(request, "erp/form.html", dict(titulo=cfg["titulo"], form=form, obj=obj, voltar=voltar))


# ===================================================================== Integração Omie
def iniciar_sincronizacao(usuario, de, ate, so=""):
    """Começa a sincronização com o Omie em segundo plano. Devolve (começou?, mensagem)."""
    import subprocess
    import sys

    from django.conf import settings as cfg

    from . import omie
    from .models import SincronizacaoOmie
    if not omie.configurado():
        return False, "Chaves do Omie não configuradas no servidor."
    omie.marcar_interrompidas()
    if omie.em_andamento():
        return False, "Já existe uma atualização com o Omie em andamento. Aguarde terminar."
    reg = SincronizacaoOmie.objects.create(de=min(de, ate), ate=max(de, ate), usuario=usuario)
    cmd = [sys.executable, str(cfg.BASE_DIR / "manage.py"), "sincronizar_omie", "--registro", str(reg.pk),
           "--de", reg.de.isoformat(), "--ate", reg.ate.isoformat()] + (["--so", so] if so else [])
    subprocess.Popen(cmd, cwd=cfg.BASE_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True, "Atualização com o Omie iniciada. Leva alguns minutos; a página se atualiza sozinha."


def omie_view(request):
    import subprocess
    import sys

    from django.conf import settings as cfg

    from . import omie
    from .models import SincronizacaoOmie

    hoje = date.today()
    de_pad = (hoje.replace(day=1) - timedelta(days=1)).replace(day=1)
    if request.method == "POST":
        de, ate = _data(request.POST.get("de"), de_pad), _data(request.POST.get("ate"), hoje)
        so = request.POST.get("so", "")
        ok, msg = iniciar_sincronizacao(request.user.username, de, ate, so)
        (messages.success if ok else messages.error)(request, msg)
        return redirect("omie")
    omie.marcar_interrompidas()
    ultimas = SincronizacaoOmie.objects.all()[:20]
    return render(request, "erp/omie.html", dict(titulo="Integração Omie", configurado=omie.configurado(),
                                                 de=de_pad, ate=hoje, ultimas=ultimas,
                                                 rodando=any(u.status == "rodando" for u in ultimas)))
