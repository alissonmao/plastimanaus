"""Integração com a API do Omie (https://app.omie.com.br/api/v1/).

Traz para o ERP:
- Fluxo de caixa  ← financas/mf ListarMovimentos (contas a pagar e a receber)
- Faturamento     ← produtos/nfconsultar ListarNF (itens das NF-e de saída)

A sincronização substitui os registros do período, igual à importação por planilha.
Duas empresas (inscrições estaduais 201 e 301, mesmo CNPJ): cada uma tem as suas chaves no Omie.
Sincroniza uma de cada vez (`com_empresa`) e marca cada registro com a empresa. As chaves de
Sistema → Integrações valem para a empresa cuja inscrição estadual elas abrem (descoberta sozinha).
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

import requests
from django.conf import settings
from django.db import transaction

from .calculos import codigo_produto, sem_acento
from .models import Venda

log = logging.getLogger(__name__)
URL = "https://app.omie.com.br/api/v1/"

TIPO_RECEBER = "1. Contas a Receber"
TIPO_PAGAR = "2. Contas a Pagar"


class OmieErro(Exception):
    pass


_EMP = None  # empresa sendo sincronizada agora (EmpresaOmie) ou None


def chaves_gerais() -> tuple[str, str]:
    """Chaves cadastradas em Sistema → Integrações (chaves); se não houver, as do .env do servidor."""
    from secretaria import config
    return config.obter("OMIE_APP_KEY"), config.obter("OMIE_APP_SECRET")


def chaves_da(codigo) -> tuple[str, str]:
    """Chaves de Integrações de uma empresa: 201 usa OMIE_APP_KEY/SECRET; as outras OMIE_<código>_APP_KEY/SECRET."""
    if str(codigo) == "201":
        return chaves_gerais()
    from secretaria import config
    return config.obter(f"OMIE_{codigo}_APP_KEY"), config.obter(f"OMIE_{codigo}_APP_SECRET")


def chaves() -> tuple[str, str]:
    """Chaves da empresa em sincronização (as próprias dela ou, sem elas, as de Integrações)."""
    if _EMP is not None:
        if _EMP.chaves_proprias:
            return _EMP.app_key, _EMP.app_secret
        cod = getattr(_EMP, "codigo", None)
        if cod and str(cod) != "201" and all(chaves_da(cod)):
            return chaves_da(cod)
    return chaves_gerais()


def tem_chaves_proprias(e) -> bool:
    """Empresa com chaves só dela: gravadas na empresa ou OMIE_<código>_* em Integrações (a 201 usa as gerais)."""
    return e.chaves_proprias or (str(e.codigo) != "201" and all(chaves_da(e.codigo)))


class com_empresa:
    """Faz as chamadas ao Omie com as chaves da empresa (e sem misturar o cache de cadastros entre empresas)."""
    def __init__(self, emp):
        self.emp = emp

    def __enter__(self):
        global _EMP
        self.antes, _EMP = _EMP, self.emp
        limpar_cache()
        return self.emp

    def __exit__(self, *a):
        global _EMP
        _EMP = self.antes
        limpar_cache()


def _digitos(s):
    return "".join(c for c in str(s or "") if c.isdigit())


def empresa_das_chaves(key, secret):
    """Pergunta ao Omie qual empresa essas chaves abrem: dict com razao_social, cnpj, inscricao_estadual."""
    global _EMP
    antes = _EMP
    try:
        from types import SimpleNamespace
        _EMP = SimpleNamespace(chaves_proprias=True, app_key=key, app_secret=secret)
        r = chamar("geral/empresas/", "ListarEmpresas", {"pagina": 1, "registros_por_pagina": 5}, tentativas=2)
    finally:
        _EMP = antes
    return (r.get("empresas_cadastro") or [{}])[0]


def empresas_para_sincronizar(saida=print):
    """[(empresa, aviso)] das empresas ativas com chaves. As chaves de Integrações vão para a empresa da inscrição que abrem."""
    from .models import EmpresaOmie
    todas = list(EmpresaOmie.objects.filter(ativa=True))
    lista = [e for e in todas if tem_chaves_proprias(e)]
    key, secret = chaves_gerais()
    dona = None
    if key and secret:
        info = empresa_das_chaves(key, secret)
        ie = _digitos(info.get("inscricao_estadual"))
        dona = next((e for e in EmpresaOmie.objects.all() if ie and e.ie_digitos == ie), None)
        if dona is None:  # inscrição não reconhecida: fica com a primeira empresa sem chaves próprias
            dona = next((e for e in todas if not tem_chaves_proprias(e)), None)
            if dona:
                saida(f"Aviso: as chaves de Integrações abrem a inscrição {info.get('inscricao_estadual') or '?'}, que não bate com "
                      f"nenhuma empresa; os dados foram marcados como {dona.codigo}.")
        if dona is not None and not tem_chaves_proprias(dona) and dona.ativa:
            lista.append(dona)
            if dona.razao_social != (info.get("razao_social") or dona.razao_social) or not dona.cnpj:
                EmpresaOmie.objects.filter(pk=dona.pk).update(razao_social=(info.get("razao_social") or "")[:200],
                                                              cnpj=(info.get("cnpj") or "")[:20])
    lista.sort(key=lambda e: (e.ordem, e.id))
    return lista, dona


MODELOS_EMPRESA = ("FluxoCaixa", "Venda", "SaldoContaOmie", "PedidoOmie", "ProdutoOmie", "EstoqueOmie", "MovEstoqueOmie",
                   "AuditoriaOmie", "CoberturaOmie")


def adotar_sem_empresa(emp) -> int:
    """Dados de antes das duas empresas (e planilhas importadas) ficam com a empresa das chaves de Integrações."""
    from django.apps import apps
    n = 0
    for nome in MODELOS_EMPRESA:
        m = apps.get_model("erp", nome)
        n += getattr(m, "todos", m._base_manager).filter(empresa=None).update(empresa=emp)
    return n


def marcar_interrompidas(minutos=45):
    """Sincronização que ficou "rodando" além do normal morreu (reinício do sistema, queda): marca como erro para não travar as próximas."""
    from django.utils import timezone

    from .models import SincronizacaoOmie
    return SincronizacaoOmie.objects.filter(status="rodando", inicio__lt=timezone.now() - timedelta(minutes=minutos)).update(
        status="erro", fim=timezone.now(), mensagem="Interrompida antes de terminar (o sistema foi reiniciado ou o processo caiu). Rode de novo.")


def em_andamento() -> bool:
    from .models import SincronizacaoOmie
    marcar_interrompidas()
    return SincronizacaoOmie.objects.filter(status="rodando").exists()


def configurado() -> bool:
    from .models import EmpresaOmie
    return all(chaves_gerais()) or any(tem_chaves_proprias(e) for e in EmpresaOmie.objects.filter(ativa=True))


def chamar(endpoint: str, call: str, param: dict, tentativas: int = 4) -> dict:
    key, secret = chaves()
    corpo = {"call": call, "app_key": key, "app_secret": secret, "param": [param]}
    for t in range(tentativas):
        r = requests.post(URL + endpoint, json=corpo, timeout=90)
        try:
            dados = r.json()
        except ValueError:
            dados = {}
        if r.status_code == 200 and "faultstring" not in dados:
            return dados
        msg = dados.get("faultstring") or r.text[:300]
        if "Não existem registros" in msg or "nao existem registros" in msg.lower():
            return {}
        # Consumo redundante (mesma chamada em < 60 s): o Omie exige esperar 1 minuto
        if "REDUNDANT" in msg or "redundante" in msg.lower():
            time.sleep(62)
            continue
        # Limite de requisições / instabilidade: espera e tenta de novo
        if r.status_code in (425, 429, 500, 502, 503) or "bloqueada" in msg.lower():
            time.sleep(10 * (t + 1))
            continue
        raise OmieErro(f"{call}: {msg}")
    raise OmieErro(f"{call}: Omie não respondeu após {tentativas} tentativas")


def paginar(endpoint, call, lista, param=None, por_pagina=100, chave_pag="pagina", chave_qtd="registros_por_pagina",
            chave_total="total_de_paginas"):
    pagina = 1
    while True:
        p = dict(param or {}, **{chave_pag: pagina, chave_qtd: por_pagina})
        dados = chamar(endpoint, call, p)
        for item in dados.get(lista) or []:
            yield item
        total = dados.get(chave_total) or 1
        if pagina >= total:
            return
        pagina += 1


def br(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def data_omie(s):
    if not s:
        return None
    try:
        return datetime.strptime(s.strip()[:10], "%d/%m/%Y").date()
    except ValueError:
        return None


def dec(v) -> Decimal:
    try:
        return Decimal(str(v or 0))
    except Exception:
        return Decimal(0)


# --------------------------------------------------------------------- cadastros auxiliares
_CACHE: dict = {}


def em_cache(func):
    """Guarda o resultado durante o processo (o Omie recusa a mesma consulta repetida em < 60 s). Limpo ao trocar de empresa."""
    def wrap():
        if func.__name__ not in _CACHE:
            _CACHE[func.__name__] = func()
        return _CACHE[func.__name__]
    wrap.__name__ = func.__name__
    return wrap


def limpar_cache():
    _CACHE.clear()


@em_cache
def mapa_categorias():
    cats = {c["codigo"]: c for c in paginar("geral/categorias/", "ListarCategorias", "categoria_cadastro")}
    out = {}
    for cod, c in cats.items():
        sup = cats.get(c.get("categoria_superior") or "")
        out[cod] = (c.get("descricao") or cod, (sup or {}).get("descricao") or c.get("descricao") or cod)
    return out  # codigo -> (categoria, grupo)


@em_cache
def mapa_clientes():
    return {c["codigo_cliente_omie"]: c for c in paginar("geral/clientes/", "ListarClientes", "clientes_cadastro",
                                                          {"apenas_importado_api": "N"}, por_pagina=50)}


@em_cache
def mapa_contas():
    return {c["nCodCC"]: c.get("descricao", "") for c in paginar(
        "geral/contacorrente/", "ListarResumoContasCorrentes", "conta_corrente_lista", {"apenas_importado_api": "N"})}


@em_cache
def mapa_departamentos():
    return {d["codigo"]: d.get("descricao", "") for d in paginar("geral/departamentos/", "ListarDepartamentos", "departamentos")}


@em_cache
def mapa_vendedores():
    return {v["codigo"]: v.get("nome", "") for v in paginar("geral/vendedores/", "ListarVendedores", "cadastro")}


@em_cache
def mapa_produtos():
    return {p["codigo_produto"]: p for p in paginar("geral/produtos/", "ListarProdutos", "produto_servico_cadastro",
                                                     {"apenas_importado_api": "N", "filtrar_apenas_omiepdv": "N"}, por_pagina=50)}


# --------------------------------------------------------------------- fluxo de caixa
FORMAS = {"BOL": "Boleto", "PIX": "PIX", "TRA": "Transferência", "DIN": "Dinheiro", "CRT": "Cartão de Crédito",
          "CRD": "Cartão de Crédito", "CHQ": "Cheque", "TAR": "Tarifa", "DEB": "Débito em conta"}


def situacao(status: str, natureza: str, boleto: bool) -> str | None:
    """Mesmos nomes da exportação de contas do Omie usada nas planilhas."""
    receber = natureza == "R"
    s = (status or "").upper().replace("_", "").replace(" ", "")
    if s == "CANCELADO":
        return None
    if s in ("RECEBIDO", "LIQUIDADO", "PAGO"):
        return "Recebido" if receber else "Pago"
    if s == "PAGTOPARCIAL":
        return "Recebido Parcialmente" if receber else "Pago Parcialmente"
    base = {"ATRASADO": "Atrasado", "VENCEHOJE": "Vence hoje", "AVENCER": "A vencer", "EMABERTO": "A vencer"}.get(s, (status or "").title())
    return f"{base} (boleto gerado)" if boleto else base


def buscar_fluxo(de: date, ate: date) -> list[dict]:
    cats, clis, contas, deps = mapa_categorias(), mapa_clientes(), mapa_contas(), mapa_departamentos()
    vends = mapa_vendedores()
    excluir = {sem_acento(c) for c in settings.OMIE_EXCLUIR_CONTAS}
    rows = []
    for mov in paginar("financas/mf/", "ListarMovimentos", "movimentos",
                       {"dDtEmisDe": br(de), "dDtEmisAte": br(ate), "cExibirDepartamentos": "S", "cTpLancamento": "CPCR"},
                       por_pagina=50, chave_pag="nPagina", chave_qtd="nRegPorPagina", chave_total="nTotPaginas"):
        d, r = mov.get("detalhes", {}), mov.get("resumo", {})
        if sem_acento(contas.get(d.get("nCodCC")) or "") in excluir:
            continue
        nat = d.get("cNatureza")
        if nat not in ("P", "R"):
            continue
        sit = situacao(d.get("cStatus"), nat, bool(d.get("cNumBoleto")))
        if sit is None:
            continue
        sinal = Decimal(1) if nat == "R" else Decimal(-1)
        cli = clis.get(d.get("nCodCliente")) or {}
        # Título com várias categorias/departamentos: usa a de maior valor
        cat_cod = max(mov.get("categorias") or [{"cCodCateg": d.get("cCodCateg"), "nDistrValor": 0}],
                      key=lambda c: c.get("nDistrValor") or 0).get("cCodCateg") or d.get("cCodCateg")
        categoria, grupo = cats.get(cat_cod, (cat_cod or "(sem)", cat_cod or "(sem)"))
        dep = max(mov.get("departamentos") or [{}], key=lambda x: x.get("nDistrValor") or 0).get("cCodDepartamento")
        pago = dec(r.get("nValPago"))
        rows.append(dict(
            fornecedor=cli.get("nome_fantasia") or cli.get("razao_social") or "—",  # igual à exportação do Omie
            categoria=categoria, grupo=grupo,
            data_emissao=data_omie(d.get("dDtEmissao")) or data_omie(d.get("dDtRegistro")) or de,
            data_pagamento=data_omie(d.get("dDtPagamento")) if pago else None,
            departamento=deps.get(dep) or "N/D", cnpj_cpf=d.get("cCPFCNPJCliente") or cli.get("cnpj_cpf") or None,
            forma_pagamento=FORMAS.get(d.get("cTipo") or "", "N/D"), situacao=sit, tipo=TIPO_RECEBER if nat == "R" else TIPO_PAGAR,
            valor_conta=sinal * dec(d.get("nValorTitulo")), valor_pago=sinal * pago,
            conta_corrente=contas.get(d.get("nCodCC")) or None,
            data_vencimento=data_omie(d.get("dDtVenc")), data_previsao=data_omie(d.get("dDtPrevisao")),
            numero_documento=(d.get("cNumDocFiscal") or d.get("cNumTitulo") or "").strip() or None,
            parcela=(d.get("cNumParcela") or "").strip() or None, omie_codigo=d.get("nCodTitulo"),
            observacao=(d.get("observacao") or "").strip() or None,
            # Vendedor do título; se o título não tiver, o vendedor do cadastro do cliente
            vendedor=(vends.get(d.get("nCodVendedor")) or vends.get((cli.get("recomendacoes") or {}).get("codigo_vendedor")) or None) if nat == "R" else None,
        ))
    return rows


# --------------------------------------------------------------------- faturamento
LINHAS_PADRAO = ("Sacola", "Saco de lixo", "Outros sacos", "Bobina", "Masterbatch")


def _historico_produtos():
    """Linha, grupo, cor, produto simplificado e kg/unidade já usados nas planilhas, por código do produto."""
    hist = {}
    kg = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for v in Venda.objects.order_by("data").only("produto", "linha", "grupo", "cor", "produto_simplificado", "familia", "kg", "quantidade"):
        cod = codigo_produto(v.produto)
        hist[cod] = (v.linha, v.grupo, v.cor, v.produto_simplificado, v.familia)
        if v.kg and v.quantidade:
            kg[cod][0] += v.kg; kg[cod][1] += v.quantidade
    return hist, {c: k / q for c, (k, q) in kg.items() if q}


def _chave_linha(s) -> str:
    """'BOBINAS' e 'Bobina', 'SACOS DE LIXO' e 'Saco de lixo' dão a mesma chave (sem acento, minúsculas, singular)."""
    return " ".join(p[:-1] if len(p) > 3 and p.endswith("s") else p for p in sem_acento(s).split())


def linha_padrao(nome, conhecidas=None) -> str | None:
    """Nome de linha trocado pela forma usada nas telas (BOBINAS → Bobina, SACOLAS → Sacola); sem equivalente, fica como veio."""
    if not nome:
        return nome
    return {_chave_linha(l): l for l in (conhecidas or LINHAS_PADRAO)}.get(_chave_linha(nome), nome)


def _refs_nfe(o):
    """Chaves (44 dígitos) das NF-e referenciadas (refNFe), procuradas em qualquer lugar da nota."""
    achadas = []
    if isinstance(o, dict):
        for k, v in o.items():
            if k.lower() in ("refnfe", "crefnfe", "chave_nfe_referenciada") and isinstance(v, str) and len(_digitos(v)) == 44:
                achadas.append(_digitos(v))
            else:
                achadas += _refs_nfe(v)
    elif isinstance(o, list):
        for v in o:
            achadas += _refs_nfe(v)
    return achadas


def cabecalho_nf(nf, clis, vends, tipo="saida") -> dict | None:
    """Cabeçalho da NF-e (todas as situações) para Faturamento → Todas as notas / Notas canceladas / Notas devolvidas."""
    ide = nf.get("ide", {}) or {}
    compl = nf.get("compl", {}) or {}
    numero = str(ide.get("nNF") or "").strip()
    emissao = data_omie(ide.get("dEmi"))
    if not numero or not emissao:
        return None
    from .models import NotaFiscalOmie as N
    if ide.get("dCan") or str((nf.get("info") or {}).get("cCancelada") or "").upper() == "S":
        sit = N.CANCELADA
    elif ide.get("cDeneg") == "S":
        sit = N.DENEGADA
    elif ide.get("finNFe") in ("4",):
        sit = N.DEVOLUCAO
    else:
        sit = N.AUTORIZADA
    dest = nf.get("nfDestInt", {}) or {}
    cli = clis.get(dest.get("nCodCli")) or {}
    ped = nf.get("pedido") or {}
    tit = (nf.get("titulos") or [{}])[0] or {}
    tot = (nf.get("total") or {}).get("ICMSTot") or {}
    det = nf.get("det") or []
    valor = dec(tot.get("vNF")) or sum((dec((i.get("prod") or {}).get("vTotItem") or (i.get("prod") or {}).get("vProd")) for i in det), Decimal(0))
    id_omie = compl.get("nIdNF") or nf.get("nIdNF") or nf.get("nCodNF")
    try:
        id_omie = int(id_omie) if id_omie else None
    except (TypeError, ValueError):
        id_omie = None
    cfops = {}
    for i in det:
        pr = i.get("prod") or {}
        cf = str(pr.get("CFOP") or pr.get("cfop") or pr.get("cCFOP") or "").replace(".", "").strip()
        if cf:
            cfops[cf] = float(Decimal(str(cfops.get(cf, 0))) + dec(pr.get("vTotItem") or pr.get("vProd")))
    imp = dict(impostos_lidos=any(k in tot for k in ("vICMS", "vPIS", "vCOFINS", "vIPI")),
               valor_produtos=dec(tot.get("vProd")), desconto=dec(tot.get("vDesc")), frete=dec(tot.get("vFrete")),
               base_icms=dec(tot.get("vBC")), icms=dec(tot.get("vICMS")), icms_st=dec(tot.get("vST")),
               icms_desonerado=dec(tot.get("vICMSDeson")), ipi=dec(tot.get("vIPI")), pis=dec(tot.get("vPIS")),
               cofins=dec(tot.get("vCOFINS")), tributos_aprox=dec(tot.get("vTotTrib")), cfops=cfops)
    return dict(**imp, id_omie=id_omie, numero=numero, serie=str(ide.get("serie") or "").strip()[:5],
                chave=str(compl.get("cChaveNFe") or nf.get("cChaveNFe") or "").strip()[:60], emissao=emissao,
                cancelada_em=data_omie(ide.get("dCan")) if ide.get("dCan") else None, situacao=sit,
                cliente=(cli.get("razao_social") or dest.get("cRazao") or "—")[:300],
                cnpj_cpf=(dest.get("cnpj_cpf") or cli.get("cnpj_cpf") or "")[:30],
                cidade=(cli.get("cidade") or "").split(" (")[0].title()[:120], estado=(cli.get("estado") or "")[:2],
                vendedor=(vends.get(ped.get("nIdVendedor") or tit.get("nCodVendedor")) or "")[:200],
                pedido=str(ped.get("cNumPedido") or "")[:60], valor=valor, itens=len(det), tipo=tipo,
                nf_referenciada=(_refs_nfe(nf) or [""])[0][:60])


def gravar_notas(cabecalhos, empresa_id, hoje=None) -> tuple[int, list, list]:
    """Grava os cabeçalhos das NF-e. Devolve (gravadas, canceladas agora, devoluções novas).
    "Cancelada agora" = o ERP já conhecia a nota como válida e ela virou cancelada, ou chegou cancelada há até 3 dias
    (na primeira leitura, o histórico de canceladas entra sem gerar alerta). "Devolução nova" = nota de devolução de
    cliente que o ERP ainda não conhecia, emitida há até 3 dias."""
    from django.utils import timezone
    from .models import NotaFiscalOmie as N
    hoje = hoje or date.today()
    agora = timezone.now()
    novas_canceladas, novas_devolucoes = [], []
    with transaction.atomic():
        existentes = {(n.tipo, n.serie, n.numero): n for n in N.todos.filter(empresa_id=empresa_id,
                                                                             numero__in=[c["numero"] for c in cabecalhos])}
        for c in cabecalhos:
            c.setdefault("tipo", "saida")
            n = existentes.get((c["tipo"], c["serie"], c["numero"]))
            era = n.situacao if n else None
            if c["situacao"] == N.DEVOLUCAO and c["tipo"] == "entrada" and era is None and c["emissao"] >= hoje - timedelta(days=3):
                c["devolucao_vista_em"] = agora
            if n is None:
                n = N(empresa_id=empresa_id, **c)
            else:
                for k, v in c.items():
                    setattr(n, k, v)
            if c["situacao"] == N.CANCELADA and not n.cancelamento_visto_em:
                if (era and era != N.CANCELADA) or (era is None and (c["cancelada_em"] or hoje) >= hoje - timedelta(days=3)):
                    n.cancelamento_visto_em = agora
                    novas_canceladas.append(n)
            elif c["situacao"] != N.CANCELADA:
                n.cancelamento_visto_em = None
            if c.get("devolucao_vista_em"):
                novas_devolucoes.append(n)
            n.save()
            existentes[(c["tipo"], c["serie"], c["numero"])] = n
    return len(cabecalhos), novas_canceladas, novas_devolucoes


def buscar_notas_extras(de: date, ate: date) -> list[dict]:
    """Cabeçalhos que a leitura do faturamento não traz: as NF-e de saída CANCELADAS (o Omie só devolve as canceladas
    com filtrar_por_status="C") e as notas de ENTRADA de devolução de cliente (finalidade 4)."""
    clis, vends = mapa_clientes(), mapa_vendedores()
    out = []
    base = {"dEmiInicial": br(de), "dEmiFinal": br(ate), "apenas_importado_api": "N"}
    for nf in paginar("produtos/nfconsultar/", "ListarNF", "nfCadastro", dict(base, tpNF="1", filtrar_por_status="C"), por_pagina=100):
        c = cabecalho_nf(nf, clis, vends)
        if c:
            from .models import NotaFiscalOmie as N
            c["situacao"] = N.CANCELADA          # veio da lista de canceladas
            c["cancelada_em"] = c["cancelada_em"] or None
            out.append(c)
    for nf in paginar("produtos/nfconsultar/", "ListarNF", "nfCadastro", dict(base, tpNF="0", filtrar_por_status="N"), por_pagina=100):
        if str((nf.get("ide") or {}).get("finNFe") or "") != "4":
            continue                             # só as notas de devolução (entradas de compra ficam de fora)
        c = cabecalho_nf(nf, clis, vends, tipo="entrada")
        if c:
            out.append(c)
    return out


def url_danfe(nota) -> str:
    """Endereço do PDF da DANFE no Omie (Utilitários de NF-e). Usa as chaves da empresa da nota."""
    if not nota.id_omie:
        raise OmieErro("Esta nota ainda não tem o código do Omie; ela é preenchida na próxima sincronização.")
    with com_empresa(nota.empresa) if nota.empresa_id else _nada():
        d = chamar("produtos/notafiscalutil/", "GetUrlDanfe", {"nCodNF": nota.id_omie})
    url = d.get("cUrlDanfe") or next((v for k, v in d.items() if "url" in k.lower() and isinstance(v, str) and v.startswith("http")), "")
    if not url:
        raise OmieErro("O Omie não devolveu o endereço da DANFE desta nota.")
    return url


class _nada:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def buscar_vendas(de: date, ate: date, notas: list | None = None) -> list[dict]:
    """Itens das NF-e válidas (faturamento). Se vier a lista `notas`, junta nela o cabeçalho de todas as NF-e, até as canceladas."""
    clis, prods, vends = mapa_clientes(), mapa_produtos(), mapa_vendedores()
    hist, kg_un = _historico_produtos()
    rows = []
    for nf in paginar("produtos/nfconsultar/", "ListarNF", "nfCadastro",
                      {"dEmiInicial": br(de), "dEmiFinal": br(ate), "tpNF": "1", "filtrar_por_status": "N",
                       "apenas_importado_api": "N", "cDetalhesPedido": "S"}, por_pagina=50):
        ide = nf.get("ide", {})
        if notas is not None:
            cab = cabecalho_nf(nf, clis, vends)
            if cab:
                notas.append(cab)
        if ide.get("dCan") or ide.get("cDeneg") == "S" or ide.get("finNFe") in ("4",):  # cancelada/denegada/devolução
            continue
        dest = nf.get("nfDestInt", {})
        cli = clis.get(dest.get("nCodCli")) or {}
        ped = nf.get("pedido") or {}
        tit = (nf.get("titulos") or [{}])[0]
        vendedor = vends.get(ped.get("nIdVendedor") or tit.get("nCodVendedor"))
        data_nf = data_omie(ide.get("dEmi"))
        for item in nf.get("det") or []:
            p = item.get("prod", {})
            cod = (p.get("cProd") or "").strip()
            cad = prods.get((item.get("nfProdInt") or {}).get("nCodProd")) or {}
            linha, grupo, cor, simpl, familia = hist.get(cod, (None, None, None, None, None))
            qtd = dec(p.get("qCom"))
            peso = kg_un.get(cod) or (dec(cad.get("peso_liq")) or None)
            rows.append(dict(
                data=data_nf, cliente=cli.get("razao_social") or dest.get("cRazao") or "—",
                produto=f"{cod} - {p.get('xProd', '').strip()}", linha=linha_padrao(linha or cad.get("descricao_familia")) or "(sem linha)",
                quantidade=qtd, valor_unitario=dec(p.get("vUnCom")), total=dec(p.get("vTotItem") or p.get("vProd")),
                kg=(qtd * peso).quantize(Decimal("0.001")) if peso else None,
                familia=familia or cod, descricao=p.get("xProd") or None, grupo=grupo, cor=cor, produto_simplificado=simpl,
                nota_fiscal=str(ide.get("nNF") or "") or None, tipo_documento="Nota Fiscal",
                orcamento=str(ped.get("cNumPedido") or "") or None, bairro=cli.get("bairro") or None,
                cidade=(cli.get("cidade") or "").split(" (")[0].title() or None, estado=cli.get("estado") or None,
                vendedor=vendedor or None, cnpj_cpf=dest.get("cnpj_cpf") or cli.get("cnpj_cpf") or None,
                unidade=p.get("uCom") or None,
            ))
    return [r for r in rows if r["data"]]


# --------------------------------------------------------------------- gravação
def substituir(modelo, campo_data, de, ate, rows, manter=None):
    with transaction.atomic():
        qs = modelo.objects.filter(**{f"{campo_data}__range": (de, ate)})
        if manter:
            qs = qs.exclude(**manter)
        apagados, _ = qs.delete()
        modelo.objects.bulk_create([modelo(**r) for r in rows], batch_size=500)
    return apagados


def sincronizar(de: date, ate: date, fluxo=True, vendas=True, saida=print, registro=None, empresa=None, so_notas=False) -> str:
    """Sincroniza o período de uma empresa (a de `com_empresa`, se não vier `empresa`)."""
    if not configurado():
        raise OmieErro("Cadastre as chaves do Omie em Sistema → Integrações (chaves)")
    emp = empresa or _EMP
    eid = emp.pk if emp is not None else None
    limpar_cache()
    partes = []
    if fluxo:
        from . import auditoria
        rows = buscar_fluxo(de, ate)
        antes = auditoria.foto(de, ate, eid)
        if not rows and len(antes) > 20:  # proteção: resposta vazia do Omie não apaga o ERP nem gera "exclusões" falsas
            raise OmieErro(f"O Omie não devolveu lançamentos para {br(de)} a {br(ate)}, mas o ERP tem {len(antes)}. Nada foi alterado.")
        mudancas = auditoria.comparar(antes, rows, registro)
        for m in mudancas:
            m.empresa_id = eid
        from . import fontes
        ap = fontes.substituir_omie("fluxo", de, ate, rows, eid)  # troca só o que veio do Omie; a planilha fica escondida nesses dias
        n = auditoria.gravar(mudancas) if antes else 0  # primeira leitura do período: só guarda a "foto"
        partes.append(f"Fluxo de caixa: {len(rows)} lançamentos ({ap} substituídos); auditoria: {n} mudança{'s' if n != 1 else ''}")
        saida(partes[-1])
    if vendas:
        from . import fontes
        notas = []
        rows = buscar_vendas(de, ate, notas)
        # Troca só o que veio do Omie; a planilha fica escondida nesses dias (recibos da planilha continuam valendo).
        # so_notas (busca do Fiscal): guarda só as notas e os impostos, sem regravar o faturamento do período.
        ap = 0 if so_notas else fontes.substituir_omie("vendas", de, ate, rows, eid)
        try:
            notas += buscar_notas_extras(de, ate)
        except Exception as e:   # as canceladas e devoluções não podem derrubar o faturamento
            saida(f"Notas canceladas/devoluções: {e}")
        n_nf, canceladas, devolucoes = gravar_notas(notas, eid)
        partes.append((f"Notas fiscais (só notas e impostos): {n_nf} notas" if so_notas else f"Faturamento: {len(rows)} itens de NF ({ap} substituídos); {n_nf} notas")
                      + (f", {len(canceladas)} cancelada{'s' if len(canceladas) != 1 else ''} agora" if canceladas else "")
                      + (f", {len(devolucoes)} devoluç{'ões' if len(devolucoes) != 1 else 'ão'} nova{'s' if len(devolucoes) != 1 else ''}" if devolucoes else ""))
        saida(partes[-1])
    return "; ".join(partes)


# --------------------------------------------------------------------- saldos das contas
def atualizar_saldos(saida=print) -> int:
    """Lê o saldo atual de cada conta corrente (ListarExtrato). Só leitura no Omie."""
    from .models import SaldoContaOmie
    hoje = date.today()
    n = 0
    for c in paginar("geral/contacorrente/", "ListarResumoContasCorrentes", "conta_corrente_lista", {"apenas_importado_api": "N"}):
        r = chamar("financas/extrato/", "ListarExtrato", {"nCodCC": c["nCodCC"], "dPeriodoInicial": br(hoje - timedelta(days=1)),
                                                          "dPeriodoFinal": br(hoje)})
        if "nSaldoAtual" not in r:
            continue
        SaldoContaOmie._base_manager.update_or_create(empresa=_EMP, codigo=c["nCodCC"], defaults=dict(
            descricao=(r.get("cDescricao") or c.get("descricao") or "").strip(), saldo=dec(r["nSaldoAtual"]),
            fluxo_caixa=r.get("cFluxoCaixa", "S") == "S"))
        n += 1
    saida(f"Saldos de {n} contas atualizados")
    return n


# --------------------------------------------------------------------- pedidos de venda
ETAPAS_PEDIDO = {"00": "Proposta/Orçamento", "10": "Pedido de venda", "20": "Separar estoque", "30": "Em separação",
                 "40": "Separado", "50": "Faturar", "60": "Faturado", "70": "Entregue", "80": "Concluído"}


def _pedido(p, clientes, vendedores):
    cab, info = p.get("cabecalho") or {}, p.get("infoCadastro") or {}
    tot, adic = p.get("total_pedido") or {}, p.get("informacoes_adicionais") or {}
    cli = clientes.get(cab.get("codigo_cliente")) or {}
    etapa = str(cab.get("etapa") or "")
    cancelado, devolvido, faturado = info.get("cancelado") == "S", info.get("devolvido") == "S", info.get("faturado") == "S"
    situacao = ("Cancelado" if cancelado else "Devolvido" if devolvido else "Faturado" if faturado
                else ETAPAS_PEDIDO.get(etapa, f"Etapa {etapa}"))
    parcelas = (p.get("lista_parcelas") or {}).get("parcela") or []
    itens = []
    for d in p.get("det") or []:
        pr = d.get("produto") or {}
        itens.append(dict(codigo_produto=str(pr.get("codigo") or ""), descricao=(pr.get("descricao") or "")[:300],
                          unidade=(pr.get("unidade") or "")[:10], quantidade=dec(pr.get("quantidade")),
                          valor_unitario=dec(pr.get("valor_unitario")), valor_desconto=dec(pr.get("valor_desconto")),
                          valor_total=dec(pr.get("valor_total"))))
    return dict(
        codigo=cab.get("codigo_pedido"), numero=str(cab.get("numero_pedido") or ""), data_previsao=data_omie(cab.get("data_previsao")),
        data_inclusao=data_omie(info.get("dInc")), data_alteracao=data_omie(info.get("dAlt")),
        cliente=(cli.get("razao_social") or cli.get("nome_fantasia") or str(cab.get("codigo_cliente") or ""))[:300],
        cnpj_cpf=(cli.get("cnpj_cpf") or "")[:30], vendedor=(vendedores.get(adic.get("codVend")) or "")[:200],
        etapa=etapa[:4], situacao=situacao, faturado=faturado, cancelado=cancelado, devolvido=devolvido,
        valor_mercadorias=dec(tot.get("valor_mercadorias")), valor_descontos=dec(tot.get("valor_descontos")),
        valor_total=dec(tot.get("valor_total_pedido")), qtd_itens=len(itens),
        peso_liquido=dec((p.get("frete") or {}).get("peso_liquido")),
        parcelas=", ".join(f"{x.get('data_vencimento', '')} R$ {x.get('valor', 0)}" for x in parcelas)[:300],
        observacao=((p.get("observacoes") or {}).get("obs_venda") or "")), itens


def sincronizar_pedidos(saida=print) -> int:
    """Traz todos os pedidos de venda do Omie e substitui a cópia local. Só leitura no Omie."""
    from django.db import transaction
    from .models import PedidoItemOmie, PedidoOmie
    clientes, vendedores = mapa_clientes(), mapa_vendedores()
    lidos = [_pedido(p, clientes, vendedores) for p in paginar("produtos/pedido/", "ListarPedidos", "pedido_venda_produto",
                                                               {"apenas_importado_api": "N"}, por_pagina=50)]
    lidos = [x for x in lidos if x[0]["codigo"]]
    meus = PedidoOmie._base_manager.filter(empresa=_EMP)
    if not lidos and meus.count() > 20:
        raise OmieErro("Omie não devolveu nenhum pedido; a cópia local foi mantida")
    with transaction.atomic():
        meus.delete()
        objs = PedidoOmie._base_manager.bulk_create([PedidoOmie(**cab, empresa=_EMP) for cab, _ in lidos], batch_size=500)
        PedidoItemOmie.objects.bulk_create([PedidoItemOmie(pedido=o, **it) for o, (_, itens) in zip(objs, lidos) for it in itens],
                                           batch_size=1000)
    saida(f"{len(lidos)} pedidos do Omie atualizados")
    return len(lidos)


# ===================================================================== Estoque (só leitura)
TIPOS_ITEM = {"00": "Revenda", "01": "Matéria-prima", "02": "Embalagem", "03": "Produto em processo", "04": "Produto acabado",
              "05": "Subproduto", "06": "Produto intermediário", "07": "Uso e consumo", "08": "Ativo imobilizado",
              "09": "Serviço", "10": "Outros insumos", "99": "Outros"}
MOV_INICIO = date(2025, 12, 1)   # início do uso do estoque no Omie
HORA_COMPLETA = 3                # de madrugada traz o histórico inteiro; nas outras horas só os 2 últimos meses


def _pag_estoque(endpoint, call, lista, param):
    # o Omie devolve no máximo 100 por página nessas listas
    return paginar(endpoint, call, lista, param, por_pagina=100, chave_pag="nPagina", chave_qtd="nRegPorPagina",
                   chave_total="nTotPaginas")


def _meses(ini, fim):
    d = ini.replace(day=1)
    while d <= fim:
        prox = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        yield max(d, ini), min(prox - timedelta(days=1), fim)
        d = prox


def _produto(p):
    info = p.get("info") or {}
    return dict(codigo_produto=p.get("codigo_produto"), codigo=str(p.get("codigo") or "")[:60], descricao=(p.get("descricao") or "")[:300],
                familia=(p.get("descricao_familia") or "")[:120], unidade=(p.get("unidade") or "")[:10],
                tipo_item=TIPOS_ITEM.get(str(p.get("tipoItem") or ""), str(p.get("tipoItem") or ""))[:40],
                ncm=(p.get("ncm") or "")[:20], ean=(p.get("ean") or "")[:30], peso_liquido=dec(p.get("peso_liq")),
                peso_bruto=dec(p.get("peso_bruto")), estoque_minimo=dec(p.get("estoque_minimo")), preco=dec(p.get("valor_unitario")),
                inativo=p.get("inativo") == "S", alterado_em=data_omie(info.get("dAlt")))


def sincronizar_estoque(saida=print, hoje=None, completo=None) -> str:
    """Traz do Omie o cadastro de produtos, a posição de estoque de cada local e as movimentações,
    e substitui a cópia local. Só leitura no Omie.
    As movimentações vêm mês a mês e local por local: com período longo ou sem local o Omie corta registros.
    Sem `completo`, refaz só os 2 últimos meses (exceto de madrugada ou com a cópia vazia)."""
    from django.db import transaction
    from .models import EstoqueOmie, MovEstoqueOmie, ProdutoOmie
    hoje = hoje or date.today()
    if completo is None:
        completo = datetime.now().hour == HORA_COMPLETA or not MovEstoqueOmie._base_manager.filter(empresa=_EMP).exists()
    inicio = MOV_INICIO if completo else max(MOV_INICIO, (hoje.replace(day=1) - timedelta(days=1)).replace(day=1))
    produtos = [_produto(p) for p in paginar("geral/produtos/", "ListarProdutos", "produto_servico_cadastro",
                                             {"apenas_importado_api": "N", "filtrar_apenas_omiepdv": "N"}, por_pagina=100)]
    produtos = [p for p in produtos if p["codigo_produto"]]
    locais = list(_pag_estoque("estoque/local/", "ListarLocaisEstoque", "locaisEncontrados", {}))
    nome_local = {l["codigo_local_estoque"]: (l.get("descricao") or l.get("codigo") or "")[:80] for l in locais}
    posicao = []
    for l in locais:
        if l.get("inativo") == "S":
            continue
        for p in _pag_estoque("estoque/consulta/", "ListarPosEstoque", "produtos",
                              {"dDataPosicao": br(hoje), "cExibeTodos": "N", "codigo_local_estoque": l["codigo_local_estoque"]}):
            saldo, cmc = dec(p.get("nSaldo")), dec(p.get("nCMC"))
            posicao.append(dict(local=nome_local[l["codigo_local_estoque"]], local_codigo=(l.get("codigo") or "")[:10],
                                codigo_produto=p.get("nCodProd"), codigo=str(p.get("cCodigo") or "")[:60],
                                descricao=(p.get("cDescricao") or "")[:300], saldo=saldo, fisico=dec(p.get("fisico")),
                                reservado=dec(p.get("reservado")), pendente=dec(p.get("nPendente")), minimo=dec(p.get("estoque_minimo")),
                                custo_medio=cmc, preco=dec(p.get("nPrecoUnitario")), valor=round(saldo * cmc, 2)))
    movs = {}
    ativos = [l for l in locais if l.get("inativo") != "S"]
    lista_movs = (m for a, b in _meses(inicio, hoje) for l in ativos
                  for m in _pag_estoque("estoque/consulta/", "ListarMovimentoEstoque", "movProdutoListar",
                                        {"dDtInicial": br(a), "dDtFinal": br(b), "codigo_local_estoque": l["codigo_local_estoque"]}))
    for m in lista_movs:
        d = data_omie(m.get("dtMov"))
        if not m.get("idMov") or not d:
            continue
        movs[m["idMov"]] = dict(id_mov=m["idMov"], data=d, local=nome_local.get(m.get("codigo_local_estoque"), "")[:80],
                                codigo_produto=m.get("idProd") or 0, descricao=(m.get("descricao") or "")[:300],
                                tipo=(m.get("tipo") or "")[:10], origem=(m.get("codOrigem") or "")[:10],
                                origem_desc=(m.get("desOrigem") or "")[:120], documento=str(m.get("numDoc") or "")[:60],
                                pedido=str(m.get("numPedido") or "")[:120], quantidade=dec(m.get("qtde")), saldo=dec(m.get("saldo")),
                                custo_medio=dec(m.get("cmc")), cancelado=m.get("cancelamento") == "S", devolucao=m.get("devolucao") == "S")
    if not produtos and ProdutoOmie._base_manager.filter(empresa=_EMP).count() > 20:
        raise OmieErro("Omie não devolveu nenhum produto; a cópia local do estoque foi mantida")
    vistos = set()
    posicao = [p for p in posicao if p["codigo_produto"] and (p["local"], p["codigo_produto"]) not in vistos
               and not vistos.add((p["local"], p["codigo_produto"]))]
    emp = _EMP
    with transaction.atomic():
        ProdutoOmie._base_manager.filter(empresa=emp).delete()
        ProdutoOmie._base_manager.bulk_create([ProdutoOmie(**p, empresa=emp) for p in produtos], batch_size=500)
        EstoqueOmie._base_manager.filter(empresa=emp).delete()
        EstoqueOmie._base_manager.bulk_create([EstoqueOmie(**p, empresa=emp) for p in posicao], batch_size=500)
        mv = MovEstoqueOmie._base_manager.filter(empresa=emp)
        mv.filter(data__gte=inicio).delete()
        mv.filter(id_mov__in=list(movs)).delete()
        MovEstoqueOmie._base_manager.bulk_create([MovEstoqueOmie(**m, empresa=emp) for m in movs.values()], batch_size=1000)
    msg = (f"Estoque: {len(produtos)} produtos, {len(posicao)} saldos em {len(nome_local)} locais, {len(movs)} movimentações "
           f"desde {inicio:%d/%m/%Y}" + (" (histórico completo)" if completo else ""))
    saida(msg)
    return msg
