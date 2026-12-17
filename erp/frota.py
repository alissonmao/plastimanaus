"""Frota (Logística → Frota): veículos, motoristas, documentos e CNH, manutenção por km/data, abastecimentos, custo por km,
cargas com entregas e o app Android do motorista (localização a cada 2 minutos, igual ao da PlasticPlus/Rainha).

- Custo por km = (combustível + manutenção + documentos pagos no período) ÷ km rodado. Km rodado vem dos abastecimentos
  (maior km − menor km do período, com o km anterior ao período como ponto de partida) ou, sem eles, das cargas.
- Consumo (km/l): entre dois abastecimentos de tanque cheio = km rodado ÷ litros colocados no segundo (e nos parciais do meio).
- Plano de manutenção: a cada X km e/ou Y dias; registrar a manutenção com o plano zera a contagem.
- App: o motorista entra com o login dele (Motorista.usuario) em /motorista/; a página liga o rastreio do app
  (window.PlastiApp.iniciarRastreio) com o token do motorista; o app manda lotes para /frota/gps/ e o servidor responde
  se continua rastreando e o intervalo.
"""
import json
import secrets
from collections import defaultdict
from datetime import date, datetime, timedelta
from datetime import timezone as dt_tz
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Max, Q, Sum
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from .seguro import voltar as voltar_seguro
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import problemas as PB
from .models import (TIPO_DOC, TIPO_VEIC, Abastecimento, Carga, CargaEntrega, DocumentoVeiculo, Manutencao, Motorista, PedidoVenda,
                     PlanoManutencao, PosicaoGps, Veiculo)
from .orcamentos import _dec
from .views import _data, mes_atual

Z = Decimal(0)
User = get_user_model()
APK_URL = "https://github.com/alissonmao/plastimanaus/raw/apk/plastimanaus-motorista.apk"


def _int(v):
    try:
        return int(str(v).replace(".", "").strip())
    except (TypeError, ValueError):
        return None


def kg_pedido(p):
    t = Z
    for i in p.itens.all():
        t += i.quantidade if i.unidade == "kg" else (i.quantidade * i.kg_unidade if i.kg_unidade else Z)
    return t


# ------------------------------------------------------------ veículos e motoristas
def veiculos(request):
    if request.method == "POST":
        v = get_object_or_404(Veiculo, pk=request.POST["pk"]) if request.POST.get("pk") else Veiculo()
        v.placa = request.POST.get("placa", "").upper().replace("-", "").replace(" ", "")[:10]
        v.modelo = request.POST.get("modelo", "")[:120]
        v.tipo = request.POST.get("tipo") if request.POST.get("tipo") in dict(TIPO_VEIC) else "caminhao"
        v.ano = _int(request.POST.get("ano"))
        v.renavam = request.POST.get("renavam", "")[:20]
        v.capacidade_kg = _dec(request.POST.get("capacidade_kg"))
        v.km_atual = max(_int(request.POST.get("km_atual")) or 0, v.km_atual if v.pk else 0)
        v.motorista = Motorista.objects.filter(pk=request.POST.get("motorista") or None).first()
        v.ativo = request.POST.get("ativo", "1") == "1"
        if not v.placa:
            messages.error(request, "Informe a placa.")
        elif Veiculo.objects.filter(placa=v.placa).exclude(pk=v.pk).exists():
            messages.error(request, f"A placa {v.placa} já está cadastrada.")
        else:
            v.save()
            messages.success(request, f"Veículo {v.placa} salvo.")
        return redirect("frota_veiculos")
    hoje = date.today()
    rows = list(Veiculo.objects.select_related("motorista").prefetch_related("documentos", "planos"))
    for v in rows:
        v.docs_alerta = [d for d in v.documentos.all() if not d.renovado and d.vencimento <= hoje + timedelta(days=30)]
        v.planos_vencidos = [p for p in v.planos.all() if p.situacao(hoje)[0]]
    return render(request, "erp/frota_veiculos.html", dict(titulo="Veículos", rows=rows, TIPOS=TIPO_VEIC, motoristas=Motorista.objects.filter(ativo=True),
                                                            editar=Veiculo.objects.filter(pk=request.GET.get("editar")).first(), hoje=hoje))


