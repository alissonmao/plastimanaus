"""Duas fontes para Faturamento (Venda) e Entradas e Saídas (FluxoCaixa): a integração com o Omie e a planilha importada.

Regra: nos dias que o Omie já sincronizou, valem os dados do Omie; nos outros dias, vale a planilha.
- Sincronizar o Omie troca só os registros do Omie do período e esconde (sobreposto=True) os da planilha nesses dias.
- Importar a planilha troca só os registros de planilha do período; os dias já cobertos pelo Omie entram escondidos.
- Recibos de venda não existem como NF no Omie: os da planilha nunca são escondidos.
Nada é apagado de uma fonte pela outra: se o Omie parar, a planilha continua valendo nos dias que ele não cobriu.
"""
from collections import defaultdict
from decimal import Decimal

from django.db import transaction

from .models import CoberturaOmie, FluxoCaixa, Venda

FONTES = {  # tipo: (modelo, campo de data)
    "vendas": (Venda, "data"),
    "fluxo": (FluxoCaixa, "data_emissao"),
}
Z = Decimal(0)


def _faixas(tipo):
    return list(CoberturaOmie.objects.filter(tipo=tipo).values_list("de", "ate"))


def coberto(faixas, d):
    return any(de <= d <= ate for de, ate in faixas)


def _escondivel(tipo, r):
    """Registro de planilha que o Omie substitui quando cobre o dia (recibos ficam sempre)."""
    return not (tipo == "vendas" and "recibo" in (getattr(r, "tipo_documento", None) or "").lower())


def registrar_cobertura(tipo, de, ate, empresa_id=None):
    """Depois de uma sincronização bem-sucedida: guarda o período e esconde a planilha nesses dias."""
    modelo, campo = FONTES[tipo]
    CoberturaOmie.objects.create(tipo=tipo, de=de, ate=ate, empresa_id=empresa_id)
    qs = modelo.todos.filter(origem="planilha", sobreposto=False, **{f"{campo}__range": (de, ate)})
    if tipo == "vendas":
        qs = qs.exclude(tipo_documento__icontains="recibo")
    return qs.update(sobreposto=True)


def substituir_omie(tipo, de, ate, rows, empresa_id=None):
    """Troca só os registros vindos do Omie no período (da empresa). Devolve quantos foram apagados."""
    modelo, campo = FONTES[tipo]
    with transaction.atomic():
        apagados, _ = modelo.todos.filter(origem="omie", empresa_id=empresa_id, **{f"{campo}__range": (de, ate)}).delete()
        modelo.todos.bulk_create([modelo(**r, origem="omie", sobreposto=False, empresa_id=empresa_id) for r in rows], batch_size=500)
        registrar_cobertura(tipo, de, ate, empresa_id)
    return apagados


def importar_planilha(tipo, rows):
    """Troca só os registros de planilha no período da planilha e devolve a análise do cruzamento com o Omie."""
    modelo, campo = FONTES[tipo]
    datas = sorted(r[campo] for r in rows)
    de, ate = datas[0], datas[-1]
    faixas = _faixas(tipo)
    objs = []
    for r in rows:
        o = modelo(**r, origem="planilha")
        o.sobreposto = coberto(faixas, r[campo]) and _escondivel(tipo, o)
        objs.append(o)
    with transaction.atomic():
        apagados, _ = modelo.todos.filter(origem="planilha", **{f"{campo}__range": (de, ate)}).delete()
        modelo.todos.bulk_create(objs, batch_size=500)
    return analise(tipo, de, ate, importados=len(objs), apagados=apagados)


def _valor(tipo, r):
    return r.total if tipo == "vendas" else r.valor_conta


def analise(tipo, de, ate, importados=None, apagados=None):
    """Compara planilha × Omie mês a mês no período: quantidade, valor e qual fonte está valendo."""
    modelo, campo = FONTES[tipo]
    meses = defaultdict(lambda: dict(p_n=0, p_v=Z, o_n=0, o_v=Z, usados=0, escondidos=0))
    for r in modelo.todos.filter(**{f"{campo}__range": (de, ate)}).only(campo, "origem", "sobreposto", "total" if tipo == "vendas" else "valor_conta"):
        m = meses[getattr(r, campo).strftime("%Y-%m")]
        v = _valor(tipo, r) or Z
        if r.origem == "omie":
            m["o_n"] += 1
            m["o_v"] += v
        else:
            m["p_n"] += 1
            m["p_v"] += v
            m["escondidos" if r.sobreposto else "usados"] += 1
    linhas = []
    for k in sorted(meses):
        m = meses[k]
        dif = m["p_v"] - m["o_v"] if m["p_n"] and m["o_n"] else None
        if m["o_n"] and m["usados"]:
            fonte = "Omie + planilha (dias sem Omie)"
        elif m["o_n"]:
            fonte = "Omie"
        elif m["usados"]:
            fonte = "Planilha"
        else:
            fonte = "—"
        alerta = dif is not None and abs(dif) > max(Decimal("1.00"), abs(m["o_v"]) * Decimal("0.005"))
        linhas.append(dict(mes=f"{k[5:]}/{k[:4]}", **m, dif=dif, fonte=fonte, alerta=alerta))
    tot = dict(escondidos=sum(m["escondidos"] for m in meses.values()), usados=sum(m["usados"] for m in meses.values()))
    return dict(tipo=tipo, de=de, ate=ate, linhas=linhas, importados=importados, apagados=apagados, **tot,
                alertas=sum(1 for l in linhas if l["alerta"]))
