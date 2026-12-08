"""Resumo do dia (o "relatório das 8h"): o que aconteceu no último dia útil e o que vence hoje, numa tela só.

Segunda-feira cobre sexta, sábado e domingo. Cada pessoa vê só os blocos das áreas que tem.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.shortcuts import render
from django.utils import timezone

from . import problemas as PB
from .models import Apontamento, FluxoCaixa, PedidoOmie, Venda

Z = Decimal(0)


def periodo_anterior(hoje):
    """(de, ate) do "ontem": na segunda, de sexta a domingo."""
    if hoje.weekday() == 0:
        return hoje - timedelta(days=3), hoje - timedelta(days=1)
    return hoje - timedelta(days=1), hoje - timedelta(days=1)


def montar(user, hoje=None):
    hoje = hoje or timezone.localdate()
    de, ate = periodo_anterior(hoje)
    areas = PB.areas_do_usuario(user)
    vend = PB.vendedor_do_usuario(user)
    blocos = []
    if "Vendas" in areas:
        v = Venda.objects.filter(data__range=(de, ate))
        p = PedidoOmie.objects.filter(data_inclusao__range=(de, ate), cancelado=False)
        if vend:
            v, p = v.filter(vendedor=vend), p.filter(vendedor=vend)
        a = v.aggregate(s=Sum("total"), kg=Sum("kg"), c=Count("cliente", distinct=True))
        top = list(v.values("cliente").annotate(s=Sum("total")).order_by("-s")[:5])
        blocos.append(dict(area="Vendas", numeros=[("Faturado", a["s"] or Z, "brl"), ("Kg faturados", a["kg"] or Z, "kg"),
                                                   ("Clientes", a["c"] or 0, "int"), ("Pedidos novos no Omie", p.count(), "int")],
                           lista_titulo="Maiores clientes", lista=[(t["cliente"], t["s"]) for t in top]))
    if "Financeiro" in areas:
        pagos = FluxoCaixa.objects.filter(data_pagamento__range=(de, ate))
        rec = pagos.filter(valor_pago__gt=0).aggregate(s=Sum("valor_pago"))["s"] or Z
        pag = -(pagos.filter(valor_pago__lt=0).aggregate(s=Sum("valor_pago"))["s"] or Z)
        vence = [r for r in FluxoCaixa.objects.filter(data_vencimento=hoje) if not r.quitado and r.saldo_aberto > 0]
        a_rec = sorted((r for r in vence if r.receber), key=lambda r: -r.saldo_aberto)
        a_pag = sorted((r for r in vence if not r.receber), key=lambda r: -r.saldo_aberto)
        blocos.append(dict(area="Financeiro", numeros=[("Recebido", rec, "brl"), ("Pago", pag, "brl"),
                                                       ("A receber vencendo hoje", sum((r.saldo_aberto for r in a_rec), Z), "brl"),
                                                       ("A pagar vencendo hoje", sum((r.saldo_aberto for r in a_pag), Z), "brl")],
                           lista_titulo="Vence hoje (maiores)", lista=[(f"{'Receber' if r.receber else 'Pagar'} · {r.fornecedor}", r.saldo_aberto)
                                                                     for r in sorted(a_rec[:5] + a_pag[:5], key=lambda r: -r.saldo_aberto)]))
    if "Produção" in areas:
        ap = Apontamento.objects.filter(data__range=(de, ate))
        a = ap.aggregate(ok=Sum("ok_kg"), apara=Sum("apara_kg"), alca=Sum("alca_kg"), borra=Sum("borra_kg"), n=Count("id"))
        ok = a["ok"] or Z
        perdas = (a["apara"] or Z) + (a["alca"] or Z) + (a["borra"] or Z)
        parados = ap.filter(ok_kg=0, apara_kg=0, alca_kg=0, borra_kg=0).count()
        blocos.append(dict(area="Produção", numeros=[("Produzido OK (kg)", ok, "kg"), ("Perdas (kg)", perdas, "kg"),
                                                     ("% de perdas", (perdas / (ok + perdas)) if ok + perdas else None, "pct"),
                                                     ("Apontamentos com 0 kg", parados, "int")],
                           lista_titulo="Por máquina (kg OK)",
                           lista=[(x["maquina__descricao"], x["s"]) for x in ap.values("maquina__descricao").annotate(s=Sum("ok_kg")).order_by("-s")[:6]]))
    return de, ate, blocos


def tela(request):
    de, ate, blocos = montar(request.user)
    return render(request, "erp/resumo_dia.html", dict(titulo="Resumo do dia", de=de, ate=ate, blocos=blocos))