def motoristas(request):
    if request.method == "POST":
        m = get_object_or_404(Motorista, pk=request.POST["pk"]) if request.POST.get("pk") else Motorista()
        if request.POST.get("acao") == "token":
            m.token = secrets.token_urlsafe(32)
            m.save(update_fields=["token"])
            messages.success(request, f"Código do app de {m.nome} trocado: o celular antigo para de mandar a localização.")
            return redirect("frota_motoristas")
        m.nome = request.POST.get("nome", "").strip()[:120]
        m.telefone = request.POST.get("telefone", "")[:40]
        m.cnh_categoria = request.POST.get("cnh_categoria", "").upper()[:5]
        m.cnh_validade = request.POST.get("cnh_validade") or None
        m.usuario = User.objects.filter(pk=request.POST.get("usuario") or None).first()
        m.rastrear = bool(request.POST.get("rastrear"))
        m.intervalo = max(30, min(_int(request.POST.get("intervalo")) or 120, 900))
        m.ativo = request.POST.get("ativo", "1") == "1"
        if not m.token:
            m.token = secrets.token_urlsafe(32)
        if not m.nome:
            messages.error(request, "Informe o nome.")
        elif m.usuario and Motorista.objects.filter(usuario=m.usuario).exclude(pk=m.pk).exists():
            messages.error(request, "Esse login já está ligado a outro motorista.")
        else:
            m.save()
            messages.success(request, f"Motorista {m.nome} salvo.")
        return redirect("frota_motoristas")
    rows = list(Motorista.objects.select_related("usuario"))
    ult = {p["motorista"]: p["em"] for p in PosicaoGps.objects.values("motorista").annotate(em=Max("em"))}
    for m in rows:
        m.ultima_pos = ult.get(m.pk)
    return render(request, "erp/frota_motoristas.html", dict(titulo="Motoristas", rows=rows, hoje=date.today(), apk=APK_URL,
                                                              usuarios=User.objects.filter(is_active=True).order_by("first_name", "username"),
                                                              editar=Motorista.objects.filter(pk=request.GET.get("editar")).first()))


# ------------------------------------------------------------ documentos
def documentos(request):
    if request.method == "POST":
        a = request.POST.get("acao")
        if a == "novo":
            v = get_object_or_404(Veiculo, pk=request.POST.get("veiculo"))
            tipo = request.POST.get("tipo") if request.POST.get("tipo") in dict(TIPO_DOC) else "outro"
            if not request.POST.get("vencimento"):
                messages.error(request, "Informe o vencimento.")
                return redirect("frota_documentos")
            with transaction.atomic():
                if tipo != "outro":   # o novo substitui o anterior do mesmo tipo
                    v.documentos.filter(tipo=tipo, renovado=False).update(renovado=True)
                DocumentoVeiculo.objects.create(veiculo=v, tipo=tipo, descricao=request.POST.get("descricao", "")[:120], vencimento=request.POST["vencimento"],
                                                valor=_dec(request.POST.get("valor")), pago_em=request.POST.get("pago_em") or None)
            messages.success(request, "Documento registrado.")
        elif a == "renovado":
            DocumentoVeiculo.objects.filter(pk=request.POST.get("pk")).update(renovado=True)
        return redirect("frota_documentos")
    hoje = date.today()
    docs = list(DocumentoVeiculo.objects.filter(renovado=False).select_related("veiculo"))
    cnhs = list(Motorista.objects.filter(ativo=True).exclude(cnh_validade=None).order_by("cnh_validade"))
    return render(request, "erp/frota_documentos.html", dict(titulo="Documentos e CNH", docs=docs, cnhs=cnhs, hoje=hoje, d30=hoje + timedelta(days=30),
                                                              TIPOS=TIPO_DOC, veiculos=Veiculo.objects.filter(ativo=True)))


