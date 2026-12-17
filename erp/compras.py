"""Compras (Compras e estoque → Compras): solicitação → cotação → aprovação → pedido de compra → recebimento. Tudo no ERP.

1. Solicitação: quem precisa pede (itens do almoxarifado ou texto livre, produto ou serviço). Item "sai direto do estoque"
   com disponível suficiente: vai direto para o almoxarifado separar (reserva), sem comprador.
2. Cotação: o comprador junta itens de várias solicitações, escolhe os fornecedores, manda o pedido de cotação (documento
   para imprimir/PDF, WhatsApp ou e-mail) e registra as respostas: digitadas ou lidas pela IA a partir do arquivo do
   fornecedor (PDF, foto ou planilha), sempre conferidas antes de gravar.
3. Aprovação: só administradores. Comparativo de preço e prazo por item; o menor preço vem marcado; aprova (gera um pedido
   de compra por fornecedor escolhido) ou devolve com observação.
4. Pedido de compra: documento para o fornecedor; o almoxarifado recebe (total ou em parte): item do almoxarifado entra no
   estoque com o custo do pedido e, se veio de uma solicitação, fica reservado para quem pediu.
"""
import base64
import io
import json
import re
import zipfile
from urllib.parse import quote
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from xml.etree import ElementTree as ET

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import problemas as PB
from .almoxarifado import disponivel, entrada
from .models import (SIT_COT, SIT_PC, SIT_SOL, Cotacao, CotacaoItem, CotacaoLeitura, CotacaoPreco, FluxoCaixa, Fornecedor, ItemEstoque,
                     PedidoCompra, PedidoCompraItem, ReservaAlmox, Solicitacao, SolicitacaoItem)
from .orcamentos import _dec

Z = Decimal(0)


def _prox(modelo):
    return (modelo.objects.aggregate(m=Max("numero"))["m"] or 0) + 1


def _quem(u):
    return u.get_full_name() or u.username


def _admin(request):
    if not request.user.is_staff:
        raise PermissionDenied


# ------------------------------------------------------------ fornecedores
def fornecedores(request):
    q = request.GET.get("q", "").strip()
    if request.method == "POST":
        f = get_object_or_404(Fornecedor, pk=request.POST["pk"]) if request.POST.get("pk") else Fornecedor()
        for c in ("nome", "cnpj", "contato", "telefone", "email", "cidade", "categorias", "observacao"):
            setattr(f, c, (request.POST.get(c) or "").strip())
        f.ativo = request.POST.get("ativo", "1") == "1"
        if not f.nome:
            messages.error(request, "Informe o nome.")
        else:
            f.save()
            messages.success(request, f"Fornecedor {f.nome} salvo.")
        return redirect("cmp_fornecedores")
    qs = Fornecedor.objects.all()
    if q:
        qs = qs.filter(Q(nome__icontains=q) | Q(cnpj__icontains=q) | Q(categorias__icontains=q))
    # sugestões: fornecedores das contas a pagar do Omie que ainda não estão cadastrados aqui
    ja = {f.cnpj for f in Fornecedor.objects.exclude(cnpj="")}
    sug = {}
    for n, d in FluxoCaixa.objects.filter(valor_conta__lt=0).exclude(cnpj_cpf=None).values_list("fornecedor", "cnpj_cpf").distinct():
        if d and d not in ja:
            sug.setdefault(n, d)
    editar = Fornecedor.objects.filter(pk=request.GET.get("editar")).first()
    return render(request, "erp/cmp_fornecedores.html", dict(titulo="Fornecedores", rows=list(qs), q=q, sugestoes=sorted(sug.items())[:500],
                                                              editar=editar))


# ------------------------------------------------------------ solicitações
def solicitacoes(request):
    sit = request.GET.get("sit", "")
    qs = Solicitacao.objects.prefetch_related("itens__item").select_related("solicitante")
    eu = not (request.user.is_staff or "Compras" in PB.areas_do_usuario(request.user) or "Estoque" in PB.areas_do_usuario(request.user))
    if eu:
        qs = qs.filter(solicitante=request.user)
    if sit:
        qs = qs.filter(situacao=sit)
    else:
        qs = qs.exclude(situacao__in=["confirmada", "cancelada"])
    itens_alm = list(ItemEstoque.objects.filter(ativo=True))
    return render(request, "erp/cmp_solicitacoes.html", dict(titulo="Solicitações de compra", rows=list(qs[:300]), sit=sit, SIT=SIT_SOL,
                                                              itens_alm=itens_alm, comprador=not eu, hoje=date.today()))


