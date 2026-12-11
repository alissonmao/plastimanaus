"""Conector MCP do ERP para o Claude (Sistema → Conector do Claude). Endereço: https://erp.alissonia.cloud/mcp

Transporte "Streamable HTTP" sem sessão: cada POST é uma mensagem JSON-RPC e a resposta vem em JSON.
SÓ CONSULTA: nenhuma ferramenta grava nada. Cada pessoa entra com o próprio login (erp/oauth.py) e vê só o que já vê no
sistema: área Financeiro para contas e fluxo; Vendas para faturamento, pedidos e orçamentos (vendedor: só os dele);
Estoque/Compras; Produção; Logística. Administrador vê tudo.
"""
import json
import logging
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

from . import problemas as PB
from .oauth import base, usuario_do_token

log = logging.getLogger(__name__)
VERSOES = ("2025-11-25", "2025-06-18", "2025-03-26")
Z = Decimal(0)
FERRAMENTAS = {}


class Negado(Exception):
    pass


def ferramenta(nome, descricao, props=None, obrigatorios=(), area=None):
    def dec(fn):
        FERRAMENTAS[nome] = dict(fn=fn, area=area, schema=dict(
            name=nome, title=descricao.split(".")[0], description=descricao,
            inputSchema={"type": "object", "properties": props or {}, "required": list(obrigatorios), "additionalProperties": False},
            annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}))
        return fn
    return dec


def _areas(user):
    return set(PB.AREAS) if user.is_staff else set(PB.areas_do_usuario(user))


def _exige(user, *areas):
    if not (_areas(user) & set(areas)):
        raise Negado(f"Seu usuário não tem acesso a {' / '.join(areas)} no ERP. Peça ao administrador.")


def _dt(v, padrao):
    if not v:
        return padrao
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise ValueError(f"Data inválida: {v} (use AAAA-MM-DD).")


def _periodo(a):
    from .views import mes_atual
    de, ate = mes_atual()
    return _dt(a.get("de"), de), _dt(a.get("ate"), ate)


def _lim(a, padrao=50, maximo=300):
    try:
        return max(1, min(int(a.get("limite") or padrao), maximo))
    except (TypeError, ValueError):
        return padrao


def _n(v):
    return float(v) if isinstance(v, Decimal) else v