# ------------------------------------------------------------ manutenção
def manutencoes(request):
    if request.method == "POST":
        a = request.POST.get("acao")
        v = get_object_or_404(Veiculo, pk=request.POST.get("veiculo"))
        if a == "plano":
            if request.POST.get("servico") and (_int(request.POST.get("cada_km")) or _int(request.POST.get("cada_dias"))):
                PlanoManutencao.objects.create(veiculo=v, servico=request.POST["servico"][:120], cada_km=_int(request.POST.get("cada_km")),
                                               cada_dias=_int(request.POST.get("cada_dias")), ultimo_km=_int(request.POST.get("ultimo_km")) or v.km_atual,
                                               ultima_data=request.POST.get("ultima_data") or date.today())
                messages.success(request, "Plano de manutenção criado.")
            else:
                messages.error(request, "Informe o serviço e a cada quantos km ou dias.")
        else:
            km = _int(request.POST.get("km"))
            plano = PlanoManutencao.objects.filter(pk=request.POST.get("plano") or None, veiculo=v).first()
            servico = request.POST.get("servico", "").strip() or (plano.servico if plano else "")
            if not servico:
                messages.error(request, "Informe o serviço.")
                return redirect("frota_manutencoes")
            with transaction.atomic():
                dt = _data(request.POST.get("data"), date.today())
                Manutencao.objects.create(veiculo=v, plano=plano, data=dt, km=km, servico=servico[:200], oficina=request.POST.get("oficina", "")[:120],
                                          tipo="preventiva" if plano else (request.POST.get("tipo") or "corretiva"), valor=_dec(request.POST.get("valor"), Z), por=request.user)
                v.subir_km(km)
                if plano:
                    plano.ultimo_km, plano.ultima_data = km or v.km_atual, dt
                    plano.save()
            messages.success(request, "Manutenção registrada.")
        return redirect("frota_manutencoes")
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    hoje = date.today()
    planos = list(PlanoManutencao.objects.select_related("veiculo").filter(veiculo__ativo=True))
    for p in planos:
        p.vencido, p.falta = p.situacao(hoje)
    planos.sort(key=lambda p: (not p.vencido, p.veiculo.placa))
    rows = list(Manutencao.objects.filter(data__range=(de, ate)).select_related("veiculo"))
    return render(request, "erp/frota_manutencoes.html", dict(titulo="Manutenção da frota", rows=rows, planos=planos, de=de, ate=ate,
                                                               total=sum((m.valor for m in rows), Z), veiculos=Veiculo.objects.filter(ativo=True)))


# ------------------------------------------------------------ abastecimentos
def consumo(abastecimentos):
    """Marca a.kml nos abastecimentos de tanque cheio (lista ordenada por km)."""
    ant, litros = None, Z
    for a in abastecimentos:
        a.kml = None
        litros += a.litros
        if a.tanque_cheio:
            if ant is not None and a.km > ant and litros:
                a.kml = Decimal(a.km - ant) / litros
            ant, litros = a.km, Z
    return abastecimentos