@require_POST
def solicitar(request):
    descs = request.POST.getlist("descricao")
    linhas = []
    for i, d in enumerate(descs):
        d = d.strip()
        qt = _dec(request.POST.getlist("quantidade")[i] if i < len(request.POST.getlist("quantidade")) else "")
        if not d or not qt:
            continue
        item = ItemEstoque.objects.filter(descricao=d, ativo=True).first()
        linhas.append(dict(descricao=d[:200], quantidade=qt, item=item, unidade=item.unidade if item else (request.POST.getlist("unidade")[i] or "un")[:10],
                           servico=str(i) in request.POST.getlist("servico")))
    if not linhas:
        messages.error(request, "Inclua pelo menos um item com quantidade.")
        return redirect("cmp_solicitacoes")
    with transaction.atomic():
        sol = Solicitacao.objects.create(numero=_prox(Solicitacao), solicitante=request.user, setor=request.POST.get("setor", "")[:80],
                                         necessidade=request.POST.get("necessidade") or None, justificativa=request.POST.get("justificativa", ""))
        direto = True
        for l in linhas:
            SolicitacaoItem.objects.create(solicitacao=sol, **l)
            if not (l["item"] and l["item"].retirada_direta and not l["servico"] and disponivel(l["item"].pk) >= l["quantidade"]):
                direto = False
        if direto:
            for si in sol.itens.all():
                ReservaAlmox.objects.create(item=si.item, solicitacao=sol, quantidade=si.quantidade)
            sol.situacao = "retirada"
            sol.save()
    messages.success(request, f"Solicitação {sol.numero} criada." + (" Tudo tinha no estoque: já foi separado no almoxarifado." if direto else ""))
    return redirect("cmp_solicitacoes")


@require_POST
def sol_acao(request, pk):
    sol = get_object_or_404(Solicitacao, pk=pk)
    a = request.POST.get("acao")
    if a == "confirmar" and sol.situacao == "entregue" and (sol.solicitante_id == request.user.pk or request.user.is_staff):
        sol.situacao, sol.confirmada_em = "confirmada", timezone.now()
    elif a == "cancelar" and sol.situacao in ("aberta", "retirada") and (sol.solicitante_id == request.user.pk or request.user.is_staff):
        sol.reservas.filter(aberta=True).update(aberta=False)
        sol.situacao = "cancelada"
    else:
        messages.error(request, "Essa ação não vale agora.")
    sol.save()
    return redirect("cmp_solicitacoes")


@require_POST
def para_cotacao(request):
    """Junta os itens das solicitações marcadas numa cotação nova."""
    sols = list(Solicitacao.objects.filter(pk__in=request.POST.getlist("sol"), situacao="aberta").prefetch_related("itens"))
    if not sols:
        messages.error(request, "Marque as solicitações abertas que vão para a cotação.")
        return redirect("cmp_solicitacoes")
    with transaction.atomic():
        cot = Cotacao.objects.create(numero=_prox(Cotacao), criada_por=request.user,
                                     titulo=", ".join(f"Solic. {s.numero}" for s in sols)[:200])
        for s in sols:
            for si in s.itens.all():
                CotacaoItem.objects.create(cotacao=cot, item=si.item, solicitacao_item=si, descricao=si.descricao, unidade=si.unidade, quantidade=si.quantidade)
            s.situacao = "cotacao"
            s.save()
    return redirect("cmp_cotacao", pk=cot.pk)


# ------------------------------------------------------------ cotações
def cotacoes(request):
    sit = request.GET.get("sit", "")
    qs = Cotacao.objects.prefetch_related("itens", "fornecedores")
    if sit:
        qs = qs.filter(situacao=sit)
    return render(request, "erp/cmp_cotacoes.html", dict(titulo="Cotações", rows=list(qs[:200]), sit=sit, SIT=SIT_COT))


@require_POST
def cotacao_nova(request):
    cot = Cotacao.objects.create(numero=_prox(Cotacao), criada_por=request.user, titulo=request.POST.get("titulo", "")[:200])
    return redirect("cmp_cotacao", pk=cot.pk)


