"""DDA (Financeiro → Contas → DDA): importa a planilha "Consulta Boletos Recebidos" do DDA do Itaú (.xlsx) e confere cada
boleto com o contas a pagar do Omie (só leitura; o Omie não é alterado).

- Leitura do .xlsx sem biblioteca (zip + XML); a linha de cabeçalho é achada pelos nomes ("Beneficiário", "Código de barras").
  O topo traz o CNPJ da empresa: boleto em que a própria Plasti Manaus é beneficiária fica à parte.
- Um registro por código de barras: importar de novo atualiza e soma os novos.
- Cruzamento: título a pagar do Omie com o mesmo CNPJ (ou a mesma raiz de 8 dígitos) e vencimento até 5 dias. 1ª passada:
  mesmo valor (aberto = ok, pago = pago); 2ª: aberto com outro valor = valor_dif. O nº do documento desempata.
  Sem título = nao_lancado; CNPJ que não tem nenhum título no Omie = sem_fornecedor.
- Contrário: contas a pagar por boleto em aberto, vencendo nas datas do arquivo, sem boleto no DDA.
- "Conferido" (com observação) resolve à mão. "Não é nosso" (motivo + obs; "sempre para este CNPJ" grava a regra).
- Sino: não lançado, valor diferente ou fornecedor sem cadastro vencendo em até 3 dias.
"""
import io
import re
import zipfile
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from .seguro import voltar as voltar_seguro
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import DdaBoleto, DdaImportacao, DdaNaoNosso, FluxoCaixa

Z = Decimal(0)
JANELA = 5
ALERTA_DIAS = 3
SIT = {"ok": ("Lançado, em aberto", "ok"), "valor_dif": ("Valor diferente", "warn"), "pago": ("Já pago no Omie", "warn"),
       "nao_lancado": ("Não lançado no Omie", "neg"), "sem_fornecedor": ("Fornecedor sem títulos no Omie", "neg"),
       "conferido": ("Conferido", "ok"), "nao_nosso": ("Não é nosso", ""), "proprio": ("Boleto nosso (cliente)", "")}
RUINS = ("nao_lancado", "sem_fornecedor", "valor_dif")
MOTIVOS = {"golpe": "Não reconhecido / possível golpe", "outra": "De outra empresa", "cancelado": "Já cancelado com o fornecedor",
           "outro": "Outro motivo"}
ABAS = {"vencidos": "Vencidos", "avencer": "A vencer", "todos": "Todos"}


def _digitos(s):
    return re.sub(r"\D", "", str(s or ""))


def _num(v):
    if v in (None, ""):
        return None
    t = str(v).replace("R$", "").strip()
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return Decimal(t).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _data(v):
    if v in (None, ""):
        return None
    s = str(v).strip()
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    try:
        return date(1899, 12, 30) + timedelta(days=int(float(s)))
    except ValueError:
        return None