def abastecimentos(request):
    if request.method == "POST":
        v = get_object_or_404(Veiculo, pk=request.POST.get("veiculo"))
        km, litros, valor = _int(request.POST.get("km")), _dec(request.POST.get("litros")), _dec(request.POST.get("valor"))
        if not (km and litros and valor):
            messages.error(request, "Informe km, litros e valor.")
        else:
            if km < v.km_atual - 5000:
                messages.warning(request, f"O km informado ({km}) é bem menor que o km atual do veículo ({v.km_atual}). Confira.")
            Abastecimento.objects.create(veiculo=v, km=km, litros=litros, valor=valor, posto=request.POST.get("posto", "")[:120],
                                         data=_data(request.POST.get("data"), date.today()), tanque_cheio=bool(request.POST.get("tanque_cheio")),
                                         motorista=Motorista.objects.filter(pk=request.POST.get("motorista") or None).first() or v.motorista, por=request.user)
            v.subir_km(km)
            messages.success(request, "Abastecimento registrado.")
        return redirect(voltar_seguro(request, "frota_abastecimentos"))
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    vid = request.GET.get("v", "")
    qs = Abastecimento.objects.select_related("veiculo", "motorista")
    if vid:
        qs = qs.filter(veiculo_id=vid)
    por_v = defaultdict(list)
    for a in qs.order_by("veiculo", "km"):
        por_v[a.veiculo_id].append(a)
    rows = []
    for lst in por_v.values():
        rows += [a for a in consumo(lst) if de <= a.data <= ate]
    rows.sort(key=lambda a: (a.data, a.km), reverse=True)
    for a in rows:
        a.preco_l = a.valor / a.litros if a.litros else None
    return render(request, "erp/frota_abastecimentos.html", dict(titulo="Abastecimentos", rows=rows, de=de, ate=ate, vid=vid,
                                                                  veiculos=Veiculo.objects.filter(ativo=True), motoristas=Motorista.objects.filter(ativo=True),
                                                                  litros=sum((a.litros for a in rows), Z), valor=sum((a.valor for a in rows), Z)))


# ------------------------------------------------------------ custos
def calcular_custos(de, ate):
    out = []
    for v in Veiculo.objects.all():
        ab = list(v.abastecimentos.filter(data__range=(de, ate)).order_by("km"))
        anterior = v.abastecimentos.filter(data__lt=de).aggregate(m=Max("km"))["m"]
        km = Z
        if ab:
            ini = anterior if anterior is not None else ab[0].km
            km = Decimal(max(ab[-1].km - ini, 0))
        if not km:
            km = Decimal(sum((c.km_rodado or 0) for c in v.cargas.filter(data__range=(de, ate))))
        comb = sum((a.valor for a in ab), Z)
        litros = sum((a.litros for a in ab), Z)
        man = v.manutencoes.filter(data__range=(de, ate)).aggregate(s=Sum("valor"))["s"] or Z
        docs = v.documentos.filter(pago_em__range=(de, ate)).aggregate(s=Sum("valor"))["s"] or Z
        tot = comb + man + docs
        if not (tot or km) and not v.ativo:
            continue
        out.append(dict(v=v, km=km, litros=litros, comb=comb, man=man, docs=docs, total=tot, por_km=(tot / km) if km else None,
                        kml=(km / litros) if litros and km else None, entregas=CargaEntrega.objects.filter(carga__veiculo=v, entregue_em__date__range=(de, ate)).count()))
    return out


def custos(request):
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    rows = calcular_custos(de, ate)
    tot = {k: sum((r[k] for r in rows), Z) for k in ("km", "litros", "comb", "man", "docs", "total")}
    tot["por_km"] = tot["total"] / tot["km"] if tot["km"] else None
    return render(request, "erp/frota_custos.html", dict(titulo="Custos da frota", rows=rows, tot=tot, de=de, ate=ate))


# ------------------------------------------------------------ cargas
def cargas(request):
    if request.method == "POST":
        v = get_object_or_404(Veiculo, pk=request.POST.get("veiculo"))
        m = get_object_or_404(Motorista, pk=request.POST.get("motorista") or (v.motorista_id or 0))
        with transaction.atomic():
            c = Carga.objects.create(numero=(Carga.objects.aggregate(m=Max("numero"))["m"] or 0) + 1, veiculo=v, motorista=m,
                                     data=_data(request.POST.get("data"), date.today()), criada_por=request.user)
            for n, p in enumerate(PedidoVenda.objects.filter(pk__in=request.POST.getlist("pedido")).prefetch_related("itens")):
                CargaEntrega.objects.create(carga=c, pedido=p, ordem=n, cliente=p.cliente, cidade=p.cidade, peso_kg=kg_pedido(p) or None)
        return redirect("frota_carga", pk=c.pk)
    de = _data(request.GET.get("de"), mes_atual()[0])
    ate = _data(request.GET.get("ate"), mes_atual()[1])
    rows = list(Carga.objects.filter(Q(data__range=(de, ate)) | Q(situacao__in=["montando", "rota"])).select_related("veiculo", "motorista")
                .prefetch_related("entregas").distinct())
    em_carga = set(CargaEntrega.objects.exclude(carga__situacao="cancelada").exclude(pedido=None).values_list("pedido_id", flat=True))
    pend = [p for p in PedidoVenda.objects.filter(situacao__in=["aberto", "producao", "faturado"]).prefetch_related("itens").order_by("previsao_entrega", "numero")
            if p.pk not in em_carga]
    for p in pend:
        p.kg = kg_pedido(p)
    return render(request, "erp/frota_cargas.html", dict(titulo="Cargas e entregas", rows=rows, de=de, ate=ate, pendentes=pend,
                                                          veiculos=Veiculo.objects.filter(ativo=True), motoristas=Motorista.objects.filter(ativo=True), hoje=date.today()))


