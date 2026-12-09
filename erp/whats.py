"""WhatsApp de vendas (Vendas → WhatsApp).

Cada vendedor conecta o próprio celular pelo QR code (serviço plastimanaus-whats, Node/Baileys, igual ao da Rainha): as
conversas dele chegam aqui (hook), ficam ligadas ao cliente e dá para responder pelo sistema. O número da Z-API é outro
assunto: é só o número do sistema que manda os avisos (erp/zapi.py).

- Tempo de resposta: do primeiro "oi" do cliente sem resposta até a resposta do vendedor, em minutos de expediente
  (WaConfig). "ok/obrigado" não abre espera; mensagem de campanha não conta como resposta.
- Conversa parada: o cliente falou por último e espera há mais de WaConfig.parada_min minutos de expediente.
- IA: resumo da conversa e rascunho de orçamento (produtos do catálogo, preço sugerido do orçamento).
- Campanhas: só para quem já conversa com o vendedor, sai pelo celular dele, com limite por dia e intervalo
  (o comando whats_avisos manda em lotes; "não quer receber" tira a pessoa de todas).
"""
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Avg, Count, Max, Q
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import problemas as PB
from . import zapi
from .models import (Orcamento, OrcamentoItem, PedidoVenda, Venda, WaAviso, WaCampanha, WaCampanhaEnvio, WaConfig, WaConversa,
                     WaDestinatario, WaMensagem, WaSessao)
from .views import _data, mes_atual

User = get_user_model()
AGRADECE = re.compile(r"^\W*(ok+|okay|obrigad[oa]s?|obg|vlw|valeu|blz|beleza|show|top|certo|perfeito|combinado|t[aá] bom|👍|🙏|❤️)\W*$", re.I)


class ErroWhats(Exception):
    pass


