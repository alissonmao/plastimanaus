"""Conciliação bancária (Financeiro → Contas → Conciliação bancária): extrato OFX do Itaú, Bradesco e Santander.

Importar: OFX 1.02 (SGML) ou 2.x, sem biblioteca; texto UTF-8 ou cp1252; valor com vírgula ou ponto; data = 8 primeiros
dígitos do DTPOSTED. Linhas "SALDO ..." (o Itaú manda como crédito) ficam fora e servem para conferir a leitura.
Reimportar apaga as linhas da conta no período que ninguém conferiu e grava de novo; as conferidas à mão ficam (pela chave
data|valor|histórico|ordem entre iguais, porque o FITID muda entre exportações).

Tipo da linha (pelo histórico): transferencia (cita a própria empresa: entre contas próprias), banco (tarifa, rendimento,
juros, IOF), boletos (crédito de boletos recebidos no dia), recebimento (outros créditos) e pagamento (outros débitos).
O par é procurado na hora, sem gravar, nas Entradas e Saídas do Omie (título com valor pago e data de pagamento):
  recebimento → título a receber pago com o mesmo valor até 3 dias; senão a soma dos títulos do mesmo cliente no mesmo dia;
  boletos     → soma dos títulos a receber pagos por boleto no dia (ou até 3 dias antes);
  pagamento   → título a pagar pago com o mesmo valor até 3 dias; senão a soma do mesmo fornecedor no mesmo dia;
  transferencia → linha de valor oposto na outra conta importada (até 2 dias).
Título cuja conta corrente no Omie é de outro banco não serve; conta sem banco reconhecível serve.
"Conferido" (com observação) tira a linha das pendências. Lado do Omie: títulos pagos nos dias que o extrato cobre que
nenhuma linha usou (baixado no Omie sem aparecer no banco).
"""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from .seguro import voltar as voltar_seguro
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import calculos as C
from .models import ExtratoArquivo, ExtratoLinha, FluxoCaixa
from .views import _data

Z = Decimal(0)
JANELA = 3
BANKID = {"237": "bradesco", "0237": "bradesco", "341": "itau", "0341": "itau", "33": "santander", "033": "santander", "0033": "santander"}
BANCOS = {"itau": "Itaú", "bradesco": "Bradesco", "santander": "Santander"}
TIPOS = {"recebimento": "Recebimento", "boletos": "Boletos do dia", "transferencia": "Entre contas próprias",
         "pagamento": "Pagamento", "banco": "Tarifa / rendimento"}
SIT = {"conciliado": ("Conciliado", "ok"), "conferido": ("Conferido", "ok"), "diferenca": ("Diferença", "warn"),
       "sem_par": ("Sem par no Omie", "neg"), "info": ("Conferir", "")}
PROPRIA = re.compile(r"PLASTI\s*MANAUS|PLASTIMANAUS")


# ------------------------------------------------------------ leitura do OFX
def _num(s):
    s = (s or "").strip().replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return Decimal(s or "0")


def ler_ofx(b: bytes):
    """{'banco', 'conta', 'linhas': [{data, valor, memo, fitid}], 'saldos': [(data, valor)], 'anterior'}."""
    try:
        t = b.decode("utf-8")
    except UnicodeDecodeError:
        t = b.decode("cp1252", "replace")

    def tag(blk, k):
        m = re.search(rf"<{k}>([^<\r\n]*)", blk, re.I)
        return m.group(1).strip() if m else ""
    bankid, conta = tag(t, "BANKID"), tag(t, "ACCTID")
    if not conta or "<STMTTRN>" not in t.upper():
        raise ValueError("o arquivo não parece um extrato OFX")
    linhas, saldos, anterior = [], [], None
    for blk in re.findall(r"<STMTTRN>(.*?)</STMTTRN>", t, re.S | re.I):
        try:
            dia = datetime.strptime(tag(blk, "DTPOSTED")[:8], "%Y%m%d").date()
        except ValueError:
            continue
        v, memo = _num(tag(blk, "TRNAMT")), " ".join((tag(blk, "MEMO") or tag(blk, "NAME")).split())
        mu = C.sem_acento(memo).upper()
        if mu.startswith("SALDO ANTERIOR"):
            anterior = v
        elif mu.startswith("SALDO"):
            saldos.append((dia, v))
        else:
            linhas.append(dict(data=dia, valor=v, memo=memo[:300], fitid=tag(blk, "FITID")[:80]))
    banco = BANKID.get(bankid.lstrip("0").rjust(3, "0"), BANKID.get(bankid, ""))
    return dict(banco=banco, bankid=bankid, conta=conta[:40], linhas=linhas, saldos=saldos, anterior=anterior)