def _grade(cot):
    itens = list(cot.itens.prefetch_related("precos__fornecedor"))
    forns = list(cot.fornecedores.all())
    for it in itens:
        it.por_f = {p.fornecedor_id: p for p in it.precos.all()}
        vals = [p.preco for p in it.precos.all()]
        it.menor = min(vals) if vals else None
        it.linhas = [(f, it.por_f.get(f.pk)) for f in forns]
    tot = {f.pk: sum(((it.por_f[f.pk].preco * it.quantidade) for it in itens if f.pk in it.por_f), Z) for f in forns}
    completos = {f.pk: all(f.pk in it.por_f for it in itens) for f in forns}
    texto = (f"Bom dia! A Plasti Manaus pede cotação (nº {cot.numero}) dos itens abaixo, com preço unitário, prazo de entrega e condição de pagamento:\n"
             + "\n".join(f"- {it.quantidade.normalize():f} {it.unidade} {it.descricao}" for it in itens) + "\nObrigado!")
    for f in forns:
        tel = re.sub(r"\D", "", f.telefone or "")
        f.wa = ("https://wa.me/" + (tel if tel.startswith("55") else "55" + tel) + "?text=" + quote(texto)) if len(tel) >= 10 else ""
        f.mail = ("mailto:" + f.email + "?subject=" + quote(f"Pedido de cotação {cot.numero} - Plasti Manaus") + "&body=" + quote(texto)) if f.email else ""
    return itens, forns, tot, completos


def cotacao(request, pk):
    cot = get_object_or_404(Cotacao, pk=pk)
    if request.method == "POST" and cot.situacao in ("aberta", "devolvida"):
        a = request.POST.get("acao")
        if a == "item":
            d, qt = request.POST.get("descricao", "").strip(), _dec(request.POST.get("quantidade"))
            if d and qt:
                item = ItemEstoque.objects.filter(descricao=d).first()
                CotacaoItem.objects.create(cotacao=cot, item=item, descricao=d[:200], unidade=(item.unidade if item else request.POST.get("unidade") or "un")[:10], quantidade=qt)
        elif a == "tirar_item":
            cot.itens.filter(pk=request.POST.get("item")).delete()
        elif a == "fornecedor":
            f = Fornecedor.objects.filter(pk=request.POST.get("fornecedor")).first()
            if f:
                cot.fornecedores.add(f)
        elif a == "tirar_fornecedor":
            CotacaoPreco.objects.filter(item__cotacao=cot, fornecedor_id=request.POST.get("fornecedor")).delete()
            cot.fornecedores.remove(request.POST.get("fornecedor"))
        elif a == "precos":
            n = 0
            for it in cot.itens.all():
                for f in cot.fornecedores.all():
                    v = _dec(request.POST.get(f"p_{it.pk}_{f.pk}"))
                    if v is None:
                        CotacaoPreco.objects.filter(item=it, fornecedor=f).delete()
                        continue
                    CotacaoPreco.objects.update_or_create(item=it, fornecedor=f, defaults=dict(
                        preco=v, prazo_dias=_dec(request.POST.get(f"z_{f.pk}")) or None, condicao=request.POST.get(f"c_{f.pk}", "")[:120]))
                    n += 1
            messages.success(request, f"{n} preço(s) gravado(s).")
        elif a == "aprovacao":
            itens, forns, tot, completos = _grade(cot)
            if not itens or any(not it.por_f for it in itens):
                messages.error(request, "Para mandar para aprovação, todo item precisa de pelo menos um preço.")
            else:
                for it in itens:
                    if not it.escolhido_id:
                        it.escolhido_id = min(it.precos.all(), key=lambda p: p.preco).fornecedor_id
                        it.save()
                cot.situacao = "aprovacao"
                cot.save()
                messages.success(request, "Cotação mandada para aprovação.")
        elif a == "cancelar":
            cot.situacao = "cancelada"
            cot.save()
            Solicitacao.objects.filter(itens__cotacaoitem__cotacao=cot, situacao="cotacao").update(situacao="aberta")
        return redirect("cmp_cotacao", pk=cot.pk)
    itens, forns, tot, completos = _grade(cot)
    return render(request, "erp/cmp_cotacao.html", dict(
        titulo=f"Cotação {cot.numero}", cot=cot, itens=itens, forns=forns, tot=tot, completos=completos, editavel=cot.situacao in ("aberta", "devolvida"),
        todos_forn=Fornecedor.objects.filter(ativo=True).exclude(pk__in=[f.pk for f in forns]), itens_alm=ItemEstoque.objects.filter(ativo=True),
        leituras=cot.leituras.select_related("fornecedor")[:10], ia=_ia_disponivel()))


