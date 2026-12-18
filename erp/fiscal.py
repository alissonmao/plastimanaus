"""Vendas → Fiscal: impostos destacados nas NF-e de saída do Omie, por mês, empresa, estado (UF) e CFOP, e as pendências.

São os valores que saíram nas notas (total.ICMSTot), pela data de emissão. Não é a apuração final: créditos de entrada,
incentivos da Zona Franca e ajustes ficam com a contabilidade. Respeita o seletor de empresa e o de clientes ocultos.
"""
import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import calculos as C
from . import planilhas as P
from .kpis import mes_anterior, opcoes_meses
from .models import NotaFiscalOmie as N
from .models import Venda

Z = Decimal(0)
IMPOSTOS = [("icms", "ICMS"), ("icms_st", "ICMS ST"), ("ipi", "IPI"), ("pis", "PIS"), ("cofins", "COFINS")]
CAMPOS = ["valor", "valor_produtos", "desconto", "frete", "base_icms", "icms", "icms_st", "icms_desonerado", "ipi", "pis",
          "cofins", "tributos_aprox"]
UF_EMPRESA = "AM"
ESTADOS = {"AC": "Acre", "AL": "Alagoas", "AP": "Amapá", "AM": "Amazonas", "BA": "Bahia", "CE": "Ceará", "DF": "Distrito Federal",
           "ES": "Espírito Santo", "GO": "Goiás", "MA": "Maranhão", "MT": "Mato Grosso", "MS": "Mato Grosso do Sul", "MG": "Minas Gerais",
           "PA": "Pará", "PB": "Paraíba", "PR": "Paraná", "PE": "Pernambuco", "PI": "Piauí", "RJ": "Rio de Janeiro",
           "RN": "Rio Grande do Norte", "RS": "Rio Grande do Sul", "RO": "Rondônia", "RR": "Roraima", "SC": "Santa Catarina",
           "SP": "São Paulo", "SE": "Sergipe", "TO": "Tocantins"}
# Descrição curta dos CFOPs mais comuns (o primeiro dígito diz: 5 = dentro do estado, 6 = outro estado, 7 = exterior)
CFOP = {
    "101": "Venda de produção do estabelecimento", "102": "Venda de mercadoria adquirida de terceiros",
    "103": "Venda de produção, efetuada fora do estabelecimento", "105": "Venda de produção que não deva por ele transitar",
    "109": "Venda de produção destinada à Zona Franca de Manaus ou ALC", "110": "Venda de mercadoria destinada à ZFM ou ALC",
    "116": "Venda de produção originada de encomenda para entrega futura", "117": "Venda de mercadoria originada de encomenda para entrega futura",
    "118": "Venda de produção entregue ao destinatário por conta e ordem", "119": "Venda de mercadoria entregue por conta e ordem",
    "122": "Venda de produção remetida para industrialização", "124": "Industrialização efetuada para outra empresa",
    "125": "Industrialização para outra empresa (insumo não transita)", "151": "Transferência de produção do estabelecimento",
    "152": "Transferência de mercadoria adquirida", "201": "Devolução de compra para industrialização",
    "202": "Devolução de compra para comercialização", "401": "Venda de produção em operação com ST (substituto)",
    "402": "Venda de produção de produto sujeito a ST (substituto)", "403": "Venda de mercadoria sujeita a ST (substituto)",
    "405": "Venda de mercadoria sujeita a ST (substituído)", "410": "Devolução de compra em operação com ST",
    "551": "Venda de bem do ativo imobilizado", "556": "Devolução de compra de material de uso ou consumo",
    "901": "Remessa para industrialização por encomenda", "902": "Retorno de mercadoria usada na industrialização",
    "910": "Remessa em bonificação, doação ou brinde", "911": "Remessa de amostra grátis", "915": "Remessa para conserto",
    "916": "Retorno de mercadoria recebida para conserto", "920": "Remessa de vasilhame ou sacaria",
    "921": "Devolução de vasilhame ou sacaria", "923": "Remessa por conta e ordem de terceiros",
    "924": "Remessa para industrialização por conta e ordem", "929": "Lançamento relativo a cupom fiscal",
    "949": "Outra saída não especificada", "201E": "Devolução de venda de produção", "202E": "Devolução de venda de mercadoria",
}


def descricao_cfop(cf):
    cf = str(cf or "")
    if len(cf) != 4:
        return ""
    destino = {"5": "dentro do estado", "6": "outro estado", "7": "exterior"}.get(cf[0], "entrada")
    if cf[0] in "123":
        base = CFOP.get(cf[1:] + "E", "")
    else:
        base = CFOP.get(cf[1:], "")
    return f"{base} ({destino})" if base else destino