def conferir_leitura(o):
    if o["anterior"] is None or not o["saldos"]:
        return "O banco não mandou os saldos do dia neste arquivo; a leitura não pôde ser conferida."
    por_dia = defaultdict(lambda: Z)
    for l in o["linhas"]:
        por_dia[l["data"]] += l["valor"]
    run, ruins = o["anterior"], []
    for d in sorted({d for d, _ in o["saldos"]} | set(por_dia)):
        run += por_dia.get(d, Z)
        if any(dd == d and abs(v - run) > Decimal("0.009") for dd, v in o["saldos"]):
            ruins.append(d)
    if ruins:
        return f"Atenção: o saldo não fechou em {len(ruins)} dia(s) ({', '.join(x.strftime('%d/%m') for x in ruins[:5])})."
    return f"Leitura conferida: o saldo fechou com o do banco nos {len(o['saldos'])} dias."


def tipo_linha(memo, valor):
    m = C.sem_acento(memo or "").upper()
    if PROPRIA.search(m):
        return "transferencia"
    if re.search(r"RENTAB|RENDIMENTO|REND PAGO|APLIC|RESGATE|\bTAR\b|TARIFA|JUROS|\bIOF\b|CESTA", m):
        return "banco"
    if valor > 0 and re.search(r"BOLETOS? RECEBIDOS?|COBRANCA|LIQUIDACAO", m):
        return "boletos"
    return "recebimento" if valor > 0 else "pagamento"


def _norm(memo):
    return re.sub(r"[^A-Z0-9]", "", C.sem_acento(memo or "").upper())[:60]


def importar(nome, b, user=None):
    o = ler_ofx(b)
    if o["banco"] not in BANCOS:
        raise ValueError(f"banco {o['bankid'] or '?'} não é Itaú, Bradesco nem Santander")
    if not o["linhas"]:
        raise ValueError("o arquivo não tem lançamentos")
    de, ate = min(l["data"] for l in o["linhas"]), max(l["data"] for l in o["linhas"])
    vistos = defaultdict(int)
    with transaction.atomic():
        ExtratoLinha.objects.filter(conta=o["conta"], data__range=(de, ate), conferido=False).delete()
        ja = set(ExtratoLinha.objects.filter(conta=o["conta"], data__range=(de, ate)).values_list("chave", flat=True))
        novas = []
        for l in o["linhas"]:
            base = f"{l['data'].isoformat()}|{l['valor']:.2f}|{_norm(l['memo'])}"
            vistos[base] += 1
            chave = f"{base}|{vistos[base]}"
            if chave in ja:
                continue
            novas.append(ExtratoLinha(banco=o["banco"], conta=o["conta"], data=l["data"], valor=l["valor"], memo=l["memo"],
                                      fitid=l["fitid"], chave=chave, tipo=tipo_linha(l["memo"], l["valor"])))
        ExtratoLinha.objects.bulk_create(novas)
        conf = conferir_leitura(o)
        ExtratoArquivo.objects.create(banco=o["banco"], conta=o["conta"], nome=(nome or "")[:150], de=de, ate=ate,
                                      linhas=len(o["linhas"]), conferencia=conf, por=user if user and user.is_authenticated else None)
    return o, de, ate, conf


# ------------------------------------------------------------ casamento com o Omie
def banco_da_conta(nome):
    n = C.sem_acento(nome or "").lower()
    for k in BANCOS:
        if k in n:
            return k
    return None


def _parecido(memo, nome):
    a = set(re.findall(r"[A-Z]{3,}", C.sem_acento(memo or "").upper()))
    b = set(re.findall(r"[A-Z]{3,}", C.sem_acento(nome or "").upper()))
    return len(a & b)


def titulos_pagos(de, ate):
    """Títulos com pagamento no período (receber: valor_pago > 0; pagar: < 0), com o banco da conta corrente."""
    out = []
    for r in FluxoCaixa.objects.filter(data_pagamento__range=(de, ate)).exclude(valor_pago=0):
        out.append(dict(id=r.pk, data=r.data_pagamento, valor=r.valor_pago, nome=r.fornecedor, doc=r.cnpj_cpf or r.fornecedor,
                        forma=r.forma_pagamento or "", banco=banco_da_conta(r.conta_corrente), conta=r.conta_corrente or "",
                        documento=r.numero_documento or ""))
    return out