# ------------------------------------------------------------ serviço local (Node)
def servico(metodo, caminho, dados=None, timeout=20):
    tok = os.getenv("WA_TOKEN", "")
    if not tok:
        raise ErroWhats("O serviço do WhatsApp ainda não foi instalado no servidor (falta o WA_TOKEN).")
    req = urllib.request.Request(os.getenv("WA_URL", "http://127.0.0.1:3010") + caminho, method=metodo,
                                 data=json.dumps(dados).encode() if dados is not None else None,
                                 headers={"x-token": tok, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("erro")
        except Exception:
            msg = None
        raise ErroWhats(msg or f"Serviço do WhatsApp respondeu {e.code}.")
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        raise ErroWhats("O serviço do WhatsApp não está rodando no servidor.")


def enviar(dono, para, texto, origem="sistema"):
    """Manda pelo celular do vendedor e grava na conversa. Devolve a WaMensagem."""
    x = servico("POST", f"/s/u{dono.pk}/enviar", {"para": para, "texto": texto}, timeout=40)
    return gravar(dono, [x], origem=origem)


# ------------------------------------------------------------ expediente
def minutos_uteis(a, b, cfg=None):
    if not a or not b or b <= a:
        return 0
    cfg = cfg or WaConfig.atual()
    a, b = timezone.localtime(a), timezone.localtime(b)
    tot = 0.0
    d = a.date()
    while d <= b.date():
        if d.weekday() < 5 or (d.weekday() == 5 and cfg.sabado):
            ini = timezone.make_aware(datetime.combine(d, cfg.hora_ini))
            fim = timezone.make_aware(datetime.combine(d, cfg.hora_fim))
            s, e = max(a, ini), min(b, fim)
            if e > s:
                tot += (e - s).total_seconds() / 60
        d += timedelta(days=1)
    return int(round(tot))


def _digitos(f):
    return re.sub(r"\D", "", f or "")


def cliente_por_fone(fone):
    """Procura o cliente pelos telefones dos orçamentos e pedidos (compara os 8 últimos dígitos)."""
    d = _digitos(fone)[-8:]
    if len(d) < 8:
        return ""
    for M in (Orcamento, PedidoVenda):
        for c, t in M.objects.exclude(telefone="").values_list("cliente", "telefone").order_by("-id")[:5000]:
            if _digitos(t)[-8:] == d:
                return c
    return ""


# ------------------------------------------------------------ mensagens chegando
def gravar(dono, msgs, origem=""):
    cfg = WaConfig.atual()
    ultima = None
    for x in sorted(msgs, key=lambda m: m.get("ts") or 0):
        if not x.get("id") or not x.get("jid"):
            continue
        em = datetime.fromtimestamp(int(x.get("ts") or time.time()), tz=dt_tz.utc)
        with transaction.atomic():
            conv, novo = WaConversa.objects.select_for_update().get_or_create(dono=dono, jid=x["jid"][:80], defaults=dict(fone=(x.get("fone") or "")[:20]))
            if novo and conv.fone:
                conv.cliente = cliente_por_fone(conv.fone)[:300]
            if x.get("fone") and not conv.fone:
                conv.fone = x["fone"][:20]
            if not x.get("from_me") and x.get("nome"):
                conv.nome = x["nome"][:120]
            m, criada = WaMensagem.objects.get_or_create(conversa=conv, msg_id=x["id"][:80], defaults=dict(
                from_me=bool(x.get("from_me")), tipo=(x.get("tipo") or "texto")[:20], texto=x.get("texto") or "", em=em, origem=origem))
            if not criada:
                if origem and not m.origem:
                    m.origem = origem
                    m.save(update_fields=["origem"])
                ultima = m
                continue
            if not conv.ultima_em or em >= conv.ultima_em:
                conv.ultima_em = em
                conv.ultima_texto = (("Você: " if m.from_me else "") + (m.texto or f"[{m.tipo}]"))[:200]
            if m.from_me:
                if conv.espera_desde and origem != "campanha" and em >= conv.espera_desde - timedelta(seconds=60):
                    m.tempo_resposta_min = minutos_uteis(conv.espera_desde, em, cfg)
                    m.save(update_fields=["tempo_resposta_min"])
                    conv.espera_desde = None
                conv.nao_lidas = 0
            else:
                if not conv.espera_desde and not (m.tipo == "texto" and AGRADECE.match(m.texto or "")) and m.tipo not in ("figurinha",):
                    conv.espera_desde = em
                conv.nao_lidas += 1
                conv.arquivada = False
            conv.save()
        ultima = m
    return ultima


@csrf_exempt
@require_POST
def hook(request):
    tok = os.getenv("WA_TOKEN", "")
    if not tok or not hmac.compare_digest(request.headers.get("x-token", ""), tok):
        return HttpResponseForbidden("token")
    d = json.loads(request.body or b"{}")
    sess = str(d.get("sessao") or "")
    if not sess.startswith("u") or not sess[1:].isdigit():
        return JsonResponse({"ok": False})
    dono = User.objects.filter(pk=int(sess[1:])).first()
    if not dono:
        return JsonResponse({"ok": False})
    if d.get("tipo") == "status":
        s, _ = WaSessao.objects.get_or_create(usuario=dono)
        s.status = d.get("status") or "desconectado"
        me = d.get("me") or {}
        if me:
            s.fone, s.nome = (me.get("fone") or "")[:20], (me.get("nome") or "")[:120]
        s.motivo = (d.get("motivo") or "")[:200]
        s.save()
    elif d.get("tipo") == "msgs":
        gravar(dono, d.get("msgs") or [])
    return JsonResponse({"ok": True})


# ------------------------------------------------------------ quem vê o quê
def gestor(user):
    """Só administradores veem o WhatsApp de todos; os demais, só o próprio celular."""
    return user.is_staff


def _dono(request):
    """Cada um vê só o dele; administrador escolhe (?u=)."""
    if gestor(request.user) and request.GET.get("u"):
        return get_object_or_404(User, pk=request.GET["u"])
    return request.user


def _donos():
    ids = set(WaSessao.objects.values_list("usuario_id", flat=True)) | set(WaConversa.objects.values_list("dono_id", flat=True).distinct())
    return list(User.objects.filter(pk__in=ids).order_by("first_name", "username"))


# ------------------------------------------------------------ conectar o celular
def conectar(request):
    dono = _dono(request)
    if request.method == "POST":
        try:
            if request.POST.get("acao") == "sair":
                servico("POST", f"/s/u{dono.pk}/sair", {})
                WaSessao.objects.filter(usuario=dono).update(status="desconectado", fone="", nome="")
                messages.success(request, "Celular desconectado.")
            else:
                servico("POST", f"/s/u{dono.pk}/iniciar", {})
                WaSessao.objects.get_or_create(usuario=dono)
        except ErroWhats as e:
            messages.error(request, str(e))
        return redirect(reverse("wa_conectar") + (f"?u={dono.pk}" if dono != request.user else ""))
    s = WaSessao.objects.filter(usuario=dono).first()
    return render(request, "erp/wa_conectar.html", dict(titulo="Conectar o WhatsApp", dono=dono, sessao=s, gestor=gestor(request.user),
                                                         usuarios=User.objects.filter(is_active=True).order_by("first_name", "username") if gestor(request.user) else []))


def conectar_estado(request):
    dono = _dono(request)
    try:
        e = servico("GET", f"/s/u{dono.pk}")
    except ErroWhats as ex:
        return JsonResponse({"status": "erro", "erro": str(ex)})
    if e.get("status") == "conectado":
        s, _ = WaSessao.objects.get_or_create(usuario=dono)
        me = e.get("me") or {}
        if s.status != "conectado" or (me.get("fone") and s.fone != me.get("fone")):
            s.status, s.fone, s.nome = "conectado", (me.get("fone") or "")[:20], (me.get("nome") or "")[:120]
            s.save()
    return JsonResponse({"status": e.get("status"), "qr_img": e.get("qr_img"), "me": e.get("me")})


# ------------------------------------------------------------ conversas
def conversas(request):
    dono = _dono(request)
    q, so = request.GET.get("q", "").strip(), request.GET.get("so", "")
    qs = WaConversa.objects.filter(dono=dono)
    if so == "esperando":
        qs = qs.exclude(espera_desde=None)
    elif so == "arquivadas":
        qs = qs.filter(arquivada=True)
    else:
        qs = qs.filter(arquivada=False)
    if q:
        qs = qs.filter(Q(nome__icontains=q) | Q(cliente__icontains=q) | Q(fone__icontains=q))
    lista = list(qs[:300])
    conv = WaConversa.objects.filter(dono=dono, pk=request.GET.get("c")).first() if request.GET.get("c") else None
    msgs = []
    if conv:
        msgs = list(conv.mensagens.order_by("-em", "-id")[:200])[::-1]
        if conv.nao_lidas:
            conv.nao_lidas = 0
            conv.save(update_fields=["nao_lidas"])
    agora = timezone.now()
    cfg = WaConfig.atual()
    for c in lista:
        c.espera_min = minutos_uteis(c.espera_desde, agora, cfg) if c.espera_desde else None
    from .orcamentos import clientes
    return render(request, "erp/wa_conversas.html", dict(
        titulo="Conversas do WhatsApp", dono=dono, lista=lista, conv=conv, msgs=msgs, q=q, so=so, gestor=gestor(request.user), donos=_donos(),
        sessao=WaSessao.objects.filter(usuario=dono).first(), parada=cfg.parada_min, clientes=sorted(clientes()) if conv else [],
        orcs=Orcamento.objects.filter(cliente=conv.cliente).order_by("-numero")[:5] if conv and conv.cliente else []))


def _conv(request, pk):
    c = get_object_or_404(WaConversa, pk=pk)
    if c.dono_id != request.user.pk and not gestor(request.user):
        raise PermissionDenied
    return c


@require_POST
def conversa_acao(request, pk):
    c = _conv(request, pk)
    a = request.POST.get("acao")
    volta = reverse("wa_conversas") + f"?c={c.pk}" + (f"&u={c.dono_id}" if c.dono_id != request.user.pk else "")
    if a == "enviar":
        texto = request.POST.get("texto", "").strip()
        if texto:
            try:
                enviar(c.dono, c.jid, texto)
            except ErroWhats as e:
                messages.error(request, str(e))
    elif a == "cliente":
        c.cliente = request.POST.get("cliente", "").strip()[:300]
        c.save(update_fields=["cliente"])
    elif a == "arquivar":
        c.arquivada = not c.arquivada
        c.save(update_fields=["arquivada"])
    elif a == "respondida":     # resolvido por telefone, pessoalmente etc.
        c.espera_desde = None
        c.save(update_fields=["espera_desde"])
    elif a == "sem_campanha":
        c.sem_campanha = not c.sem_campanha
        c.save(update_fields=["sem_campanha"])
    return redirect(volta)


def _texto_conversa(c, n=80):
    linhas = []
    for m in list(c.mensagens.order_by("-em", "-id")[:n])[::-1]:
        t = re.sub(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b|\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b", "[documento]", m.texto or f"[{m.tipo}]")
        linhas.append(f"{timezone.localtime(m.em):%d/%m %H:%M} {'Vendedor' if m.from_me else 'Cliente'}: {t}")
    return "\n".join(linhas)


@require_POST
def ia_resumo(request, pk):
    from secretaria import ia
    c = _conv(request, pk)
    try:
        t = ia.texto_ia("Você resume conversas de WhatsApp entre um vendedor de uma fábrica de embalagens plásticas (sacolas, bobinas, filmes) "
                        "e um cliente. Responda em português, curto: o que o cliente quer, o que foi combinado (produtos, quantidades, preços, "
                        "prazos) e o que falta o vendedor fazer. Use tópicos.", _texto_conversa(c), max_tokens=800)
    except Exception as e:
        return JsonResponse({"erro": str(e)[:300]}, status=400)
    return JsonResponse({"texto": t})


SCHEMA_ORC = {"type": "object", "additionalProperties": False, "required": ["itens", "observacao"], "properties": {
    "observacao": {"type": "string"},
    "itens": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["produto", "quantidade", "unidade"],
                                         "properties": {"produto": {"type": "string"}, "quantidade": {"type": "number"},
                                                        "unidade": {"type": "string", "enum": ["kg", "un", "mil", "cx", "fd", "rl"]}}}}}}


@require_POST
def ia_orcamento(request, pk):
    from secretaria import ia

    from .orcamentos import _hist, catalogo, sugestao
    c = _conv(request, pk)
    if not c.cliente:
        messages.error(request, "Ligue a conversa a um cliente antes de pedir o rascunho do orçamento.")
        return redirect(reverse("wa_conversas") + f"?c={c.pk}")
    comprados = list(Venda.objects.filter(cliente=c.cliente).values_list("produto", flat=True).distinct()[:80])
    cat = list(dict.fromkeys(comprados + catalogo()))[:600]
    try:
        r = ia.json_ia("Você monta rascunhos de orçamento para uma fábrica de embalagens plásticas a partir da conversa de WhatsApp. "
                       "Use SOMENTE produtos da lista do catálogo, escritos exatamente como na lista. Se o cliente pediu algo que não está "
                       "na lista, não invente: cite na observação.",
                       "Catálogo (um por linha):\n" + "\n".join(cat) + "\n\nProdutos que este cliente já comprou:\n" + "\n".join(comprados) +
                       "\n\nConversa:\n" + _texto_conversa(c, 120), SCHEMA_ORC, max_tokens=1500)
    except Exception as e:
        messages.error(request, f"A IA não conseguiu montar o rascunho: {str(e)[:200]}")
        return redirect(reverse("wa_conversas") + f"?c={c.pk}")
    ok = set(cat)
    itens = [i for i in r.get("itens", []) if i.get("produto") in ok and i.get("quantidade")]
    if not itens:
        messages.error(request, "A IA não achou produtos do catálogo na conversa. " + (r.get("observacao") or ""))
        return redirect(reverse("wa_conversas") + f"?c={c.pk}")
    with transaction.atomic():
        o = Orcamento.objects.create(numero=(Orcamento.objects.aggregate(m=Max("numero"))["m"] or 0) + 1, cliente=c.cliente,
                                     telefone=c.fone, contato=c.nome, validade=timezone.localdate() + timedelta(days=7),
                                     vendedor=PB.vendedor_do_usuario(c.dono) or (c.dono.get_full_name() or c.dono.username),
                                     observacao=("Rascunho feito pela IA a partir do WhatsApp. " + (r.get("observacao") or "")).strip(), criado_por=request.user)
        for n, i in enumerate(itens):
            s = sugestao(c.cliente, i["produto"])
            OrcamentoItem.objects.create(orcamento=o, ordem=n, produto=i["produto"], unidade=i["unidade"], quantidade=Decimal(str(i["quantidade"])),
                                         kg_unidade=s.get("kg_un"), preco=s.get("preco") or Decimal(0))
        _hist(request.user.get_full_name() or request.user.username, "Rascunho criado pela IA a partir da conversa do WhatsApp.", orc=o)
    messages.success(request, f"Rascunho do orçamento {o.numero} criado. Confira os preços e as quantidades.")
    return redirect("orc_editar", pk=o.pk)


# ------------------------------------------------------------ atendimento (tempo de resposta)
def atendimento(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    cfg = WaConfig.atual()
    donos = _donos() if gestor(request.user) else [request.user]
    agora = timezone.now()
    linhas, paradas = [], []
    for u in donos:
        ms = WaMensagem.objects.filter(conversa__dono=u, em__date__range=(de, ate))
        a = ms.aggregate(rec=Count("id", filter=Q(from_me=False)), env=Count("id", filter=Q(from_me=True)),
                         conv=Count("conversa", distinct=True), tempo=Avg("tempo_resposta_min"))
        esp = []
        for c in WaConversa.objects.filter(dono=u).exclude(espera_desde=None):
            c.espera_min = minutos_uteis(c.espera_desde, agora, cfg)
            if c.espera_min >= cfg.parada_min:
                esp.append(c)
        paradas += esp
        s = WaSessao.objects.filter(usuario=u).first()
        linhas.append(dict(u=u, sessao=s, paradas=len(esp), **a))
    paradas.sort(key=lambda c: -c.espera_min)
    return render(request, "erp/wa_atendimento.html", dict(titulo="Atendimento no WhatsApp", linhas=linhas, paradas=paradas, de=de, ate=ate, cfg=cfg))


# ------------------------------------------------------------ campanhas
def publico(dono, dias=None, so_clientes=True):
    qs = WaConversa.objects.filter(dono=dono, sem_campanha=False, arquivada=False).exclude(jid__endswith="@lid")
    if so_clientes or dias:
        qs = qs.exclude(cliente="")
    convs = list(qs)
    if dias:
        ult = dict(Venda.objects.filter(cliente__in=[c.cliente for c in convs]).values_list("cliente").annotate(m=Max("data")))
        lim = timezone.localdate() - timedelta(days=int(dias))
        convs = [c for c in convs if not ult.get(c.cliente) or ult[c.cliente] < lim]
    return convs


def campanhas(request):
    pode_todos = gestor(request.user)
    if request.method == "POST":
        dono = get_object_or_404(User, pk=request.POST.get("dono")) if pode_todos and request.POST.get("dono") else request.user
        texto, nome = request.POST.get("texto", "").strip(), request.POST.get("nome", "").strip()[:120]
        dias = int(request.POST.get("dias") or 0) or None
        if not texto or not nome:
            messages.error(request, "Informe o nome e o texto da campanha.")
            return redirect("wa_campanhas")
        convs = publico(dono, dias, bool(request.POST.get("so_clientes")))
        with transaction.atomic():
            cp = WaCampanha.objects.create(nome=nome, texto=texto, dono=dono, criada_por=request.user,
                                           filtro=(f"sem comprar há {dias} dias" if dias else ("clientes ligados" if request.POST.get("so_clientes") else "todas as conversas")))
            WaCampanhaEnvio.objects.bulk_create([WaCampanhaEnvio(campanha=cp, conversa=c) for c in convs])
        messages.success(request, f"Campanha criada com {len(convs)} contato(s). Confira e clique em Começar a enviar.")
        return redirect("wa_campanhas")
    qs = WaCampanha.objects.annotate(total=Count("envios"), feitos=Count("envios", filter=Q(envios__status="enviado")),
                                     erros=Count("envios", filter=Q(envios__status="erro"))).select_related("dono")
    if not pode_todos:
        qs = qs.filter(dono=request.user)
    cfg = WaConfig.atual()
    return render(request, "erp/wa_campanhas.html", dict(titulo="Campanhas no WhatsApp", rows=list(qs[:100]), donos=_donos() if pode_todos else [],
                                                          cfg=cfg))


@require_POST
def campanha_acao(request, pk):
    cp = get_object_or_404(WaCampanha, pk=pk)
    if cp.dono_id != request.user.pk and not gestor(request.user):
        raise PermissionDenied
    a = request.POST.get("acao")
    if a == "iniciar" and cp.situacao in ("rascunho", "pausada"):
        cp.situacao = "enviando"
    elif a == "pausar" and cp.situacao == "enviando":
        cp.situacao = "pausada"
    elif a == "excluir" and cp.situacao == "rascunho":
        cp.delete()
        return redirect("wa_campanhas")
    cp.save()
    messages.success(request, {"enviando": "Campanha enviando: sai em lotes respeitando o limite por dia e o intervalo.",
                               "pausada": "Campanha pausada."}.get(cp.situacao, "Feito."))
    return redirect("wa_campanhas")


def rodar_campanhas(prazo_seg=540, dormir=time.sleep):
    """Manda o próximo lote das campanhas em andamento (chamado pelo comando whats_avisos)."""
    cfg = WaConfig.atual()
    agora = timezone.localtime()
    if not (agora.weekday() < 5 or (agora.weekday() == 5 and cfg.sabado)) or not (cfg.hora_ini <= agora.time() <= cfg.hora_fim):
        return 0
    fim = time.monotonic() + prazo_seg
    n = 0
    for cp in WaCampanha.objects.filter(situacao="enviando").select_related("dono"):
        hoje = WaMensagem.objects.filter(conversa__dono=cp.dono, origem="campanha", em__date=agora.date()).count()
        for env in cp.envios.filter(status="fila").select_related("conversa"):
            if hoje >= cfg.campanha_por_dia or time.monotonic() > fim:
                break
            c = env.conversa
            if c.sem_campanha:
                env.status = "pulado"
                env.save()
                continue
            texto = cp.texto.replace("{nome}", (c.nome or c.cliente or "").split(" ")[0].title() or "")
            try:
                enviar(cp.dono, c.jid, texto, origem="campanha")
                env.status, env.enviado_em = "enviado", timezone.now()
                hoje += 1
                n += 1
            except ErroWhats as e:
                env.status, env.erro = "erro", str(e)[:200]
                if "não conectado" in str(e) or "não está rodando" in str(e):
                    env.status, env.erro = "fila", ""
                    break
            env.save()
            dormir(cfg.campanha_intervalo)
        if not cp.envios.filter(status="fila").exists():
            cp.situacao = "concluida"
            cp.save()
    return n


# ------------------------------------------------------------ configuração (só administradores)
def config(request):
    if not request.user.is_staff:
        raise PermissionDenied
    cfg = WaConfig.atual()
    if request.method == "POST":
        a = request.POST.get("acao")
        if a == "config":
            for c in ("hora_ini", "hora_fim", "resumo_hora"):
                if request.POST.get(c):
                    setattr(cfg, c, request.POST[c])
            for c in ("parada_min", "campanha_por_dia", "campanha_intervalo"):
                if (request.POST.get(c) or "").isdigit():
                    setattr(cfg, c, int(request.POST[c]))
            cfg.campanha_intervalo = max(cfg.campanha_intervalo, 15)
            for c in ("sabado", "resumo_ligado", "criticos_ligado"):
                setattr(cfg, c, bool(request.POST.get(c)))
            cfg.save()
            messages.success(request, "Configuração salva.")
        elif a == "destinatario":
            if request.POST.get("nome") and len(_digitos(request.POST.get("fone"))) >= 10:
                WaDestinatario.objects.create(nome=request.POST["nome"][:120], fone=_digitos(request.POST["fone"])[:20],
                                              resumo=bool(request.POST.get("resumo")), criticos=bool(request.POST.get("criticos")))
            else:
                messages.error(request, "Informe o nome e o telefone com DDD.")
        elif a == "tirar":
            WaDestinatario.objects.filter(pk=request.POST.get("pk")).delete()
        elif a in ("teste", "resumo"):
            dest = WaDestinatario.objects.filter(ativo=True)
            if not dest:
                messages.error(request, "Cadastre pelo menos um destinatário.")
            elif not zapi.configurada():
                messages.error(request, "Cadastre as chaves da Z-API em Sistema → Integrações (chaves).")
            else:
                texto = zapi.texto_resumo() if a == "resumo" else "Teste do ERP Plasti Manaus: os avisos do sistema vão chegar por este número."
                n = zapi.avisar(a, texto, dest)
                (messages.success if n else messages.error)(request, f"Mandado para {n} de {dest.count()}." + ("" if n else " Veja o erro em Últimos avisos."))
        return redirect("wa_config")
    return render(request, "erp/wa_config.html", dict(titulo="Configuração do WhatsApp", cfg=cfg, dest=WaDestinatario.objects.all(),
                                                       avisos=WaAviso.objects.all()[:20], zapi_ok=zapi.configurada(),
                                                       servico_ok=bool(os.getenv("WA_TOKEN"))))


# ------------------------------------------------------------ Hoje, rotina e sino
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("wa_conversas", "Vendas", "Durante o dia", "Responder os clientes que estão esperando no WhatsApp.")
tarefa("wa_atendimento", "Vendas", "Fim do dia", "Ver o tempo de resposta da equipe e as conversas paradas.")


@fila
def f_esperando(user):
    n = WaConversa.objects.filter(dono=user).exclude(espera_desde=None).count()
    if not n and not WaSessao.objects.filter(usuario=user).exists():
        return None
    return dict(titulo="Clientes esperando resposta no WhatsApp", n=n, url=reverse("wa_conversas") + "?so=esperando")


@PB.regra("wa_conversas_paradas", "Cliente esperando resposta no WhatsApp", "Vendas", PB.ATENCAO,
          "Responda o cliente pelo celular ou em Vendas → WhatsApp → Conversas. Se já resolveu por outro meio, marque Respondida.",
          fonte="vendas", link="wa_conversas")
def r_wa_paradas(ctx):
    cfg = WaConfig.atual()
    qs = WaConversa.objects.exclude(espera_desde=None).select_related("dono", "dono__perfil_erp")
    if ctx.vendedor:
        qs = qs.filter(dono__perfil_erp__vendedor=ctx.vendedor)
    agora = timezone.now()
    itens = []
    for c in qs:
        m = minutos_uteis(c.espera_desde, agora, cfg)
        if m >= cfg.parada_min:
            itens.append(dict(cliente=c.titulo, vendedor=c.dono.get_full_name() or c.dono.username, desde=timezone.localtime(c.espera_desde).date(), minutos=m))
    if not itens:
        return None
    itens.sort(key=lambda i: -i["minutos"])
    return PB.Resultado(PB.plural(len(itens), "cliente esperando resposta", "clientes esperando resposta") + " no WhatsApp",
                        f"O cliente mandou mensagem e ninguém respondeu há mais de {cfg.parada_min} minutos de expediente.", itens,
                        [("cliente", "Cliente", "txt"), ("vendedor", "Vendedor", "txt"), ("desde", "Desde", "data"), ("minutos", "Minutos", "int")],
                        None, extra=dict(sem_valor=True))