def _mes(request):
    hoje = date.today()
    try:
        ini = date.fromisoformat((request.GET.get("mes") or "") + "-01")
    except ValueError:
        ini = hoje.replace(day=1)
    if ini > hoje:
        ini = hoje.replace(day=1)
    fim = (ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return ini, fim, hoje


def _somas(qs):
    r = qs.aggregate(n=Count("id"), **{c: Sum(c) for c in CAMPOS})
    for c in CAMPOS:
        r[c] = r[c] or Z
    r["impostos"] = sum((r[c] for c, _ in IMPOSTOS), Z)
    r["carga"] = (r["impostos"] / r["valor"]) if r["valor"] else None
    r["icms_pct"] = (r["icms"] / r["valor"]) if r["valor"] else None
    return r


def saidas(ini, fim):
    """Notas de saída autorizadas emitidas no período."""
    return N.objects.filter(tipo="saida", situacao=N.AUTORIZADA, emissao__range=(ini, fim))


def _var(atual, anterior):
    return ((atual - anterior) / anterior) if anterior else None


def _ctx(request, titulo, ini, hoje, **kw):
    return dict(titulo=titulo, mes=ini.strftime("%Y-%m"), meses=opcoes_meses(hoje, 24),
                rot_mes=f"{C.MESES[ini.month - 1]}/{ini.year}", **kw)


def pendencias_do_mes(ini, fim):
    base = N.objects.filter(emissao__range=(ini, fim))
    return dict(
        canceladas=list(N.objects.filter(tipo="saida", situacao=N.CANCELADA).filter(
            Q(cancelada_em__range=(ini, fim)) | Q(cancelada_em=None, emissao__range=(ini, fim))).order_by("-emissao")),
        denegadas=list(base.filter(situacao=N.DENEGADA).order_by("-emissao")),
        devolucoes=list(base.filter(tipo="entrada", situacao=N.DEVOLUCAO).order_by("-emissao")),
        sem_impostos=list(base.filter(tipo="saida", situacao=N.AUTORIZADA, impostos_lidos=False).order_by("-emissao")),
        sem_chave=list(base.filter(tipo="saida", situacao=N.AUTORIZADA, chave="").order_by("-emissao")),
    )


def resumo(request):
    ini, fim, hoje = _mes(request)
    qs = saidas(ini, fim)
    if request.GET.get("exportar"):
        return P.xlsx_response([{"Emissão": n.emissao, "Empresa": n.empresa.codigo if n.empresa_id else "", "NF": n.numero,
                                 "Série": n.serie, "Chave de acesso": n.chave, "Cliente": n.cliente, "CNPJ/CPF": n.cnpj_cpf,
                                 "UF": n.estado, "CFOPs": ", ".join(sorted(n.cfops or {})), "Valor da nota": n.valor,
                                 "Valor dos produtos": n.valor_produtos, "Desconto": n.desconto, "Frete": n.frete,
                                 "Base ICMS": n.base_icms, "ICMS": n.icms, "ICMS ST": n.icms_st, "ICMS desonerado": n.icms_desonerado,
                                 "IPI": n.ipi, "PIS": n.pis, "COFINS": n.cofins, "Tributos aproximados": n.tributos_aprox}
                                for n in qs.select_related("empresa").order_by("emissao", "numero")], f"fiscal-{ini:%Y-%m}")
    m = _somas(qs)
    ant_ini = mes_anterior(ini)
    # mês em andamento: compara com o mês anterior até o mesmo dia
    ant_ultimo = (ant_ini.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    parcial = ini.year == hoje.year and ini.month == hoje.month
    ant_fim = ant_ini.replace(day=min(hoje.day, ant_ultimo.day)) if parcial else ant_ultimo
    a = _somas(saidas(ant_ini, ant_fim))
    dev = N.objects.filter(tipo="entrada", situacao=N.DEVOLUCAO, emissao__range=(ini, fim)).aggregate(n=Count("id"), v=Sum("valor"))
    pend = pendencias_do_mes(ini, fim)
    n_pend = sum(len(v) for v in pend.values())

    por_empresa = []
    from .empresas import atual as empresa_atual
    if not empresa_atual() and N.objects.filter(emissao__range=(ini, fim)).values("empresa").distinct().count() > 1:
        for r in qs.values("empresa__codigo").annotate(n=Count("id"), **{c: Sum(c) for c in CAMPOS}).order_by("empresa__codigo"):
            imp = sum(((r[c] or Z) for c, _ in IMPOSTOS), Z)
            por_empresa.append(dict(r, impostos=imp, carga=(imp / r["valor"]) if r["valor"] else None))

    # 12 meses
    serie, d = [], ini
    for _ in range(12):
        f = (d.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        s = _somas(saidas(d, f))
        s["rot"] = f"{C.MESES[d.month - 1]}/{d.year}"
        s["mes"] = d.strftime("%Y-%m")
        s["sem_impostos"] = saidas(d, f).filter(impostos_lidos=False).count()
        # mês com faturamento no ERP mas sem nenhuma nota guardada: as notas desse mês ainda não foram buscadas no Omie
        s["sem_notas"] = not s["n"] and Venda.objects.filter(data__range=(d, f), tipo_documento__icontains="nota").exists()
        serie.append(s)
        d = mes_anterior(d)
    graf = list(reversed(serie))
    grafico = json.dumps(dict(labels=[g["rot"] for g in graf], **{c: [float(g[c]) for g in graf] for c, _ in IMPOSTOS}))
    tot12 = {c: sum((g[c] for g in serie), Z) for c in CAMPOS + ["impostos", "n"]}
    tot12["carga"] = (tot12["impostos"] / tot12["valor"]) if tot12["valor"] else None
    faltam_impostos = any(s["sem_impostos"] for s in serie)
    meses_sem_notas = [s["rot"] for s in serie if s["sem_notas"]]
    return render(request, "erp/fiscal_resumo.html", _ctx(
        request, "Fiscal", ini, hoje, m=m, a=a, var_valor=_var(m["valor"], a["valor"]), var_imp=_var(m["impostos"], a["impostos"]),
        pis_cofins=m["pis"] + m["cofins"], dev_n=dev["n"], dev_v=dev["v"] or Z, liquido=m["valor"] - (dev["v"] or Z), pend=pend, n_pend=n_pend,
        n_canc=len(pend["canceladas"]), por_empresa=por_empresa, serie=serie, tot12=tot12, grafico=grafico,
        faltam_impostos=faltam_impostos, meses_sem_notas=list(reversed(meses_sem_notas)), IMPOSTOS=IMPOSTOS, comparando_parcial=parcial))


def por_uf(request):
    ini, fim, hoje = _mes(request)
    rows = []
    for r in saidas(ini, fim).values("estado").annotate(n=Count("id"), **{c: Sum(c) for c in CAMPOS}).order_by("-valor"):
        imp = sum(((r[c] or Z) for c, _ in IMPOSTOS), Z)
        uf = r["estado"] or ""
        rows.append(dict(r, uf=uf or "—", nome=ESTADOS.get(uf, "Sem estado no cadastro"), dentro=uf == UF_EMPRESA,
                         impostos=imp, carga=(imp / r["valor"]) if r["valor"] else None))
    total = sum((r["valor"] or Z for r in rows), Z)
    for r in rows:
        r["part"] = (r["valor"] / total) if total else None
    dentro = [r for r in rows if r["dentro"]]
    fora = [r for r in rows if not r["dentro"]]

    def soma(lst):
        v = sum((r["valor"] or Z for r in lst), Z)
        return dict(n=sum(r["n"] for r in lst), valor=v, icms=sum((r["icms"] or Z for r in lst), Z),
                    icms_st=sum((r["icms_st"] or Z for r in lst), Z), part=(v / total) if total else None)
    return render(request, "erp/fiscal_uf.html", _ctx(request, "Fiscal · por estado", ini, hoje, rows=rows,
                                                      dentro=soma(dentro), fora=soma(fora), total=total, UF_EMPRESA=UF_EMPRESA))


def por_cfop(request):
    ini, fim, hoje = _mes(request)
    acum = {}
    for n in saidas(ini, fim).only("cfops", "valor"):
        for cf, v in (n.cfops or {}).items():
            a = acum.setdefault(cf, dict(valor=Z, notas=0))
            a["valor"] += Decimal(str(v))
            a["notas"] += 1
    total = sum((a["valor"] for a in acum.values()), Z)
    rows = sorted([dict(cfop=cf, desc=descricao_cfop(cf), part=(a["valor"] / total) if total else None, **a)
                   for cf, a in acum.items()], key=lambda r: -r["valor"])
    return render(request, "erp/fiscal_cfop.html", _ctx(request, "Fiscal · por CFOP", ini, hoje, rows=rows, total=total))


def pendencias(request):
    ini, fim, hoje = _mes(request)
    p = pendencias_do_mes(ini, fim)
    blocos = [("Notas canceladas", p["canceladas"], "Confira o motivo e se a venda foi refeita em outra nota."),
              ("Notas denegadas", p["denegadas"], "A SEFAZ recusou a nota por irregularidade do emitente ou do destinatário: verifique o cadastro."),
              ("Devoluções de clientes", p["devolucoes"], "Notas de entrada de devolução emitidas no mês: confira o motivo e o estorno dos impostos."),
              ("Notas sem impostos lidos", p["sem_impostos"], "Notas que vieram do Omie antes desta tela; a busca dos 12 meses preenche os impostos."),
              ("Notas autorizadas sem chave de acesso", p["sem_chave"], "Sem a chave não dá para conferir na SEFAZ; normalmente se resolve na próxima atualização.")]
    return render(request, "erp/fiscal_pendencias.html", _ctx(request, "Fiscal · pendências", ini, hoje, blocos=blocos))


@require_POST
def buscar_12_meses(request):
    """Busca no Omie o faturamento e as notas dos últimos 12 meses (para preencher os impostos das notas antigas)."""
    from .views import iniciar_sincronizacao
    if not request.user.is_staff:
        raise PermissionDenied
    hoje = date.today()
    de = hoje.replace(day=1)
    for _ in range(11):
        de = mes_anterior(de)
    ok, msg = iniciar_sincronizacao(request.user.username, de, hoje, "notas")   # só notas e impostos; o faturamento fica como está
    (messages.success if ok else messages.error)(request, msg if not ok else
                                                 "Busca das notas e impostos dos últimos 12 meses iniciada. Pode levar alguns minutos; o faturamento não é alterado.")
    return redirect("fiscal")