def pedido_cotacao_doc(request, pk, fornecedor_pk):
    cot = get_object_or_404(Cotacao, pk=pk)
    f = get_object_or_404(Fornecedor, pk=fornecedor_pk)
    return render(request, "erp/cmp_doc_cotacao.html", dict(cot=cot, f=f, itens=list(cot.itens.all()), esconder_angel=True))


# ------------------------------------------------------------ leitura da resposta pela IA
def _ia_disponivel():
    from secretaria import ia
    return ia.disponivel()


def _xlsx_texto(dados):
    z = zipfile.ZipFile(io.BytesIO(dados))
    M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    comp = []
    if "xl/sharedStrings.xml" in z.namelist():
        comp = ["".join(t.text or "" for t in si.iter(M + "t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(M + "si")]
    linhas = []
    for nome in sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet")):
        for row in ET.fromstring(z.read(nome)).iter(M + "row"):
            cel = []
            for c in row.findall(M + "c"):
                v = c.find(M + "v")
                t = c.get("t")
                val = comp[int(v.text)] if t == "s" and v is not None else ("".join(x.text or "" for x in c.iter(M + "t")) if t == "inlineStr" else (v.text if v is not None else ""))
                cel.append(str(val or "").strip())
            if any(cel):
                linhas.append(" | ".join(cel))
    return "\n".join(linhas)[:60000]


SCHEMA_COT = {"type": "object", "additionalProperties": False, "required": ["linhas", "prazo_dias", "condicao"], "properties": {
    "prazo_dias": {"type": ["integer", "null"]}, "condicao": {"type": ["string", "null"]},
    "linhas": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["descricao", "preco_unitario", "item_id"],
                                          "properties": {"descricao": {"type": "string"}, "preco_unitario": {"type": ["number", "null"]},
                                                         "item_id": {"type": ["integer", "null"]}}}}}}


def ler_resposta(leitura_pk, nome, dados):
    """Roda numa thread: manda o arquivo para a IA e guarda o resultado para conferência."""
    from django.db import connection

    from secretaria import ia
    le = CotacaoLeitura.objects.get(pk=leitura_pk)
    try:
        itens = [dict(item_id=i.pk, descricao=i.descricao, quantidade=str(i.quantidade), unidade=i.unidade) for i in le.cotacao.itens.all()]
        pedido = ("Itens da nossa cotação (JSON):\n" + json.dumps(itens, ensure_ascii=False) +
                  "\n\nLeia a resposta do fornecedor e devolva cada linha com o preço UNITÁRIO e o item_id da nossa cotação que ela é "
                  "(null se não bater com nenhum). Preço em reais, número com ponto decimal. Informe também o prazo de entrega em dias e a "
                  "condição de pagamento, se aparecerem.")
        n = nome.lower()
        if n.endswith(".pdf"):
            bloco = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(dados).decode()}}
        elif n.endswith((".jpg", ".jpeg", ".png", ".webp")):
            mt = "image/png" if n.endswith(".png") else ("image/webp" if n.endswith(".webp") else "image/jpeg")
            bloco = {"type": "image", "source": {"type": "base64", "media_type": mt, "data": base64.b64encode(dados).decode()}}
        elif n.endswith(".xlsx"):
            bloco = {"type": "text", "text": "Planilha do fornecedor:\n" + _xlsx_texto(dados)}
        else:
            bloco = {"type": "text", "text": "Arquivo do fornecedor:\n" + dados.decode("utf-8", "replace")[:60000]}
        resp = ia.cliente_ia(timeout=180.0).beta.messages.create(
            model=ia.modelo(), max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA_COT}},
            system="Você lê cotações de fornecedores de uma indústria de embalagens plásticas e devolve só os dados pedidos.",
            messages=[{"role": "user", "content": [bloco, {"type": "text", "text": pedido}]}])
        le.resultado = json.loads("".join(b.text for b in resp.content if b.type == "text"))
        le.status = "lido"
    except Exception as e:  # rede, chave, arquivo: fica registrado na tela
        le.status, le.erro = "erro", f"{type(e).__name__}: {str(e)[:250]}"
    le.save()
    import sys
    if "test" not in sys.argv:
        connection.close()   # leitura em segundo plano: a conexão é da thread que termina aqui (nos testes roda junto)


