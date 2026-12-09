"""Boletos e comprovantes do contas a pagar (Financeiro → Contas → Pagamentos do dia).

- Boleto: importa o PDF/foto do boleto (lê a linha digitável no texto do PDF; se não achar, ou se for foto, a IA lê) ou
  digita/cola o código; também dá para usar o código que veio no DDA do Itaú. Todo código é conferido pelos dígitos
  verificadores antes de gravar (bancário: 47 dígitos; concessionária/tributo: 48; ou o código de barras de 44).
- Comprovante: um ou mais arquivos anexados ao título. A baixa continua sendo no Omie.
- O título do Omie é recriado a cada sincronização, então boleto e comprovante ficam presos pela chave
  'omie:<código do lançamento>' (planilha: 'id:<id da linha>').
"""
import os
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import problemas as PB
from .models import BoletoTitulo, ComprovanteTitulo, DdaBoleto, FluxoCaixa
from .views import _data

Z = Decimal(0)
EXT_OK = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".gif", ".xml", ".txt")


def chave(t):
    return f"omie:{t.omie_codigo}" if t.omie_codigo else f"id:{t.pk}"


def _dig(s):
    return re.sub(r"\D", "", s or "")


# ------------------------------------------------------------ dígitos verificadores (Febraban)
def mod10(num):
    s, peso = 0, 2
    for c in reversed(num):
        p = int(c) * peso
        s += p // 10 + p % 10
        peso = 1 if peso == 2 else 2
    return str((10 - s % 10) % 10)


def mod11_banco(num):
    s, peso = 0, 2
    for c in reversed(num):
        s += int(c) * peso
        peso = 2 if peso == 9 else peso + 1
    dv = 11 - s % 11
    return "1" if dv in (0, 10, 11) else str(dv)


def mod11_conv(num):
    s, peso = 0, 2
    for c in reversed(num):
        s += int(c) * peso
        peso = 2 if peso == 9 else peso + 1
    r = s % 11
    return "0" if r in (0, 1) else ("1" if r == 10 else str(11 - r))


def _mod_conv(barras):
    return mod10 if barras[2] in "67" else mod11_conv


def barras_ok(b):
    if len(b) != 44 or not b.isdigit():
        return False
    if b[0] == "8":
        return _mod_conv(b)(b[:3] + b[4:]) == b[3]
    return mod11_banco(b[:4] + b[5:]) == b[4]


def linha_de(b):
    if b[0] == "8":
        m = _mod_conv(b)
        blocos = [b[i:i + 11] for i in range(0, 44, 11)]
        return " ".join(f"{x}-{m(x)}" for x in blocos)
    c1, c2, c3 = b[0:4] + b[19:24], b[24:34], b[34:44]
    c1, c2, c3 = c1 + mod10(c1), c2 + mod10(c2), c3 + mod10(c3)
    return f"{c1[:5]}.{c1[5:]} {c2[:5]}.{c2[5:]} {c3[:5]}.{c3[5:]} {b[4]} {b[5:19]}"


def normalizar(codigo):
    """(barras de 44, linha digitável formatada). ValueError com a explicação se o código não confere."""
    d = _dig(codigo)
    if len(d) == 44:
        b = d
    elif len(d) == 47:
        campos = [(d[0:9], d[9]), (d[10:20], d[20]), (d[21:31], d[31])]
        if any(mod10(n) != dv for n, dv in campos):
            raise ValueError("A linha digitável não confere (um dígito errado). Confira o código.")
        b = d[0:4] + d[32] + d[33:47] + d[4:9] + d[10:20] + d[21:31]
    elif len(d) == 48:
        b = "".join(d[i:i + 11] for i in range(0, 48, 12))
        m = _mod_conv(b) if b[0] == "8" else None
        if not m or any(m(d[i:i + 11]) != d[i + 11] for i in range(0, 48, 12)):
            raise ValueError("A linha digitável não confere (um dígito errado). Confira o código.")
    else:
        raise ValueError(f"O código tem {len(d)} números. Boleto de banco tem 47; conta de consumo ou tributo, 48; código de barras, 44.")
    if not barras_ok(b):
        raise ValueError("O código não confere (dígito verificador). Confira o código.")
    return b, linha_de(b)


