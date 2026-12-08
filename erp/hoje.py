"""Tela Hoje (primeira tela depois do login): o que pede ação agora, as filas de trabalho e os números do dia.

Cada bloco respeita as áreas da pessoa (problemas.areas_do_usuario): quem não tem a área não vê o bloco.
Os módulos registram filas em FILAS: função(user) -> dict(titulo, n, valor?, url) ou None (fila vazia não aparece).
Um bloco que falha não derruba os outros.
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import problemas as PB
from .models import Apontamento, FluxoCaixa, PedidoOmie, Venda

log = logging.getLogger(__name__)
Z = Decimal(0)
FILAS = []  # registradas pelos módulos (orçamentos, compras, almoxarifado, WhatsApp, frota...)
DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def fila(fn):
    """Decorador para os módulos registrarem uma fila na tela Hoje."""
    FILAS.append(fn)
    return fn


def _abertos(qs):
    return [r for r in qs if not r.quitado and r.saldo_aberto > 0]


def numeros(user, hoje=None):
    """Números do dia por área: [(área, [(rótulo, valor, tipo, url)])]."""
    hoje = hoje or timezone.localdate()
    areas = PB.areas_do_usuario(user)
    vend = PB.vendedor_do_usuario(user)
    blocos = []
    if "Vendas" in areas:
        try:
            v = Venda.objects.all()
            if vend:
                v = v.filter(vendedor=vend)
            fat_hoje = v.filter(data=hoje).aggregate(s=Sum("total"))["s"] or Z
            fat_mes = v.filter(data__gte=hoje.replace(day=1), data__lte=hoje).aggregate(s=Sum("total"))["s"] or Z
            ped = PedidoOmie.objects.atuais(hoje).filter(etapa="50", faturado=False, cancelado=False, devolvido=False)
            if vend:
                ped = ped.filter(vendedor=vend)
            blocos.append(("Vendas", [
                ("Faturado hoje", fat_hoje, "brl", reverse("vendas")),
                ("Faturado no mês", fat_mes, "brl", reverse("vendas")),
                ("Pedidos na etapa Faturar", ped.aggregate(s=Sum("valor_total"))["s"] or Z, "brl", reverse("fat_pedidos")),
            ]))
        except Exception:
            log.exception("Hoje: bloco Vendas")
    if "Financeiro" in areas:
        try:
            rec_hoje = _abertos(FluxoCaixa.objects.filter(valor_conta__gt=0, data_vencimento=hoje))
            pag_hoje = _abertos(FluxoCaixa.objects.filter(valor_conta__lt=0, data_vencimento=hoje))
            atras = _abertos(FluxoCaixa.objects.filter(valor_conta__gt=0, data_vencimento__lt=hoje, data_vencimento__gte=hoje - timedelta(days=365)))
            recebido = FluxoCaixa.objects.filter(valor_pago__gt=0, data_pagamento=hoje).aggregate(s=Sum("valor_pago"))["s"] or Z
            blocos.append(("Financeiro", [
                ("A receber vencendo hoje", sum((r.saldo_aberto for r in rec_hoje), Z), "brl", reverse("fin_receber") + "?situacao=hoje"),
                ("A pagar vencendo hoje", sum((r.saldo_aberto for r in pag_hoje), Z), "brl", reverse("fin_pagar") + "?situacao=hoje"),
                ("Recebido hoje", recebido, "brl", reverse("fin_receber") + "?situacao=todos&janela=mes"),
                ("Atrasado a receber", sum((r.saldo_aberto for r in atras), Z), "brl", reverse("fin_atrasados")),
            ]))
        except Exception:
            log.exception("Hoje: bloco Financeiro")
    if "Produção" in areas:
        try:
            ontem = hoje - timedelta(days=1)
            a = Apontamento.objects.filter(data=ontem).aggregate(ok=Sum("ok_kg"), ap=Sum("apara_kg"), al=Sum("alca_kg"), bo=Sum("borra_kg"))
            ok = a["ok"] or Z
            perdas = (a["ap"] or Z) + (a["al"] or Z) + (a["bo"] or Z)
            mes = Apontamento.objects.filter(data__gte=hoje.replace(day=1)).aggregate(ok=Sum("ok_kg"))["ok"] or Z
            blocos.append(("Produção", [
                ("Produzido OK ontem (kg)", ok, "kg", reverse("dashboard")),
                ("Perdas ontem", (perdas / (ok + perdas)) if ok + perdas else None, "pct", reverse("dashboard")),
                ("Produzido OK no mês (kg)", mes, "kg", reverse("dashboard")),
            ]))
        except Exception:
            log.exception("Hoje: bloco Produção")
    return blocos


def filas(user):
    out = []
    for fn in FILAS:
        try:
            r = fn(user)
        except Exception:
            log.exception("Hoje: fila %s", getattr(fn, "__name__", fn))
            continue
        if r and r.get("n"):
            out.append(r)
    return out


def tela(request):
    from .problemas_views import _link, resultados
    agora = timezone.localtime()
    try:
        res, _, _ = resultados(request.user)
        acao = [dict(titulo=r.titulo, grav=r.regra.gravidade, area=r.regra.area, valor=r.valor, n=r.n, url=_link(r.regra))
                for r in res if r.regra.gravidade in (PB.CRITICO, PB.ATENCAO)][:8]
    except Exception:
        log.exception("Hoje: problemas")
        acao = []
    saud = "Bom dia" if agora.hour < 12 else ("Boa tarde" if agora.hour < 18 else "Boa noite")
    return render(request, "erp/hoje.html", dict(
        titulo="Hoje", saudacao=f"{saud}, {request.user.first_name or request.user.username}",
        data_extenso=f"{DIAS[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]} de {agora.year}",
        acao=acao, filas=filas(request.user), blocos=numeros(request.user)))