@require_POST
def ler_cotacao(request, pk):
    import sys
    import threading
    cot = get_object_or_404(Cotacao, pk=pk)
    f = get_object_or_404(Fornecedor, pk=request.POST.get("fornecedor"))
    arq = request.FILES.get("arquivo")
    if not arq:
        messages.error(request, "Escolha o arquivo da resposta do fornecedor.")
        return redirect("cmp_cotacao", pk=pk)
    if not _ia_disponivel():
        messages.error(request, "A leitura pela IA precisa da chave da Anthropic em Sistema → Integrações (chaves). Digite os preços na grade.")
        return redirect("cmp_cotacao", pk=pk)
    cot.fornecedores.add(f)
    le = CotacaoLeitura.objects.create(cotacao=cot, fornecedor=f, arquivo=arq.name[:200])
    dados = arq.read()
    if "test" in sys.argv:
        ler_resposta(le.pk, arq.name, dados)
    else:
        threading.Thread(target=ler_resposta, args=(le.pk, arq.name, dados), daemon=True).start()
    messages.success(request, "Lendo a resposta do fornecedor. Atualize a página em alguns segundos para conferir.")
    return redirect("cmp_cotacao", pk=pk)


def conferir_leitura(request, pk):
    le = get_object_or_404(CotacaoLeitura, pk=pk)
    cot = le.cotacao
    itens = {i.pk: i for i in cot.itens.all()}
    if request.method == "POST":
        n = 0
        with transaction.atomic():
            for k, v in request.POST.items():
                if not k.startswith("item_"):
                    continue
                idx = k[5:]
                it = itens.get(int(v)) if v and v.isdigit() else None
                preco = _dec(request.POST.get(f"preco_{idx}"))
                if not it or preco is None:
                    continue
                CotacaoPreco.objects.update_or_create(item=it, fornecedor=le.fornecedor, defaults=dict(
                    preco=preco, prazo_dias=_dec(request.POST.get("prazo")) or None, condicao=request.POST.get("condicao", "")[:120], origem="ia"))
                n += 1
            le.status = "importado"
            le.save()
        messages.success(request, f"{n} preço(s) de {le.fornecedor.nome} gravado(s).")
        return redirect("cmp_cotacao", pk=cot.pk)
    return render(request, "erp/cmp_leitura.html", dict(titulo=f"Conferir resposta de {le.fornecedor.nome}", le=le, cot=cot, itens=list(itens.values()),
                                                         linhas=list(enumerate((le.resultado or {}).get("linhas", [])))))


# ------------------------------------------------------------ aprovação (só administradores)
def aprovacao(request):
    _admin(request)
    cots = []
    for c in Cotacao.objects.filter(situacao="aprovacao"):
        itens, forns, tot, completos = _grade(c)
        c.itens_g, c.forns_g, c.tot_g = itens, forns, tot
        c.total_escolhido = sum(((it.por_f[it.escolhido_id].preco * it.quantidade) for it in itens if it.escolhido_id in it.por_f), Z)
        c.total_menor = sum(((it.menor or Z) * it.quantidade for it in itens), Z)
        cots.append(c)
    return render(request, "erp/cmp_aprovacao.html", dict(titulo="Aprovação de compras", cots=cots))