def _linhas_xlsx(dados):
    try:
        z = zipfile.ZipFile(io.BytesIO(dados))
    except zipfile.BadZipFile:
        raise ValueError("o arquivo não é uma planilha .xlsx (baixe do banco em Excel)") from None
    M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    comp = []
    if "xl/sharedStrings.xml" in z.namelist():
        comp = ["".join(t.text or "" for t in si.iter(M + "t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(M + "si")]
    folhas = sorted((n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    if not folhas:
        raise ValueError("a planilha está vazia")
    out = []
    for row in ET.fromstring(z.read(folhas[0])).iter(M + "row"):
        cel = {}
        for c in row.findall(M + "c"):
            ref = re.match(r"([A-Z]+)", c.get("r") or "")
            col = 0
            for ch in (ref.group(1) if ref else "A"):
                col = col * 26 + ord(ch) - 64
            v, t = c.find(M + "v"), c.get("t")
            if t == "s" and v is not None:
                val = comp[int(v.text)] if int(v.text) < len(comp) else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(M + "t"))
            else:
                val = v.text if v is not None and v.text is not None else ""
            cel[col] = val.strip() if isinstance(val, str) else val
        out.append([cel.get(i, "") for i in range(1, max(cel or {0: 0}) + 1)])
    return out


COLUNAS = {"pagador": ("PAGADOR",), "beneficiario": ("BENEFICI",), "cnpj": ("CPF/CNPJ", "CNPJ"), "venc": ("VENC",),
           "doc": ("Nº DOC", "N° DOC", "NO DOC", "DOC"), "valor": ("ATÉ VENC", "ATE VENC", "VALOR"), "valor_pagar": ("A PAGAR",),
           "tipo": ("TIPO",), "banco": ("BANCO",), "obs": ("OBSERVA",), "barras": ("CÓDIGO DE BARRAS", "CODIGO DE BARRAS", "LINHA DIGIT")}


def ler(dados):
    linhas = _linhas_xlsx(dados)
    cab, idx, info = None, {}, {"empresa_cnpj": "", "conta": ""}
    for i, l in enumerate(linhas):
        txt = " ".join(str(x) for x in l if x)
        m = re.search(r"CPF/CNPJ:\s*([\d./\-]+)", txt)
        if m and not info["empresa_cnpj"]:
            info["empresa_cnpj"] = _digitos(m.group(1))
        m = re.search(r"Ag[êe]ncia/Conta:\s*(.+)$", txt)
        if m and not info["conta"]:
            info["conta"] = m.group(1).strip()[:60]
        up = [str(x).upper() for x in l]
        if any("BENEFICI" in x for x in up) and any("BARRAS" in x or "LINHA DIGIT" in x for x in up):
            cab = i
            for k, nomes in COLUNAS.items():
                for j, x in enumerate(up):
                    if j not in idx.values() and any(n in x for n in nomes):
                        idx[k] = j
                        break
            break
    if cab is None or "barras" not in idx or "venc" not in idx:
        raise ValueError("não achei a tabela de boletos (colunas Beneficiário, Venc. e Código de barras). Use a planilha "
                         "'Consulta Boletos Recebidos' do DDA do Itaú")
    bols = []
    for l in linhas[cab + 1:]:
        g = lambda k: l[idx[k]] if k in idx and idx[k] < len(l) else ""  # noqa: E731
        barras, venc = _digitos(g("barras")), _data(g("venc"))
        if not barras or not venc:
            continue
        b = dict(barras=barras[:60], pagador=str(g("pagador"))[:120], beneficiario=str(g("beneficiario"))[:120], cnpj=_digitos(g("cnpj"))[:20],
                 venc=venc, doc=str(g("doc"))[:40], valor=_num(g("valor")), valor_pagar=_num(g("valor_pagar")),
                 tipo=str(g("tipo"))[:60], banco=str(g("banco"))[:10], obs=str(g("obs"))[:300])
        b["valor"] = b["valor"] if b["valor"] is not None else (b["valor_pagar"] or Z)
        b["valor_pagar"] = b["valor_pagar"] if b["valor_pagar"] is not None else b["valor"]
        b["proprio"] = bool(info["empresa_cnpj"]) and b["cnpj"][:8] == info["empresa_cnpj"][:8]
        bols.append(b)
    if not bols:
        raise ValueError("a planilha não tem boletos")
    info["boletos"] = bols
    return info


def importar(nome, dados, user=None):
    info = ler(dados)
    bs = info["boletos"]
    with transaction.atomic():
        imp = DdaImportacao.objects.create(por=user if user and user.is_authenticated else None, arquivo=(nome or "")[:150],
                                           conta=info["conta"], empresa_cnpj=info["empresa_cnpj"], n=len(bs),
                                           de=min(b["venc"] for b in bs), ate=max(b["venc"] for b in bs))
        novos = 0
        regras = {r.cnpj: r for r in DdaNaoNosso.objects.all()}
        for b in bs:
            obj = DdaBoleto.objects.filter(barras=b["barras"]).first()
            campos = {k: b[k] for k in ("pagador", "beneficiario", "cnpj", "venc", "doc", "valor", "valor_pagar", "tipo", "banco", "obs", "proprio")}
            if obj:
                for k, v in campos.items():
                    setattr(obj, k, v)
                obj.conta, obj.ultimo = info["conta"], imp
            else:
                novos += 1
                obj = DdaBoleto(barras=b["barras"], conta=info["conta"], primeiro=imp, ultimo=imp, **campos)
            r = regras.get(b["cnpj"])
            if r and not obj.nn_em:
                obj.nn_motivo, obj.nn_obs, obj.nn_por, obj.nn_em = r.motivo, r.obs, "regra do CNPJ", timezone.now()
            obj.save()
        imp.novos = novos
        imp.save()
    return imp, len(bs), novos


# ------------------------------------------------------------ cruzamento com o Omie
def _doc_bate(doc, numero):
    a, b = _digitos(doc).lstrip("0"), _digitos(numero).lstrip("0")
    return bool(a) and a == b


def conferir(bols):
    """Põe sit, lanc (o título do Omie) e dif em cada boleto. Devolve os ids de títulos usados."""
    pend = [b for b in bols if not b.proprio]
    for b in bols:
        b.sit, b.lanc, b.dif = ("proprio" if b.proprio else None), None, None
    if not pend:
        return set()
    de = min(b.venc for b in pend) - timedelta(days=JANELA)
    ate = max(b.venc for b in pend) + timedelta(days=JANELA)
    por_cnpj, raiz = {}, {}
    for t in FluxoCaixa.objects.filter(valor_conta__lt=0).exclude(cnpj_cpf=None).exclude(cnpj_cpf=""):
        d = _digitos(t.cnpj_cpf)
        por_cnpj.setdefault(d, []).append(t)
        raiz.setdefault(d[:8], []).append(t)
    usados = set()

    def lancs(b):
        return por_cnpj.get(b.cnpj) or raiz.get(b.cnpj[:8]) or []

    def cands(b):
        return [t for t in lancs(b) if t.pk not in usados and t.vencimento and de <= t.vencimento <= ate
                and abs((t.vencimento - b.venc).days) <= JANELA and "cancel" not in (t.situacao or "").lower()]

    def chave(b, t):
        return (not _doc_bate(b.doc, t.numero_documento), abs((t.vencimento - b.venc).days))
    ordem = sorted(pend, key=lambda b: b.venc)
    for b in ordem:
        if not lancs(b):
            b.sit = "sem_fornecedor"
            continue
        vs = {b.valor, b.valor_pagar}
        igual = [t for t in cands(b) if abs(t.valor_conta) in vs]
        if igual:
            t = min(igual, key=lambda t: (t.quitado,) + chave(b, t))
            b.lanc, b.sit = t, ("pago" if t.quitado else "ok")
            usados.add(t.pk)
    for b in ordem:
        if b.sit:
            continue
        outros = [t for t in cands(b) if not t.quitado]
        if outros:
            t = min(outros, key=lambda t: (abs(abs(t.valor_conta) - b.valor),) + chave(b, t))
            b.lanc, b.sit, b.dif = t, "valor_dif", b.valor - abs(t.valor_conta)
            usados.add(t.pk)
        else:
            b.sit = "nao_lancado"
    for b in pend:
        b.sit_omie = b.sit
        if b.nn_em:
            b.sit = "nao_nosso"
        elif b.conferido_em:
            b.sit = "conferido"
    return usados


def sem_boleto(bols, usados):
    """Contas a pagar por boleto, em aberto, vencendo nas datas do arquivo, que não acharam boleto no DDA."""
    if not bols:
        return []
    de, ate = min(b.venc for b in bols), max(b.venc for b in bols)
    out = []
    for t in FluxoCaixa.objects.filter(valor_conta__lt=0, data_vencimento__range=(de, ate)):
        if t.pk in usados or t.quitado or t.saldo_aberto <= 0 or "boleto" not in (t.forma_pagamento or "").lower():
            continue
        out.append(t)
    return sorted(out, key=lambda t: t.vencimento)


def _mod10(s):
    t, peso = 0, 2
    for ch in reversed(s):
        n = int(ch) * peso
        t += n // 10 + n % 10
        peso = 1 if peso == 2 else 2
    return str((10 - t % 10) % 10)


def linha_digitavel(barras):
    b = _digitos(barras)
    if len(b) != 44 or b[0] == "8":
        return ""
    c1, c2, c3 = b[0:4] + b[19:24], b[24:34], b[34:44]
    c1, c2, c3 = c1 + _mod10(c1), c2 + _mod10(c2), c3 + _mod10(c3)
    return f"{c1[:5]}.{c1[5:]} {c2[:5]}.{c2[5:]} {c3[:5]}.{c3[5:]} {b[4]} {b[5:19]}"


def _cnpj_fmt(d):
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}" if len(d) == 14 else d


# ------------------------------------------------------------ telas
def tela(request):
    hoje = timezone.localdate()
    aba = request.GET.get("aba", "avencer")
    aba = aba if aba in ABAS else "avencer"
    q = request.GET.get("q", "").strip().lower()
    todos = list(DdaBoleto.objects.all())
    usados = conferir(todos)
    for b in todos:
        b.sit_rot, b.sit_cls = SIT.get(b.sit, (b.sit, ""))
        b.cnpj_fmt = _cnpj_fmt(b.cnpj)
        b.linha = linha_digitavel(b.barras)
        b.ruim = b.sit in RUINS
    cont = {k: sum(1 for b in todos if (b.venc < hoje if k == "vencidos" else b.venc >= hoje if k == "avencer" else True)
                   and not b.proprio) for k in ABAS}
    lista = [b for b in todos if not b.proprio and (aba == "todos" or (aba == "vencidos" and b.venc < hoje) or (aba == "avencer" and b.venc >= hoje))]
    if q:
        lista = [b for b in lista if q in b.beneficiario.lower() or q in b.cnpj or q in (b.doc or "").lower()]
    sit = request.GET.get("sit", "")
    if sit == "pendentes":
        lista = [b for b in lista if b.ruim]
    elif sit:
        lista = [b for b in lista if b.sit == sit]
    por_sit = {}
    for b in todos:
        if not b.proprio:
            por_sit[b.sit] = por_sit.get(b.sit, 0) + 1
    return render(request, "erp/fin_dda.html", dict(
        titulo="DDA", aba=aba, ABAS=ABAS, cont=cont, lista=lista, q=request.GET.get("q", ""), sit=sit, SIT=SIT, MOTIVOS=MOTIVOS,
        por_sit=[(k, SIT[k][0], n) for k, n in por_sit.items()], hoje=hoje,
        pendentes=sum(1 for b in todos if b.ruim and b.venc >= hoje - timedelta(days=30)),
        total=sum((b.valor for b in lista), Z), sem_boleto=sem_boleto([b for b in todos if not b.proprio], usados)[:200],
        proprios=sum(1 for b in todos if b.proprio), ultima=DdaImportacao.objects.first()))


@require_POST
def importar_view(request):
    f = request.FILES.get("arquivo")
    if not f:
        messages.error(request, "Escolha a planilha do DDA.")
    else:
        try:
            imp, n, novos = importar(f.name, f.read(), request.user)
            messages.success(request, f"{n} boletos lidos ({novos} novos), vencimentos de {imp.de:%d/%m/%Y} a {imp.ate:%d/%m/%Y}.")
        except ValueError as e:
            messages.error(request, f"{f.name}: {e}")
    return redirect("fin_dda")


@require_POST
def acao(request, pk):
    b = get_object_or_404(DdaBoleto, pk=pk)
    a = request.POST.get("acao")
    quem = request.user.get_full_name() or request.user.username
    if a == "conferir":
        b.conferido_em, b.conferido_por, b.conferido_obs = timezone.now(), request.user, (request.POST.get("obs") or "")[:300]
    elif a == "desconferir":
        b.conferido_em, b.conferido_por, b.conferido_obs = None, None, ""
    elif a == "nao_nosso":
        motivo = request.POST.get("motivo") if request.POST.get("motivo") in MOTIVOS else "outro"
        b.nn_motivo, b.nn_obs, b.nn_em, b.nn_por = motivo, (request.POST.get("obs") or "")[:300], timezone.now(), quem
        if request.POST.get("sempre") and b.cnpj:
            DdaNaoNosso.objects.update_or_create(cnpj=b.cnpj, defaults=dict(motivo=motivo, obs=b.nn_obs, por=quem))
    elif a == "e_nosso":
        b.nn_motivo, b.nn_obs, b.nn_em, b.nn_por = "", "", None, ""
        DdaNaoNosso.objects.filter(cnpj=b.cnpj).delete()
    b.save()
    return redirect(voltar_seguro(request, "fin_dda"))


def alertas(hoje=None):
    """Para o sino: boletos ruins vencendo de hoje até 3 dias."""
    hoje = hoje or date.today()
    bols = list(DdaBoleto.objects.filter(venc__range=(hoje - timedelta(days=JANELA), hoje + timedelta(days=ALERTA_DIAS + JANELA))))
    conferir(bols)
    return [b for b in bols if b.sit in RUINS and hoje <= b.venc <= hoje + timedelta(days=ALERTA_DIAS)]


# ------------------------------------------------------------ sino, rotina e tela Hoje
from . import problemas as PB  # noqa: E402
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("fin_dda", "Financeiro", "Começo do dia", "Importar a planilha do DDA do Itaú e tratar os boletos não lançados ou com valor diferente.")


@PB.regra("dda_pendente", "Boleto do DDA não lançado ou com valor diferente", "Financeiro", PB.CRITICO,
          "No DDA, confira cada boleto: lance a conta no Omie (com o CNPJ do fornecedor), corrija o valor ou marque "
          "\"Não é nosso\" se não reconhecer o boleto.", fonte="financeiro", link="fin_dda")
def r_dda(ctx):
    bs = alertas(ctx.hoje)
    if not bs:
        return None
    itens = [dict(venc=b.venc, beneficiario=b.beneficiario, valor=b.valor, sit=SIT[b.sit][0]) for b in bs]
    return PB.Resultado(f"{PB.plural(len(itens), 'boleto do DDA vence', 'boletos do DDA vencem')} em até {ALERTA_DIAS} dias sem conta certa no Omie",
                        "Boleto registrado no banco contra a Plasti Manaus que não bate com nenhuma conta a pagar.", itens,
                        [("venc", "Vencimento", "data"), ("beneficiario", "Beneficiário", "txt"), ("valor", "Valor", "brl"), ("sit", "Situação", "txt")],
                        sum((i["valor"] for i in itens), Z))


@fila
def f_dda(user):
    if "Financeiro" not in PB.areas_do_usuario(user):
        return None
    from django.urls import reverse
    hoje = date.today()
    bols = list(DdaBoleto.objects.filter(venc__gte=hoje - timedelta(days=30)))
    conferir(bols)
    n = sum(1 for b in bols if b.sit in RUINS)
    return dict(titulo="Boletos do DDA que pedem ação", n=n, url=reverse("fin_dda") + "?aba=todos&sit=pendentes")