def info(b):
    """(valor, vencimento) que estão no próprio código, quando dá para saber."""
    if b[0] == "8":
        return (Decimal(int(b[4:15])) / 100 if b[2] in "68" else None), None
    fator, valor = int(b[5:9]), Decimal(int(b[9:19])) / 100
    venc = None
    if fator >= 1000:
        d1 = date(1997, 10, 7) + timedelta(days=fator)
        d2 = date(2025, 2, 22) + timedelta(days=fator - 1000)   # o fator recomeçou em 1000 em 22/02/2025
        hoje = date.today()
        venc = min((d1, d2), key=lambda d: abs((d - hoje).days))
    return (valor or None), venc


def achar_no_texto(texto):
    """Procura no texto um código que confere (linha digitável com pontos e espaços, ou o código de barras)."""
    for m in re.finditer(r"(?<!\d)\d[\d .\-]{42,62}\d(?!\d)", texto or ""):
        bruto = m.group(0)
        d = _dig(bruto)
        for n in (47, 48, 44):
            for i in range(0, max(len(d) - n, 0) + 1):
                try:
                    return normalizar(d[i:i + n])
                except ValueError:
                    continue
    return None


def ler_arquivo(nome, dados):
    """Lê o boleto: texto do PDF primeiro; se não achar (ou for foto), a IA. Devolve (barras, linha, origem)."""
    n = nome.lower()
    if n.endswith(".pdf"):
        try:
            import io

            from pypdf import PdfReader
            texto = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(dados)).pages[:3])
            r = achar_no_texto(texto)
            if r:
                return (*r, "arquivo")
        except Exception:
            pass
    from secretaria import ia
    if not ia.disponivel():
        raise ValueError("Não achei o código no arquivo e a leitura por IA precisa da chave da Anthropic (Sistema → Integrações). Digite o código.")
    import base64
    if n.endswith(".pdf"):
        bloco = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(dados).decode()}}
    elif n.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
        mt = {"png": "image/png", "webp": "image/webp", "gif": "image/gif"}.get(n.rsplit(".", 1)[-1], "image/jpeg")
        bloco = {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(dados).decode()}}
    else:
        raise ValueError("Mande o boleto em PDF ou foto (JPG/PNG).")
    schema = {"type": "object", "additionalProperties": False, "required": ["linha_digitavel"],
              "properties": {"linha_digitavel": {"type": ["string", "null"]}}}
    try:
        resp = ia.cliente_ia(timeout=90.0).beta.messages.create(
            model=ia.modelo(), max_tokens=300, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            system="Você lê boletos brasileiros e devolve só a linha digitável (os números em cima do código de barras).",
            messages=[{"role": "user", "content": [bloco, {"type": "text", "text": "Qual é a linha digitável deste boleto? Só os números."}]}])
        import json
        cod = json.loads("".join(b.text for b in resp.content if b.type == "text")).get("linha_digitavel")
    except Exception as e:
        raise ValueError(f"A IA não conseguiu ler o boleto ({type(e).__name__}). Digite o código.")
    if not cod:
        raise ValueError("Não achei o código de barras no arquivo. Digite o código.")
    b, l = normalizar(cod)
    return b, l, "ia"


# ------------------------------------------------------------ arquivos
def _salvar(pasta, arq):
    ext = os.path.splitext(arq.name)[1].lower()[:6]
    if ext not in EXT_OK:
        raise ValueError("Tipo de arquivo não aceito (use PDF, foto ou XML).")
    rel = f"{pasta}/{date.today():%Y/%m}/{uuid.uuid4().hex}{ext}"
    destino = settings.ARQUIVOS_DIR / rel
    destino.parent.mkdir(parents=True, exist_ok=True)
    with open(destino, "wb") as f:
        for ch in arq.chunks():
            f.write(ch)
    return rel