def _pode_carga(request, c):
    eu = getattr(request.user, "motorista", None)
    if eu and eu.pk == c.motorista_id:
        return True
    if request.user.is_staff or "Logística" in PB.areas_do_usuario(request.user):
        return True
    raise PermissionDenied


def carga(request, pk):
    c = get_object_or_404(Carga.objects.select_related("veiculo", "motorista"), pk=pk)
    _pode_carga(request, c)
    if request.method == "POST":
        a = request.POST.get("acao")
        if a == "entrega" and c.situacao in ("montando", "rota") and request.POST.get("cliente"):
            CargaEntrega.objects.create(carga=c, ordem=c.entregas.count(), cliente=request.POST["cliente"][:300], endereco=request.POST.get("endereco", "")[:300],
                                        cidade=request.POST.get("cidade", "")[:120], peso_kg=_dec(request.POST.get("peso_kg")))
        elif a == "tirar" and c.situacao == "montando":
            c.entregas.filter(pk=request.POST.get("entrega")).delete()
        elif a == "subir":
            lst = list(c.entregas.all())
            i = next((k for k, e in enumerate(lst) if str(e.pk) == request.POST.get("entrega")), 0)
            if i > 0:
                lst[i - 1], lst[i] = lst[i], lst[i - 1]
                for k, e in enumerate(lst):
                    if e.ordem != k:
                        e.ordem = k
                        e.save(update_fields=["ordem"])
        elif a == "sair" and c.situacao == "montando":
            km = _int(request.POST.get("km")) or c.veiculo.km_atual
            c.situacao, c.km_saida, c.saida_em = "rota", km, timezone.now()
            c.save()
            c.veiculo.subir_km(km)
        elif a == "entregue" and c.situacao == "rota":
            e = get_object_or_404(CargaEntrega, pk=request.POST.get("entrega"), carga=c)
            e.entregue_em, e.recebedor = timezone.now(), request.POST.get("recebedor", "")[:120]
            e.problema = request.POST.get("problema", "")[:200]
            ult = PosicaoGps.objects.filter(motorista=c.motorista, em__gte=timezone.now() - timedelta(minutes=10)).order_by("-em").first()
            if ult:
                e.lat, e.lon = ult.lat, ult.lon
            e.save()
            if e.pedido and not e.problema and not CargaEntrega.objects.filter(pedido=e.pedido, entregue_em=None).exclude(carga__situacao="cancelada").exists():
                from .orcamentos import _hist
                e.pedido.situacao = "entregue"
                e.pedido.save(update_fields=["situacao"])
                _hist(c.motorista.nome, f"Entregue na carga {c.numero}" + (f" (recebeu: {e.recebedor})" if e.recebedor else ""), ped=e.pedido)
        elif a == "finalizar" and c.situacao == "rota":
            km = _int(request.POST.get("km"))
            if not km or (c.km_saida and km < c.km_saida):
                messages.error(request, "Informe o km de chegada (maior que o de saída).")
            else:
                c.situacao, c.km_chegada, c.chegada_em = "finalizada", km, timezone.now()
                c.save()
                c.veiculo.subir_km(km)
        elif a == "cancelar" and c.situacao == "montando":
            c.situacao = "cancelada"
            c.save()
        return redirect(voltar_seguro(request, reverse("frota_carga", args=[c.pk])))
    ents = list(c.entregas.select_related("pedido"))
    return render(request, "erp/frota_carga.html", dict(titulo=f"Carga {c.numero}", c=c, ents=ents, peso=sum((e.peso_kg or Z for e in ents), Z)))