def casar(linhas, de, ate):
    """Põe em cada linha `sit` e `par` (texto). Devolve (títulos, usados) para o lado do Omie. Não grava nada."""
    tits = titulos_pagos(de - timedelta(days=JANELA + 3), ate + timedelta(days=JANELA))
    usados, usadas_l = set(), set()
    por_dia = defaultdict(list)
    for i, t in enumerate(tits):
        por_dia[t["data"]].append(i)

    def perto(d):
        return [i for k in range(-JANELA, JANELA + 1) for i in por_dia.get(d + timedelta(days=k), ())]
    transf = defaultdict(list)
    for o in linhas:
        if o.tipo == "transferencia":
            transf[o.valor].append(o)
    for l in sorted(linhas, key=lambda x: (x.data, -abs(x.valor))):
        l.sit, l.par = "sem_par", ""
        sinal = 1 if l.valor > 0 else -1
        livres = [i for i in perto(l.data) if i not in usados and (tits[i]["valor"] > 0) == (sinal > 0)
                  and tits[i]["banco"] in (None, l.banco)]
        if l.conferido:
            l.sit, l.par = "conferido", l.obs or "Conferido à mão"
        elif l.tipo == "transferencia":
            outra = next((o for o in transf.get(-l.valor, []) if o.pk not in usadas_l and o.pk != l.pk and o.conta != l.conta
                          and abs((o.data - l.data).days) <= 2), None)
            if outra:
                usadas_l.update((outra.pk, l.pk))
                l.sit, l.par = "conciliado", f"Entrou/saiu na outra conta ({BANCOS.get(outra.banco, outra.banco)})"
            elif l.pk in usadas_l:
                l.sit, l.par = "conciliado", "Par na outra conta"
            else:
                l.sit, l.par = "info", "Entre contas próprias: importe o extrato da outra conta para casar"
        elif l.tipo == "banco":
            l.sit, l.par = "info", "Tarifa, rendimento ou aplicação: confira se está lançado no Omie"
        elif l.tipo == "boletos":
            for atras in range(0, JANELA + 1):
                dia = l.data - timedelta(days=atras)
                g = [i for i in por_dia.get(dia, ()) if i not in usados and tits[i]["valor"] > 0 and "boleto" in tits[i]["forma"].lower()
                     and tits[i]["banco"] in (None, l.banco)]
                if g and abs(sum(tits[i]["valor"] for i in g) - l.valor) < Decimal("0.01"):
                    usados.update(g)
                    l.sit, l.par = "conciliado", f"{len(g)} boleto(s) recebido(s) no Omie em {dia:%d/%m}"
                    break
            else:
                g = [tits[i] for i in por_dia.get(l.data, ()) if tits[i]["valor"] > 0 and "boleto" in tits[i]["forma"].lower()]
                s = sum((t["valor"] for t in g), Z)
                l.sit = "diferenca" if g else "sem_par"
                l.par = (f"Boletos recebidos no Omie em {l.data:%d/%m}: R$ {s:,.2f} ({len(g)}); diferença R$ {l.valor - s:,.2f}"
                         .replace(",", "X").replace(".", ",").replace("X", ".") if g else "Nenhum boleto recebido no Omie neste dia")
        else:
            cands = [i for i in livres if abs(tits[i]["valor"] - l.valor) < Decimal("0.01")]
            if cands:
                i = min(cands, key=lambda i: (tits[i]["banco"] != l.banco, -_parecido(l.memo, tits[i]["nome"]), abs((tits[i]["data"] - l.data).days)))
                usados.add(i)
                t = tits[i]
                l.sit, l.par = "conciliado", f"{'Recebido de' if sinal > 0 else 'Pago a'} {t['nome']} · baixa em {t['data']:%d/%m}"
                l.titulo_id = t["id"]
            else:
                grupos = defaultdict(list)
                for i in livres:
                    grupos[(tits[i]["doc"], tits[i]["data"])].append(i)
                ok = next((g for g in grupos.values() if len(g) > 1 and abs(sum(tits[i]["valor"] for i in g) - l.valor) < Decimal("0.01")), None)
                if ok:
                    usados.update(ok)
                    t = tits[ok[0]]
                    l.sit, l.par = "conciliado", f"{len(ok)} títulos de {t['nome']} · baixa em {t['data']:%d/%m}"
                else:
                    l.par = f"Nenhum título {'recebido' if sinal > 0 else 'pago'} no Omie com este valor até {JANELA} dias"
    return tits, usados


def lado_omie(tits, usados, linhas):
    """Títulos pagos nos dias que o extrato de cada banco cobre e que nenhuma linha usou."""
    cobre = defaultdict(set)
    for l in linhas:
        cobre[l.banco].add(l.data)
    out = []
    for i, t in enumerate(tits):
        if i in usados:
            continue
        bancos = [t["banco"]] if t["banco"] else list(cobre)
        if any(t["data"] in cobre[b] for b in bancos):
            out.append(t)
    return sorted(out, key=lambda t: (t["data"], -abs(t["valor"])))