def arquivo(request, tipo, pk):
    o = get_object_or_404(BoletoTitulo if tipo == "boleto" else ComprovanteTitulo, pk=pk)
    if not o.arquivo:
        raise Http404
    caminho = (settings.ARQUIVOS_DIR / o.arquivo).resolve()
    if settings.ARQUIVOS_DIR.resolve() not in caminho.parents or not caminho.exists():
        raise Http404
    return FileResponse(open(caminho, "rb"), filename=o.nome_arquivo or caminho.name, as_attachment=request.GET.get("baixar") == "1")


def _voltar(request):
    v = request.POST.get("voltar") or ""
    return v if v.startswith("/") and url_has_allowed_host_and_scheme(v, {request.get_host()}) else reverse("fin_pagamentos")


@require_POST
def acao(request):
    ch = (request.POST.get("chave") or "")[:60]
    if not re.fullmatch(r"(omie:\d+|id:[0-9a-f-]{36})", ch):
        raise Http404
    forn = (request.POST.get("fornecedor") or "")[:300]
    a = request.POST.get("acao")
    try:
        if a in ("boleto_arquivo", "boleto_codigo", "boleto_dda"):
            dados, rel, nome = None, "", ""
            if a == "boleto_arquivo":
                arq = request.FILES.get("arquivo")
                if not arq:
                    raise ValueError("Escolha o arquivo do boleto.")
                dados = arq.read()
                arq.seek(0)
                b, l, origem = ler_arquivo(arq.name, dados)
                rel, nome = _salvar("boletos", arq), arq.name[:200]
            elif a == "boleto_dda":
                bol = get_object_or_404(DdaBoleto, pk=request.POST.get("dda"))
                b, l = normalizar(bol.barras)
                origem = "dda"
            else:
                b, l = normalizar(request.POST.get("codigo"))
                origem = "digitado"
            valor, venc = info(b)
            atual = BoletoTitulo.objects.filter(chave=ch).first()
            BoletoTitulo.objects.update_or_create(chave=ch, defaults=dict(
                fornecedor=forn, barras=b, linha=l, valor=valor, vencimento=venc, origem=origem, por=request.user,
                arquivo=rel or (atual.arquivo if atual and a != "boleto_arquivo" else ""), nome_arquivo=nome or (atual.nome_arquivo if atual else "")))
            messages.success(request, f"Código do boleto gravado{' (lido pela IA: confira com o boleto)' if origem == 'ia' else ''}: {l}")
        elif a == "tirar_boleto":
            BoletoTitulo.objects.filter(chave=ch).delete()
            messages.success(request, "Boleto tirado do título.")
        elif a == "comprovante":
            arqs = request.FILES.getlist("arquivo")
            if not arqs:
                raise ValueError("Escolha o comprovante.")
            for arq in arqs:
                ComprovanteTitulo.objects.create(chave=ch, fornecedor=forn, arquivo=_salvar("comprovantes", arq), nome_arquivo=arq.name[:200],
                                                 observacao=(request.POST.get("observacao") or "")[:200], por=request.user)
            messages.success(request, f"{len(arqs)} comprovante(s) anexado(s). Lembre de dar a baixa no Omie.")
        elif a == "tirar_comprovante":
            ComprovanteTitulo.objects.filter(chave=ch, pk=request.POST.get("pk")).delete()
            messages.success(request, "Comprovante tirado.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(_voltar(request))


# ------------------------------------------------------------ dados para as telas
def anexos(titulos):
    """Põe em cada título: chave, boleto, comprovantes."""
    chs = {chave(t) for t in titulos}
    bols = {b.chave: b for b in BoletoTitulo.objects.filter(chave__in=chs)}
    comps = {}
    for c in ComprovanteTitulo.objects.filter(chave__in=chs):
        comps.setdefault(c.chave, []).append(c)
    for t in titulos:
        t.chave = chave(t)
        t.boleto = bols.get(t.chave)
        t.comprovantes = comps.get(t.chave, [])
    return titulos


def sugestoes_dda(titulos):
    """Boleto do DDA do mesmo CNPJ, vencimento até 3 dias de diferença e mesmo valor, para quem ainda não tem código."""
    sem = [t for t in titulos if not t.boleto and _dig(t.cnpj_cpf)]
    for t in titulos:
        t.dda = None
    if not sem:
        return
    de = min(t.vencimento for t in sem) - timedelta(days=3)
    ate = max(t.vencimento for t in sem) + timedelta(days=3)
    bols = list(DdaBoleto.objects.filter(venc__range=(de, ate), proprio=False))
    for t in sem:
        c, v = _dig(t.cnpj_cpf), t.saldo_aberto or abs(t.valor_conta)
        for b in bols:
            if _dig(b.cnpj) == c and abs((b.venc - t.vencimento).days) <= 3 and min(abs((b.valor_pagar or b.valor) - v), abs(b.valor - v)) <= Decimal("0.05"):
                t.dda = b
                break


def pagamentos(request):
    dia = _data(request.GET.get("dia"), date.today())
    atrasados = request.GET.get("atrasados", "1") == "1"
    qs = FluxoCaixa.objects.filter(valor_conta__lt=0).filter(
        Q(data_vencimento__lte=dia) | Q(data_vencimento=None, data_previsao__lte=dia) | Q(data_pagamento=dia))
    abertos, pagos = [], []
    for t in qs:
        if t.data_pagamento == dia and t.quitado:
            pagos.append(t)
        elif not t.quitado and t.saldo_aberto > 0 and (t.vencimento == dia or (atrasados and t.vencimento < dia)):
            abertos.append(t)
    abertos.sort(key=lambda t: (t.vencimento, t.fornecedor))
    pagos.sort(key=lambda t: t.fornecedor)
    anexos(abertos + pagos)
    sugestoes_dda(abertos)
    for t in abertos:
        t.dif = None
        if t.boleto and t.boleto.valor and abs(t.boleto.valor - t.saldo_aberto) > Decimal("0.05"):
            t.dif = t.boleto.valor - t.saldo_aberto
    k = dict(total=sum((t.saldo_aberto for t in abertos), Z), qtd=len(abertos),
             do_dia=sum((t.saldo_aberto for t in abertos if t.vencimento == dia), Z), atrasado=sum((t.saldo_aberto for t in abertos if t.vencimento < dia), Z),
             com_codigo=sum(1 for t in abertos if t.boleto), sem_codigo=sum(1 for t in abertos if not t.boleto and "boleto" in (t.forma_pagamento or "").lower()),
             pagos=sum((abs(t.valor_pago or t.valor_conta) for t in pagos), Z), pagos_sem_comp=sum(1 for t in pagos if not t.comprovantes))
    return render(request, "erp/fin_pagamentos.html", dict(titulo="Pagamentos do dia", dia=dia, atrasados=atrasados, abertos=abertos, pagos=pagos, k=k,
                                                            hoje=date.today(), voltar=request.get_full_path()))


# ------------------------------------------------------------ Hoje e rotina
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("fin_pagamentos", "Financeiro", "Começo do dia", "Abrir os pagamentos do dia, conferir os códigos de barras e pagar no banco.")
tarefa("fin_pagamentos", "Financeiro", "Fim do dia", "Anexar os comprovantes do que foi pago e dar a baixa no Omie.")


@fila
def f_sem_codigo(user):
    if "Financeiro" not in PB.areas_do_usuario(user):
        return None
    hoje = date.today()
    ts = [t for t in FluxoCaixa.objects.filter(valor_conta__lt=0, data_vencimento=hoje) if not t.quitado and t.saldo_aberto > 0
          and "boleto" in (t.forma_pagamento or "").lower()]
    n = len(ts) - BoletoTitulo.objects.filter(chave__in=[chave(t) for t in ts]).count()
    return dict(titulo="Boletos de hoje sem código de barras", n=max(n, 0), url=reverse("fin_pagamentos"))