def romaneio(request, pk):
    c = get_object_or_404(Carga.objects.select_related("veiculo", "motorista"), pk=pk)
    _pode_carga(request, c)
    ents = list(c.entregas.select_related("pedido").prefetch_related("pedido__itens"))
    return render(request, "erp/frota_romaneio.html", dict(c=c, ents=ents, peso=sum((e.peso_kg or Z for e in ents), Z), esconder_angel=True))


# ------------------------------------------------------------ mapa e GPS
def mapa(request):
    dia = _data(request.GET.get("dia"), date.today())
    mots = list(Motorista.objects.filter(ativo=True))
    pontos = []
    for m in mots:
        p = PosicaoGps.objects.filter(motorista=m).order_by("-em").first()
        if p:
            pontos.append(dict(id=m.pk, nome=m.nome, lat=p.lat, lon=p.lon, em=timezone.localtime(p.em).strftime("%d/%m %H:%M"),
                               vel=round((p.vel or 0) * 3.6), bat=p.bat, velho=(timezone.now() - p.em) > timedelta(minutes=30)))
    sel = Motorista.objects.filter(pk=request.GET.get("m")).first()
    rastro, entregas = [], []
    if sel:
        ini = timezone.make_aware(datetime.combine(dia, datetime.min.time()))
        rastro = [[p.lat, p.lon] for p in PosicaoGps.objects.filter(motorista=sel, em__range=(ini, ini + timedelta(days=1))).only("lat", "lon")]
        entregas = [dict(cliente=e.cliente, lat=e.lat, lon=e.lon, em=timezone.localtime(e.entregue_em).strftime("%H:%M"))
                    for e in CargaEntrega.objects.filter(carga__motorista=sel, entregue_em__date=dia).exclude(lat=None)]
    return render(request, "erp/frota_mapa.html", dict(titulo="Mapa da frota", pontos=pontos, mots=mots, sel=sel, dia=dia,
                                                        dados=json.dumps(dict(pontos=pontos, rastro=rastro, entregas=entregas))))