def _limpo(o):
    if isinstance(o, dict):
        return {k: _limpo(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_limpo(v) for v in o]
    if isinstance(o, Decimal):
        return float(round(o, 2))
    if isinstance(o, date):
        return o.isoformat()
    return o


P_DE = {"type": "string", "description": "Data inicial AAAA-MM-DD (padrão: dia 1 do mês atual)"}
P_ATE = {"type": "string", "description": "Data final AAAA-MM-DD (padrão: último dia do mês atual)"}
P_LIM = {"type": "integer", "description": "Máximo de linhas (padrão 50, até 300)"}
P_BUSCA = {"type": "string", "description": "Parte do nome para filtrar"}


# ------------------------------------------------------------ geral
@ferramenta("resumo_do_dia", "Resumo do dia no ERP: números de ontem por área, filas de trabalho de hoje e quantos problemas pedem ação.")
def t_resumo(user, a):
    from . import hoje, resumo
    from .problemas_views import resultados
    try:
        blocos = resumo.montar(user)[2]
    except Exception:
        blocos = []
    res = resultados(user)[0]
    return dict(numeros_de_ontem=[dict(area=b["area"], numeros=[dict(nome=r, valor=_n(v), tipo=f) for r, v, f in b["numeros"]]) for b in blocos],
                filas_de_hoje=[dict(titulo=f["titulo"], quantidade=f.get("n")) for f in hoje.filas(user) if f.get("n")],
                problemas=len(res), problemas_criticos=sum(1 for r in res if r.regra and r.regra.gravidade == PB.CRITICO))


@ferramenta("problemas", "Problemas para resolver (o sino do ERP): o que está errado ou atrasado, gravidade, como corrigir e alguns exemplos.",
            {"area": {"type": "string", "description": "Filtrar por área (Financeiro, Vendas, Produção, Estoque, Compras, Logística, Cadastro, Sistema)"}})
def t_problemas(user, a):
    from .problemas_views import resultados
    out = []
    for r in resultados(user)[0]:
        if a.get("area") and r.regra and r.regra.area != a["area"]:
            continue
        out.append(dict(titulo=r.titulo, area=r.regra.area if r.regra else "", gravidade=r.regra.gravidade if r.regra else "",
                        descricao=r.descricao, como_corrigir=r.regra.como_corrigir if r.regra else "", valor=r.valor,
                        quantidade=r.qtd if r.qtd is not None else len(r.itens), exemplos=r.itens[:10]))
    return dict(problemas=out)


# ------------------------------------------------------------ financeiro
def _titulos(tipo, situacao, de, ate, busca):
    from .models import FluxoCaixa
    qs = FluxoCaixa.objects.filter(valor_conta__gt=0) if tipo == "receber" else FluxoCaixa.objects.filter(valor_conta__lt=0)
    if busca:
        qs = qs.filter(Q(fornecedor__icontains=busca) | Q(categoria__icontains=busca) | Q(numero_documento__icontains=busca))
    hoje = date.today()
    out = []
    if situacao == "pagas":
        for t in qs.filter(data_pagamento__range=(de, ate)):
            if t.quitado:
                out.append(t)
        return out
    for t in qs.filter(Q(data_vencimento__lte=ate) | Q(data_vencimento=None)):
        if t.quitado or t.saldo_aberto <= 0 or not t.vencimento:
            if situacao == "todas" and t.vencimento and de <= t.vencimento <= ate:
                out.append(t)
            continue
        if situacao == "atrasadas":
            if t.vencimento < hoje:
                out.append(t)
        elif de <= t.vencimento <= ate:
            out.append(t)
    return out


@ferramenta("contas", "Contas a pagar ou a receber do Omie (como no ERP): abertas, atrasadas, pagas/recebidas no período ou todas, com totais.",
            {"tipo": {"type": "string", "enum": ["pagar", "receber"]},
             "situacao": {"type": "string", "enum": ["abertas", "atrasadas", "pagas", "todas"], "description": "pagas = pagas/recebidas no período (pela data de pagamento)"},
             "de": P_DE, "ate": P_ATE, "busca": {"type": "string", "description": "Fornecedor/cliente, categoria ou documento"}, "limite": P_LIM},
            ["tipo"], area="Financeiro")
def t_contas(user, a):
    _exige(user, "Financeiro")
    de, ate = _periodo(a)
    tipo, sit = a.get("tipo", "pagar"), a.get("situacao", "abertas")
    ts = _titulos(tipo, sit, de, ate, (a.get("busca") or "").strip())
    ts.sort(key=lambda t: (t.data_pagamento if sit == "pagas" else t.vencimento) or date.min)
    total = sum(((abs(t.valor_pago or t.valor_conta) if sit == "pagas" else (t.saldo_aberto or abs(t.valor_conta))) for t in ts), Z)
    por_cat = defaultdict(lambda: Z)
    for t in ts:
        por_cat[t.categoria or "(sem categoria)"] += abs(t.valor_pago or t.valor_conta) if sit == "pagas" else (t.saldo_aberto or abs(t.valor_conta))
    return dict(tipo=tipo, situacao=sit, periodo=[de, ate], quantidade=len(ts), total=total,
                por_categoria=sorted(([k, v] for k, v in por_cat.items()), key=lambda x: -x[1])[:15],
                titulos=[dict(nome=t.fornecedor, documento=t.numero_documento, categoria=t.categoria, vencimento=t.vencimento,
                              valor=abs(t.valor_conta), em_aberto=t.saldo_aberto, pago_em=t.data_pagamento, situacao=t.situacao,
                              forma=t.forma_pagamento, conta=t.conta_corrente, vendedor=getattr(t, "vendedor", None))
                         for t in ts[:_lim(a)]])


@ferramenta("pagamentos_do_dia", "Contas a pagar de um dia (e as atrasadas em aberto), com a linha digitável do boleto quando foi importada e os comprovantes.",
            {"dia": {"type": "string", "description": "AAAA-MM-DD (padrão: hoje)"}}, area="Financeiro")
def t_pagamentos(user, a):
    _exige(user, "Financeiro")
    from .boletos import anexos
    dia = _dt(a.get("dia"), date.today())
    ts = [t for t in _titulos("pagar", "atrasadas", dia, dia, "") if t.vencimento <= dia]
    ts += [t for t in _titulos("pagar", "abertas", dia, dia, "") if t not in ts]
    anexos(ts)
    ts.sort(key=lambda t: t.vencimento)
    return dict(dia=dia, total=sum((t.saldo_aberto for t in ts), Z), quantidade=len(ts),
                contas=[dict(fornecedor=t.fornecedor, valor=t.saldo_aberto, vencimento=t.vencimento, atrasada=t.vencimento < dia,
                             forma=t.forma_pagamento, linha_digitavel=t.boleto.linha if t.boleto else None,
                             comprovantes=len(t.comprovantes)) for t in ts])


@ferramenta("fluxo_de_caixa", "Entradas e saídas pagas no período (pela data de pagamento), por categoria ou por mês. Transferências e estornos ficam fora.",
            {"de": P_DE, "ate": P_ATE, "agrupar": {"type": "string", "enum": ["categoria", "mes", "conta"]}}, area="Financeiro")
def t_fluxo(user, a):
    _exige(user, "Financeiro")
    from .models import FluxoCaixa
    de, ate = _periodo(a)
    ag = a.get("agrupar", "categoria")
    g = defaultdict(lambda: [Z, Z])
    ent = sai = Z
    for t in FluxoCaixa.objects.filter(data_pagamento__range=(de, ate)):
        cat, sit = (t.categoria or "").lower(), (t.situacao or "").lower()
        if not t.quitado or cat in PB.CATEGORIAS_FORA or "transfer" in cat or "cancel" in sit or "estorn" in sit:
            continue
        v = abs(t.valor_pago or t.valor_conta)
        k = t.data_pagamento.strftime("%Y-%m") if ag == "mes" else (t.conta_corrente if ag == "conta" else t.categoria) or "(sem)"
        if t.receber:
            g[k][0] += v
            ent += v
        else:
            g[k][1] += v
            sai += v
    return dict(periodo=[de, ate], entradas=ent, saidas=sai, saldo=ent - sai,
                grupos=[dict(nome=k, entradas=e, saidas=s, saldo=e - s) for k, (e, s) in sorted(g.items(), key=lambda x: (x[0] if ag == "mes" else -(x[1][0] + x[1][1])))])


# ------------------------------------------------------------ vendas
@ferramenta("faturamento", "Faturamento (notas do Omie e planilha) no período, agrupado por cliente, produto, vendedor, mês ou cidade: valor, kg e preço médio.",
            {"de": P_DE, "ate": P_ATE, "agrupar": {"type": "string", "enum": ["cliente", "produto", "vendedor", "mes", "cidade", "linha"]},
             "busca": {"type": "string", "description": "Filtra cliente ou produto"}, "limite": P_LIM}, area="Vendas")
def t_faturamento(user, a):
    _exige(user, "Vendas")
    from .models import Venda
    de, ate = _periodo(a)
    qs = Venda.objects.filter(data__range=(de, ate))
    vend = PB.vendedor_do_usuario(user)
    if vend and not user.is_staff:
        qs = qs.filter(vendedor=vend)
    if a.get("busca"):
        qs = qs.filter(Q(cliente__icontains=a["busca"]) | Q(produto__icontains=a["busca"]))
    ag = a.get("agrupar", "cliente")
    g = defaultdict(lambda: [Z, Z, set()])
    for v in qs.only("data", "cliente", "produto", "vendedor", "cidade", "linha", "total", "kg", "nota_fiscal"):
        k = v.data.strftime("%Y-%m") if ag == "mes" else (getattr(v, ag) or "(sem)")
        g[k][0] += v.total or Z
        g[k][1] += v.kg or Z
        g[k][2].add(v.nota_fiscal or v.pk)
    tot, kg = sum((x[0] for x in g.values()), Z), sum((x[1] for x in g.values()), Z)
    linhas = sorted(g.items(), key=lambda x: x[0] if ag == "mes" else -x[1][0])
    return dict(periodo=[de, ate], total=tot, kg=kg, preco_medio_kg=(tot / kg) if kg else None, **({"vendedor": vend} if vend and not user.is_staff else {}),
                grupos=[dict(nome=k, valor=v, kg=q, preco_kg=(v / q) if q else None, notas=len(n), participacao_pct=(v / tot * 100) if tot else None)
                        for k, (v, q, n) in linhas[:_lim(a)]])


@ferramenta("pedidos_de_venda", "Pedidos de venda: os do Omie (últimos 30 dias) e os do ERP (aprovados dos orçamentos), com situação e valor.",
            {"origem": {"type": "string", "enum": ["omie", "erp", "ambos"]}, "busca": {"type": "string", "description": "Cliente ou número"}, "limite": P_LIM}, area="Vendas")
def t_pedidos(user, a):
    _exige(user, "Vendas")
    from .models import PedidoOmie, PedidoVenda
    vend = None if user.is_staff else PB.vendedor_do_usuario(user)
    b = (a.get("busca") or "").strip()
    out = {}
    if a.get("origem", "ambos") in ("omie", "ambos"):
        q = PedidoOmie.objects.atuais()
        if vend:
            q = q.filter(vendedor=vend)
        if b:
            q = q.filter(Q(cliente__icontains=b) | Q(numero__icontains=b))
        out["omie"] = [dict(numero=p.numero, cliente=p.cliente, vendedor=p.vendedor, previsao=p.data_previsao, situacao=p.situacao, etapa=p.etapa,
                            faturado=p.faturado, valor=p.valor_total, peso_kg=p.peso_liquido) for p in q.order_by("data_previsao")[:_lim(a)]]
    if a.get("origem", "ambos") in ("erp", "ambos"):
        q = PedidoVenda.objects.all()
        if vend:
            q = q.filter(vendedor=vend)
        if b:
            q = q.filter(cliente__icontains=b)
        out["erp"] = [dict(numero=p.numero, cliente=p.cliente, vendedor=p.vendedor, previsao_entrega=p.previsao_entrega, situacao=p.get_situacao_display(),
                           valor=p.total) for p in q.exclude(situacao__in=["entregue", "cancelado"]).order_by("previsao_entrega")[:_lim(a)]]
    return out


@ferramenta("orcamentos", "Orçamentos do ERP: situação (aberto, enviado, aprovado, perdido, cancelado), cliente, valor e margem; com o funil do período.",
            {"situacao": {"type": "string", "enum": ["aberto", "enviado", "aprovado", "perdido", "cancelado", "todos"]}, "de": P_DE, "ate": P_ATE,
             "busca": {"type": "string", "description": "Cliente"}, "limite": P_LIM}, area="Vendas")
def t_orcamentos(user, a):
    _exige(user, "Vendas")
    from .models import Orcamento
    de, ate = _periodo(a)
    q = Orcamento.objects.filter(data__range=(de, ate)).prefetch_related("itens")
    vend = None if user.is_staff else PB.vendedor_do_usuario(user)
    if vend:
        q = q.filter(vendedor=vend)
    if a.get("busca"):
        q = q.filter(cliente__icontains=a["busca"])
    funil = defaultdict(lambda: [0, Z])
    rows = list(q)
    for o in rows:
        funil[o.get_situacao_display()][0] += 1
        funil[o.get_situacao_display()][1] += o.total
    if a.get("situacao") and a["situacao"] != "todos":
        rows = [o for o in rows if o.situacao == a["situacao"]]
    return dict(periodo=[de, ate], funil={k: dict(quantidade=n, valor=v) for k, (n, v) in funil.items()},
                orcamentos=[dict(numero=o.numero, data=o.data, cliente=o.cliente, vendedor=o.vendedor, situacao=o.get_situacao_display(), valor=o.total,
                                 itens=[dict(produto=i.produto, quantidade=i.quantidade, unidade=i.unidade, preco=i.preco) for i in o.itens.all()][:10])
                            for o in rows[:_lim(a)]])


# ------------------------------------------------------------ estoque e compras
@ferramenta("estoque_produtos", "Estoque de produtos e matéria-prima do Omie: saldo, reservado, mínimo, custo médio e valor em estoque.",
            {"busca": P_BUSCA, "so_abaixo_do_minimo": {"type": "boolean"}, "limite": P_LIM}, area="Estoque")
def t_estoque(user, a):
    _exige(user, "Estoque", "Compras", "Produção")
    from .models import EstoqueOmie
    q = EstoqueOmie.objects.all()
    if a.get("busca"):
        q = q.filter(Q(descricao__icontains=a["busca"]) | Q(codigo__icontains=a["busca"]))
    rows = list(q.order_by("descricao"))
    if a.get("so_abaixo_do_minimo"):
        rows = [e for e in rows if e.minimo and e.saldo < e.minimo]
    return dict(itens=len(rows), valor_total=sum((e.valor for e in rows), Z),
                estoque=[dict(codigo=e.codigo, produto=e.descricao, local=e.local, saldo=e.saldo, reservado=e.reservado, minimo=e.minimo,
                              custo_medio=e.custo_medio, valor=e.valor) for e in rows[:_lim(a)]])


@ferramenta("almoxarifado", "Almoxarifado de uso e consumo (peças, EPI, limpeza...): saldo, reservado, disponível, mínimo e custo médio.",
            {"busca": P_BUSCA, "so_abaixo_do_minimo": {"type": "boolean"}, "limite": P_LIM}, area="Estoque")
def t_almox(user, a):
    _exige(user, "Estoque", "Compras", "Produção")
    from .almoxarifado import saldos
    from .models import ItemEstoque
    q = ItemEstoque.objects.filter(ativo=True)
    if a.get("busca"):
        q = q.filter(descricao__icontains=a["busca"])
    rows = list(q)
    sd = saldos([i.pk for i in rows])
    out = []
    for i in rows:
        s, r, d = sd.get(i.pk, (Z, Z, Z))
        if a.get("so_abaixo_do_minimo") and not (i.estoque_minimo and d < i.estoque_minimo):
            continue
        out.append(dict(item=i.descricao, categoria=i.get_categoria_display(), unidade=i.unidade, saldo=s, reservado=r, disponivel=d,
                        minimo=i.estoque_minimo, custo_medio=i.custo_medio, local=i.local))
    return dict(itens=out[:_lim(a)])


@ferramenta("compras", "Compras do ERP: solicitações, cotações (com o comparativo de preços) ou pedidos de compra, pela situação.",
            {"o_que": {"type": "string", "enum": ["solicitacoes", "cotacoes", "pedidos"]}, "situacao": {"type": "string", "description": "Situação (vazio = em andamento)"},
             "limite": P_LIM}, ["o_que"], area="Compras")
def t_compras(user, a):
    _exige(user, "Compras", "Estoque")
    from .models import Cotacao, PedidoCompra, Solicitacao
    o, sit, lim = a.get("o_que"), a.get("situacao"), _lim(a)
    if o == "solicitacoes":
        q = Solicitacao.objects.prefetch_related("itens").select_related("solicitante")
        q = q.filter(situacao=sit) if sit else q.exclude(situacao__in=["confirmada", "cancelada"])
        return dict(solicitacoes=[dict(numero=s.numero, data=s.data, quem=(s.solicitante.get_full_name() or s.solicitante.username) if s.solicitante else "",
                                       setor=s.setor, situacao=s.get_situacao_display(), precisa_ate=s.necessidade,
                                       itens=[f"{i.quantidade} {i.unidade} {i.descricao}" for i in s.itens.all()]) for s in q[:lim]])
    if o == "cotacoes":
        from .compras import _grade
        q = Cotacao.objects.all()
        q = q.filter(situacao=sit) if sit else q.exclude(situacao__in=["aprovada", "cancelada"])
        out = []
        for c in q[:lim]:
            itens, forns, tot, _ = _grade(c)
            out.append(dict(numero=c.numero, titulo=c.titulo, situacao=c.get_situacao_display(), total_por_fornecedor={f.nome: tot[f.pk] for f in forns},
                            itens=[dict(item=i.descricao, quantidade=i.quantidade, precos={f.nome: (p.preco if p else None) for f, p in i.linhas}) for i in itens]))
        return dict(cotacoes=out)
    q = PedidoCompra.objects.select_related("fornecedor").prefetch_related("itens")
    q = q.filter(situacao=sit) if sit else q.exclude(situacao__in=["recebido", "cancelado"])
    return dict(pedidos=[dict(numero=p.numero, fornecedor=p.fornecedor.nome, data=p.data, previsao=p.previsao, situacao=p.get_situacao_display(),
                              total=p.total, atrasado=bool(p.previsao and p.previsao < date.today())) for p in q[:lim]])


# ------------------------------------------------------------ produção e frota
@ferramenta("producao", "Produção dos apontamentos do Chão de Fábrica no período: kg OK, perdas (apara, alça, borra) e % de perda, por máquina, setor, produto, dia ou turno.",
            {"de": P_DE, "ate": P_ATE, "agrupar": {"type": "string", "enum": ["maquina", "setor", "produto", "dia", "turno"]}, "limite": P_LIM}, area="Produção")
def t_producao(user, a):
    _exige(user, "Produção")
    from .models import Apontamento
    de, ate = _periodo(a)
    ag = a.get("agrupar", "maquina")
    g = defaultdict(lambda: [Z, Z, 0])
    for ap in Apontamento.objects.filter(data__range=(de, ate)).select_related("maquina__familia__setor", "produto", "turno"):
        k = {"maquina": lambda: ap.maquina.descricao, "setor": lambda: ap.maquina.familia.setor.nome if ap.maquina.familia_id else "",
             "produto": lambda: ap.produto.nome if ap.produto_id else "(sem produto)", "dia": lambda: ap.data.isoformat(),
             "turno": lambda: str(ap.turno)}[ag]()
        g[k][0] += ap.ok_kg or Z
        g[k][1] += (ap.apara_kg or Z) + (ap.alca_kg or Z) + (ap.borra_kg or Z)
        g[k][2] += 1
    ok, perda = sum((x[0] for x in g.values()), Z), sum((x[1] for x in g.values()), Z)
    linhas = sorted(g.items(), key=lambda x: x[0] if ag == "dia" else -x[1][0])
    return dict(periodo=[de, ate], ok_kg=ok, perdas_kg=perda, perda_pct=(perda / (ok + perda) * 100) if ok + perda else None,
                grupos=[dict(nome=k, ok_kg=o, perdas_kg=p, perda_pct=(p / (o + p) * 100) if o + p else None, apontamentos=n) for k, (o, p, n) in linhas[:_lim(a)]])


@ferramenta("frota", "Frota: custos por veículo (combustível, manutenção, documentos, custo por km e km/l), cargas do período, ou documentos e CNH que vencem em 30 dias.",
            {"o_que": {"type": "string", "enum": ["custos", "cargas", "vencimentos"]}, "de": P_DE, "ate": P_ATE}, ["o_que"], area="Logística")
def t_frota(user, a):
    _exige(user, "Logística")
    from .frota import calcular_custos
    from .models import Carga, DocumentoVeiculo, Motorista
    de, ate = _periodo(a)
    if a.get("o_que") == "custos":
        return dict(periodo=[de, ate], veiculos=[dict(placa=r["v"].placa, modelo=r["v"].modelo, km=r["km"], litros=r["litros"], combustivel=r["comb"],
                                                      manutencao=r["man"], documentos=r["docs"], total=r["total"], custo_por_km=r["por_km"], km_por_litro=r["kml"],
                                                      entregas=r["entregas"]) for r in calcular_custos(de, ate)])
    if a.get("o_que") == "cargas":
        q = Carga.objects.filter(Q(data__range=(de, ate)) | Q(situacao__in=["montando", "rota"])).select_related("veiculo", "motorista").prefetch_related("entregas")
        return dict(cargas=[dict(numero=c.numero, data=c.data, veiculo=c.veiculo.placa, motorista=c.motorista.nome, situacao=c.get_situacao_display(),
                                 km=c.km_rodado, entregas=len(c.entregas.all()), entregues=sum(1 for e in c.entregas.all() if e.entregue_em)) for c in q[:200]])
    lim = date.today() + timedelta(days=30)
    return dict(documentos=[dict(veiculo=d.veiculo.placa, documento=d.get_tipo_display(), vence=d.vencimento)
                            for d in DocumentoVeiculo.objects.filter(renovado=False, vencimento__lte=lim).select_related("veiculo")],
                cnh=[dict(motorista=m.nome, vence=m.cnh_validade) for m in Motorista.objects.filter(ativo=True, cnh_validade__lte=lim)])


# ------------------------------------------------------------ JSON-RPC
def _resp(id_, result=None, erro=None):
    d = {"jsonrpc": "2.0", "id": id_}
    if erro:
        d["error"] = erro
    else:
        d["result"] = result
    return d


def _nao_autorizado(request):
    r = JsonResponse({"error": "invalid_token", "error_description": "Entre com o seu login do ERP."}, status=401)
    r["WWW-Authenticate"] = f'Bearer resource_metadata="{base(request)}/.well-known/oauth-protected-resource/mcp", scope="erp.leitura"'
    return r


def _tratar(user, m):
    met, id_, p = m.get("method"), m.get("id"), m.get("params") or {}
    if id_ is None:   # notificação (ex.: notifications/initialized): não tem resposta
        return None
    if met == "initialize":
        v = p.get("protocolVersion")
        return _resp(id_, {"protocolVersion": v if v in VERSOES else VERSOES[1], "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": "erp-plasti-manaus", "title": "ERP Plasti Manaus", "version": "1.0"},
                           "instructions": ("ERP da Plasti Manaus (fábrica de embalagens plásticas em Manaus). Só consulta. Valores em reais; "
                                            "datas AAAA-MM-DD; o padrão de período é o mês atual. O que a pessoa não tem acesso no ERP volta como erro.")})
    if met == "ping":
        return _resp(id_, {})
    if met == "tools/list":
        areas = _areas(user)
        return _resp(id_, {"tools": [f["schema"] for f in FERRAMENTAS.values() if not f["area"] or f["area"] in areas or user.is_staff
                                     or (f["area"] == "Estoque" and areas & {"Compras", "Produção"}) or (f["area"] == "Compras" and "Estoque" in areas)]})
    if met == "tools/call":
        f = FERRAMENTAS.get(p.get("name"))
        if not f:
            return _resp(id_, erro={"code": -32602, "message": f"Ferramenta desconhecida: {p.get('name')}"})
        try:
            out = f["fn"](user, p.get("arguments") or {})
            texto = json.dumps(_limpo(out), ensure_ascii=False, default=str)
            return _resp(id_, {"content": [{"type": "text", "text": texto}], "isError": False})
        except (Negado, ValueError) as e:
            return _resp(id_, {"content": [{"type": "text", "text": str(e)}], "isError": True})
        except Exception:
            log.exception("MCP %s", p.get("name"))
            return _resp(id_, {"content": [{"type": "text", "text": "Erro ao consultar o ERP. Tente de novo ou avise o administrador."}], "isError": True})
    return _resp(id_, erro={"code": -32601, "message": f"Método não suportado: {met}"})


@csrf_exempt
def endpoint(request):
    if request.method == "OPTIONS":
        r = HttpResponse(status=204)
        r["Access-Control-Allow-Origin"] = "*"
        r["Access-Control-Allow-Headers"] = "authorization, content-type, mcp-protocol-version, mcp-session-id"
        r["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        return r
    user = usuario_do_token(request)
    if not user:
        return _nao_autorizado(request)
    if request.method != "POST":
        r = HttpResponse(status=405)
        r["Allow"] = "POST"
        return r
    try:
        m = json.loads(request.body or b"{}")
    except ValueError:
        return JsonResponse(_resp(None, erro={"code": -32700, "message": "JSON inválido"}), status=400)
    if isinstance(m, list):
        outs = [x for x in (_tratar(user, i) for i in m if isinstance(i, dict)) if x]
        return JsonResponse(outs, safe=False) if outs else HttpResponse(status=202)
    out = _tratar(user, m)
    return JsonResponse(out) if out else HttpResponse(status=202)