# ------------------------------------------------------------ telas
def tela(request):
    from .views import mes_atual
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    conta, sit = request.GET.get("conta", ""), request.GET.get("sit", "")
    qs = ExtratoLinha.objects.filter(data__range=(de, ate))
    if conta:
        qs = qs.filter(conta=conta)
    linhas = list(qs)
    tits, usados = casar(linhas, de, ate)
    for l in linhas:
        l.sit_rot, l.sit_cls = SIT[l.sit]
        l.tipo_rot = TIPOS.get(l.tipo, l.tipo)
        l.banco_rot = BANCOS.get(l.banco, l.banco)
    cont = defaultdict(int)
    for l in linhas:
        cont[l.sit] += 1
    mostrar = [l for l in linhas if not sit or l.sit == sit or (sit == "pendentes" and l.sit in ("sem_par", "diferenca", "info"))]
    omie = lado_omie(tits, usados, linhas)
    for t in omie:
        t["banco_rot"] = BANCOS.get(t["banco"], t["conta"] or "—")
    contas = list(ExtratoLinha.objects.values_list("conta", "banco").distinct())
    return render(request, "erp/fin_conciliacao.html", dict(
        titulo="Conciliação bancária", linhas=mostrar, n_total=len(linhas), cont=dict(cont), de=de, ate=ate, conta=conta, sit=sit,
        contas=[(c, BANCOS.get(b, b)) for c, b in contas], omie=omie[:300], n_omie=len(omie),
        entradas=sum((l.valor for l in linhas if l.valor > 0), Z), saidas=-sum((l.valor for l in linhas if l.valor < 0), Z),
        arquivos=[_rot(a) for a in ExtratoArquivo.objects.all()[:8]], SIT=SIT))


def _rot(a):
    a.banco_rot = BANCOS.get(a.banco, a.banco)
    return a


@require_POST
def importar_view(request):
    arqs = request.FILES.getlist("arquivo")
    if not arqs:
        messages.error(request, "Escolha o arquivo OFX do banco.")
    for f in arqs:
        try:
            o, de, ate, conf = importar(f.name, f.read(), request.user)
            messages.success(request, f"{BANCOS[o['banco']]} conta {o['conta']}: {len(o['linhas'])} lançamentos de {de:%d/%m} a {ate:%d/%m}. {conf}")
        except Exception as e:  # arquivo ruim: avisa e segue com os outros
            messages.error(request, f"{f.name}: {e}")
    return redirect(voltar_seguro(request, "fin_conciliacao"))


@require_POST
def conferir(request, pk):
    l = get_object_or_404(ExtratoLinha, pk=pk)
    if request.POST.get("desfazer"):
        l.conferido, l.obs, l.conferido_por, l.conferido_em = False, "", None, None
    else:
        l.conferido, l.obs, l.conferido_por, l.conferido_em = True, (request.POST.get("obs") or "Conferido à mão")[:300], request.user, timezone.now()
    l.save()
    return redirect(voltar_seguro(request, "fin_conciliacao"))


def pendentes_conciliacao(hoje=None):
    """Para o sino: linhas sem par com mais de 3 dias, nos últimos 60 dias."""
    hoje = hoje or date.today()
    de = hoje - timedelta(days=60)
    linhas = list(ExtratoLinha.objects.filter(data__range=(de, hoje - timedelta(days=3))))
    if not linhas:
        return []
    casar(linhas, de, hoje)
    return [l for l in linhas if l.sit in ("sem_par", "diferenca")]


# ------------------------------------------------------------ sino, rotina e tela Hoje
from . import problemas as PB  # noqa: E402
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("fin_conciliacao", "Financeiro", "Começo do dia", "Importar o OFX de ontem de cada banco e resolver as linhas sem par.")


@PB.regra("conciliacao_sem_par", "Linhas do extrato sem par no Omie", "Financeiro", PB.ATENCAO,
          "Abra a Conciliação bancária, filtre Pendentes e, para cada linha, lance ou corrija a baixa no Omie (valor, data ou "
          "conta corrente) ou marque Conferido com a explicação.", fonte="financeiro", link="fin_conciliacao")
def r_conciliacao(ctx):
    ls = pendentes_conciliacao(ctx.hoje)
    if not ls:
        return None
    itens = [dict(data=l.data, banco=BANCOS.get(l.banco, l.banco), historico=l.memo[:60], valor=abs(l.valor), par=l.par) for l in ls]
    return PB.Resultado(f"{PB.plural(len(itens), 'linha do banco', 'linhas do banco')} sem par no Omie",
                        "Dinheiro que entrou ou saiu do banco e não tem baixa correspondente no Omie (há mais de 3 dias).", itens,
                        [("data", "Data", "data"), ("banco", "Banco", "txt"), ("historico", "Histórico", "txt"), ("valor", "Valor", "brl"),
                         ("par", "Situação", "txt")], sum((i["valor"] for i in itens), Z))


@fila
def f_conciliacao(user):
    if "Financeiro" not in PB.areas_do_usuario(user):
        return None
    from django.urls import reverse
    n = len(pendentes_conciliacao())
    return dict(titulo="Linhas do banco sem par no Omie", n=n, url=reverse("fin_conciliacao") + "?sit=pendentes")