@require_POST
def aprovar(request, pk):
    _admin(request)
    cot = get_object_or_404(Cotacao, pk=pk, situacao="aprovacao")
    if request.POST.get("acao") == "devolver":
        cot.situacao, cot.obs_aprovacao = "devolvida", request.POST.get("obs", "")[:300]
        cot.save()
        messages.success(request, f"Cotação {cot.numero} devolvida ao comprador.")
        return redirect("cmp_aprovacao")
    with transaction.atomic():
        por_forn = defaultdict(list)
        for it in cot.itens.prefetch_related("precos"):
            fid = int(request.POST.get(f"f_{it.pk}") or it.escolhido_id or 0)
            p = it.precos.filter(fornecedor_id=fid).first()
            if not p:
                messages.error(request, f"Item {it.descricao} sem preço do fornecedor escolhido.")
                transaction.set_rollback(True)
                return redirect("cmp_aprovacao")
            it.escolhido_id = fid
            it.save()
            por_forn[fid].append((it, p))
        pedidos = []
        for fid, lst in por_forn.items():
            prazo = max((p.prazo_dias or 0) for _, p in lst)
            pc = PedidoCompra.objects.create(numero=_prox(PedidoCompra), fornecedor_id=fid, cotacao=cot, aprovado_por=request.user,
                                             condicao=lst[0][1].condicao, previsao=date.today() + timedelta(days=prazo) if prazo else None)
            for it, p in lst:
                PedidoCompraItem.objects.create(pedido=pc, cotacao_item=it, item=it.item, descricao=it.descricao, unidade=it.unidade,
                                                quantidade=it.quantidade, preco=p.preco)
            pedidos.append(pc.numero)
        cot.situacao, cot.aprovada_por, cot.aprovada_em, cot.obs_aprovacao = "aprovada", request.user, timezone.now(), request.POST.get("obs", "")[:300]
        cot.save()
        Solicitacao.objects.filter(itens__cotacaoitem__cotacao=cot).distinct().update(situacao="comprada")
    messages.success(request, f"Cotação {cot.numero} aprovada: pedido(s) de compra {', '.join(map(str, pedidos))}.")
    return redirect("cmp_pedidos")


# ------------------------------------------------------------ pedidos de compra e recebimento
def pedidos(request):
    sit = request.GET.get("sit", "")
    qs = PedidoCompra.objects.select_related("fornecedor").prefetch_related("itens")
    if sit:
        qs = qs.filter(situacao=sit)
    else:
        qs = qs.exclude(situacao__in=["recebido", "cancelado"]) | PedidoCompra.objects.filter(data__gte=date.today() - timedelta(days=60))
    rows = list(qs.distinct()[:300])
    return render(request, "erp/cmp_pedidos.html", dict(titulo="Pedidos de compra", rows=rows, sit=sit, SIT=SIT_PC, hoje=date.today()))


def pedido(request, pk):
    pc = get_object_or_404(PedidoCompra.objects.select_related("fornecedor"), pk=pk)
    if request.method == "POST":
        a = request.POST.get("acao")
        if a == "enviado" and pc.situacao == "aprovado":
            pc.situacao, pc.enviado_em = "enviado", timezone.now()
            pc.save()
        elif a == "receber" and pc.situacao in ("aprovado", "enviado", "parcial"):
            with transaction.atomic():
                for it in pc.itens.select_related("item", "cotacao_item__solicitacao_item__solicitacao"):
                    qt = _dec(request.POST.get(f"r_{it.pk}"))
                    if not qt or qt <= 0:
                        continue
                    qt = min(qt, it.quantidade - it.recebido)
                    if qt <= 0:
                        continue
                    it.recebido += qt
                    it.save()
                    si = it.cotacao_item.solicitacao_item if it.cotacao_item else None
                    if it.item:
                        entrada(it.item, qt, request.user, it.preco, pedido=pc, nota_fiscal=request.POST.get("nota_fiscal", "")[:40],
                                motivo=f"Pedido de compra {pc.numero}")
                        if si:
                            ReservaAlmox.objects.create(item=it.item, solicitacao=si.solicitacao, quantidade=qt)
                            if si.solicitacao.situacao == "comprada":
                                si.solicitacao.situacao = "retirada"
                                si.solicitacao.save()
                    elif si and si.solicitacao.situacao == "comprada":   # serviço ou item fora do almoxarifado
                        si.solicitacao.situacao = "entregue"
                        si.solicitacao.entregue_em = timezone.now()
                        si.solicitacao.save()
                faltam = any(i.recebido < i.quantidade for i in pc.itens.all())
                pc.situacao = "parcial" if faltam else "recebido"
                pc.save()
            messages.success(request, "Recebimento gravado." + (" Ainda faltam itens." if pc.situacao == "parcial" else ""))
        elif a == "cancelar" and pc.situacao in ("aprovado", "enviado"):
            pc.situacao = "cancelado"
            pc.save()
        elif a == "previsao":
            pc.previsao = request.POST.get("previsao") or None
            pc.save()
        return redirect("cmp_pedido", pk=pc.pk)
    return render(request, "erp/cmp_pedido.html", dict(titulo=f"Pedido de compra {pc.numero}", pc=pc, itens=list(pc.itens.select_related("item")), hoje=date.today()))