@csrf_exempt
@require_POST
def gps(request):
    tok = request.headers.get("x-token", "")
    m = Motorista.objects.filter(token=tok, ativo=True).first() if len(tok) >= 20 else None
    if not m:
        return HttpResponseForbidden("token")
    try:
        pontos = json.loads(request.body or b"{}").get("pontos") or []
    except ValueError:
        return JsonResponse({"erro": "json"}, status=400)
    agora = timezone.now()
    novos = []
    for p in pontos[:500]:
        try:
            em = datetime.fromtimestamp(float(p["t"]) / 1000, tz=dt_tz.utc)
            lat, lon = float(p["lat"]), float(p["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or em > agora + timedelta(minutes=10) or em < agora - timedelta(days=7):
            continue
        novos.append(PosicaoGps(motorista=m, em=em, lat=lat, lon=lon, vel=p.get("vel"), prec=p.get("prec"),
                                bat=int(p["bat"]) if isinstance(p.get("bat"), (int, float)) else None))
    PosicaoGps.objects.bulk_create(novos)
    return JsonResponse({"rastrear": m.rastrear, "intervalo": m.intervalo, "gravados": len(novos)})


# ------------------------------------------------------------ app do motorista
def app_motorista(request):
    m = getattr(request.user, "motorista", None)
    if not m:
        return render(request, "erp/frota_app.html", dict(titulo="App do motorista", m=None, apk=APK_URL))
    if not m.token:
        m.token = secrets.token_urlsafe(32)
        m.save(update_fields=["token"])
    hoje = date.today()
    cs = list(Carga.objects.filter(motorista=m).filter(Q(situacao__in=["montando", "rota"]) | Q(data=hoje)).select_related("veiculo")
              .prefetch_related("entregas").order_by("data", "numero"))
    return render(request, "erp/frota_app.html", dict(titulo="Minhas entregas", m=m, cargas=cs, apk=APK_URL, hoje=hoje,
                                                      veiculo=m.veiculos.filter(ativo=True).first()))


# ------------------------------------------------------------ Hoje, rotina e sino
from .hoje import fila  # noqa: E402
from .rotina import tarefa  # noqa: E402

tarefa("frota_cargas", "Logística", "Começo do dia", "Montar as cargas do dia com os pedidos prontos e imprimir o romaneio.")
tarefa("frota_mapa", "Logística", "Durante o dia", "Acompanhar os motoristas no mapa e as entregas feitas.")
tarefa("frota_abastecimentos", "Logística", "Toda semana", "Lançar os abastecimentos e conferir o consumo (km/l) de cada veículo.")
tarefa("frota_documentos", "Logística", "Todo mês", "Conferir documentos dos veículos e CNH dos motoristas que vencem nos próximos 30 dias.")


@fila
def f_cargas(user):
    if "Logística" not in PB.areas_do_usuario(user):
        return None
    return dict(titulo="Cargas montando ou em rota", n=Carga.objects.filter(situacao__in=["montando", "rota"]).count(), url=reverse("frota_cargas"))


@PB.regra("frota_documentos", "Documento de veículo ou CNH vencendo", "Logística", PB.ATENCAO,
          "Renove e registre o documento novo em Logística → Frota → Documentos (o novo substitui o anterior).", fonte="frota", link="frota_documentos")
def r_frota_documentos(ctx):
    lim = ctx.hoje + timedelta(days=30)
    itens = [dict(o_que=d.get_tipo_display(), de=d.veiculo.placa, vence=d.vencimento, dias=(d.vencimento - ctx.hoje).days)
             for d in DocumentoVeiculo.objects.filter(renovado=False, vencimento__lte=lim, veiculo__ativo=True).select_related("veiculo")]
    itens += [dict(o_que="CNH", de=m.nome, vence=m.cnh_validade, dias=(m.cnh_validade - ctx.hoje).days)
              for m in Motorista.objects.filter(ativo=True, cnh_validade__lte=lim)]
    if not itens:
        return None
    itens.sort(key=lambda i: i["dias"])
    venc = sum(1 for i in itens if i["dias"] < 0)
    return PB.Resultado(PB.plural(len(itens), "documento vencendo", "documentos vencendo") + " em 30 dias" + (f" ({venc} já vencido{'s' if venc > 1 else ''})" if venc else ""),
                        "Documentos dos veículos e CNH dos motoristas. Dias negativos = já venceu.", itens,
                        [("o_que", "Documento", "txt"), ("de", "Veículo / motorista", "txt"), ("vence", "Vence", "data"), ("dias", "Dias", "int")],
                        None, extra=dict(sem_valor=True))


@PB.regra("frota_manutencao", "Manutenção preventiva vencida", "Logística", PB.ATENCAO,
          "Leve o veículo para a manutenção e registre com o plano em Logística → Frota → Manutenções.", fonte="frota", link="frota_manutencoes")
def r_frota_manutencao(ctx):
    itens = []
    for p in PlanoManutencao.objects.filter(veiculo__ativo=True).select_related("veiculo"):
        venc, falta = p.situacao(ctx.hoje)
        if venc:
            itens.append(dict(placa=p.veiculo.placa, servico=p.servico, situacao=falta))
    if not itens:
        return None
    return PB.Resultado(PB.plural(len(itens), "manutenção preventiva vencida", "manutenções preventivas vencidas"),
                        "Passou do km ou dos dias do plano de manutenção.", itens,
                        [("placa", "Placa", "txt"), ("servico", "Serviço", "txt"), ("situacao", "Situação", "txt")], None, extra=dict(sem_valor=True))
