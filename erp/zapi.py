"""Número do sistema pela Z-API: só manda informação (resumo do dia, problemas críticos). Não recebe nem conversa.
As chaves ficam em Sistema → Integrações (ZAPI_INSTANCIA, ZAPI_TOKEN, ZAPI_CLIENT_TOKEN), criptografadas no banco.
Quem recebe: WhatsApp → Configuração (destinatários). Roda pelo comando whats_avisos (timer a cada 10 minutos)."""
import json
import logging
import re
import urllib.request

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from secretaria import config

from .models import WaAviso, WaConfig, WaDestinatario

log = logging.getLogger(__name__)


def configurada():
    return bool(config.obter("ZAPI_INSTANCIA") and config.obter("ZAPI_TOKEN"))


def fone_e164(f):
    d = re.sub(r"\D", "", f or "")
    if 10 <= len(d) <= 11:
        d = "55" + d
    return d


def enviar(fone, texto):
    """Manda um texto. Levanta erro com a mensagem da Z-API se falhar."""
    if not configurada():
        raise RuntimeError("Z-API não configurada (Sistema → Integrações).")
    url = f"https://api.z-api.io/instances/{config.obter('ZAPI_INSTANCIA')}/token/{config.obter('ZAPI_TOKEN')}/send-text"
    req = urllib.request.Request(url, data=json.dumps({"phone": fone_e164(fone), "message": texto}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **({"Client-Token": config.obter("ZAPI_CLIENT_TOKEN")} if config.obter("ZAPI_CLIENT_TOKEN") else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        out = json.loads(r.read() or b"{}")
    if out.get("error"):
        raise RuntimeError(str(out.get("error"))[:200])
    return out


def avisar(tipo, texto, destinos):
    n = 0
    for d in destinos:
        av = WaAviso(destino=d.fone, nome=d.nome, tipo=tipo, texto=texto)
        try:
            enviar(d.fone, texto)
            av.ok = True
            n += 1
        except Exception as e:
            av.erro = f"{type(e).__name__}: {str(e)[:250]}"
        av.save()
    return n


def _brl(v):
    return "R$ " + f"{Decimal(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def texto_resumo(hoje=None):
    from . import resumo
    from .models import Cotacao, Orcamento, WaConversa
    from .problemas import CRITICO, conferir
    hoje = hoje or timezone.localdate()
    adm = get_user_model().objects.filter(is_superuser=True).first()
    linhas = [f"*Plasti Manaus · resumo de {hoje:%d/%m/%Y}*"]
    for b in (resumo.montar(adm, hoje)[2] if adm else []):
        nums = []
        for rot, v, fmt in b["numeros"]:
            nums.append(f"{rot}: {_brl(v) if fmt == 'brl' else (f'{Decimal(v or 0):,.0f}'.replace(',', '.') + (' kg' if fmt == 'kg' else ''))}")
        linhas.append(f"\n*{b['area']}*\n" + "\n".join("• " + x for x in nums))
    res, _ = conferir(None, hoje=hoje)
    crit = [r for r in res if r.regra.gravidade == CRITICO]
    linhas.append(f"\n*Problemas para resolver:* {len(res)}" + (f" ({len(crit)} críticos)" if crit else ""))
    for r in crit[:5]:
        linhas.append(f"🔴 {r.titulo}")
    extras = []
    n = Orcamento.objects.filter(situacao="enviado").count()
    if n:
        extras.append(f"{n} orçamento(s) esperando resposta do cliente")
    n = Cotacao.objects.filter(situacao="aprovacao").count()
    if n:
        extras.append(f"{n} cotação(ões) de compra esperando aprovação")
    n = WaConversa.objects.exclude(espera_desde=None).count()
    if n:
        extras.append(f"{n} cliente(s) esperando resposta no WhatsApp")
    if extras:
        linhas.append("\n" + "\n".join("• " + x for x in extras))
    return "\n".join(linhas)


def rodar(agora=None):
    """Chamado a cada 10 minutos: resumo do dia (uma vez, na hora marcada) e críticos novos."""
    agora = agora or timezone.localtime()
    cfg = WaConfig.atual()
    if not configurada():
        return "Z-API não configurada"
    feito = []
    dia_util = agora.weekday() < 5 or (agora.weekday() == 5 and cfg.sabado)
    if cfg.resumo_ligado and dia_util and cfg.resumo_enviado != agora.date() and agora.time() >= cfg.resumo_hora:
        dest = WaDestinatario.objects.filter(ativo=True, resumo=True)
        if dest:
            n = avisar("resumo", texto_resumo(agora.date()), dest)
            feito.append(f"resumo para {n}")
        cfg.resumo_enviado = agora.date()
        cfg.save(update_fields=["resumo_enviado"])
    if cfg.criticos_ligado:
        from .problemas import CRITICO, conferir
        res, _ = conferir(None, hoje=agora.date(), agora=agora)
        atuais = {r.regra.id: r for r in res if r.regra.gravidade == CRITICO}
        novos = [r for k, r in atuais.items() if k not in set(cfg.criticos_avisados or [])]
        if novos:
            dest = WaDestinatario.objects.filter(ativo=True, criticos=True)
            texto = "*Plasti Manaus · problema crítico novo*\n" + "\n".join(f"🔴 {r.titulo}\n{r.regra.como_corrigir}" for r in novos)
            n = avisar("critico", texto, dest) if dest else 0
            feito.append(f"{len(novos)} crítico(s) para {n}")
        cfg.criticos_avisados = sorted(atuais)
        cfg.save(update_fields=["criticos_avisados"])
    return "; ".join(feito) or "nada a mandar"