def pedido_doc(request, pk):
    pc = get_object_or_404(PedidoCompra.objects.select_related("fornecedor"), pk=pk)
    return render(request, "erp/cmp_doc_pedido.html", dict(pc=pc, itens=list(pc.itens.all()), esconder_angel=True))


# ------------------------------------------------------------ Hoje, rotina e sino
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("cmp_solicitacoes", "Compras", "Começo do dia", "Ver as solicitações abertas e mandar para cotação.")
tarefa("cmp_cotacoes", "Compras", "Durante o dia", "Cobrar as respostas dos fornecedores, registrar os preços e mandar para aprovação.")
tarefa("cmp_aprovacao", "Sistema", "Durante o dia", "Aprovar ou devolver as cotações que esperam aprovação.")
tarefa("cmp_pedidos", "Compras", "Toda semana", "Acompanhar os pedidos de compra atrasados com os fornecedores.")


@fila
def f_aprovar(user):
    if not user.is_staff:
        return None
    return dict(titulo="Cotações esperando sua aprovação", n=Cotacao.objects.filter(situacao="aprovacao").count(), url=reverse("cmp_aprovacao"))


@fila
def f_solicitacoes(user):
    if "Compras" not in PB.areas_do_usuario(user):
        return None
    return dict(titulo="Solicitações de compra para cotar", n=Solicitacao.objects.filter(situacao="aberta").count(), url=reverse("cmp_solicitacoes") + "?sit=aberta")


@fila
def f_confirmar(user):
    n = Solicitacao.objects.filter(solicitante=user, situacao="entregue").count()
    return dict(titulo="Confirme que recebeu o que pediu", n=n, url=reverse("cmp_solicitacoes") + "?sit=entregue")


@PB.regra("compra_atrasada", "Pedido de compra com entrega atrasada", "Compras", PB.ATENCAO,
          "Cobre o fornecedor e atualize a previsão de entrega no pedido de compra.", fonte="compras", link="cmp_pedidos")
def r_compra_atrasada(ctx):
    rows = list(PedidoCompra.objects.filter(situacao__in=["aprovado", "enviado", "parcial"], previsao__lt=ctx.hoje).select_related("fornecedor").prefetch_related("itens"))
    if not rows:
        return None
    itens = [dict(numero=p.numero, fornecedor=p.fornecedor.nome, previsao=p.previsao, dias=(ctx.hoje - p.previsao).days, valor=p.total) for p in rows]
    return PB.Resultado(f"{PB.plural(len(itens), 'pedido de compra atrasado', 'pedidos de compra atrasados')}",
                        "A previsão de entrega do fornecedor já passou e o pedido não foi recebido inteiro.", itens,
                        [("numero", "Nº", "int"), ("fornecedor", "Fornecedor", "txt"), ("previsao", "Previsão", "data"), ("dias", "Dias", "int"),
                         ("valor", "Valor", "brl")], sum((i["valor"] for i in itens), Z))


@PB.regra("solicitacao_parada", "Solicitação de compra parada há mais de 3 dias", "Compras", PB.ATENCAO,
          "Mande a solicitação para cotação ou cancele, explicando a quem pediu.", fonte="compras", link="cmp_solicitacoes")
def r_solicitacao_parada(ctx):
    rows = list(Solicitacao.objects.filter(situacao="aberta", data__lt=ctx.hoje - timedelta(days=3)).select_related("solicitante"))
    if not rows:
        return None
    itens = [dict(numero=s.numero, quem=(s.solicitante.get_full_name() or s.solicitante.username) if s.solicitante else "", setor=s.setor,
                  data=s.data, dias=(ctx.hoje - s.data).days) for s in rows]
    return PB.Resultado(f"{PB.plural(len(itens), 'solicitação de compra parada', 'solicitações de compra paradas')}",
                        "Abertas há mais de 3 dias sem ir para cotação.", itens,
                        [("numero", "Nº", "int"), ("quem", "Quem pediu", "txt"), ("setor", "Setor", "txt"), ("data", "Data", "data"), ("dias", "Dias", "int")],
                        None, extra=dict(sem_valor=True))
