"""Rotina de cada usuário: o que a pessoa faz, em que momento do dia e onde fica no sistema (impressa pelo navegador).

TAREFAS = (rota, área, momento, texto). Entra na rotina de quem tem a área (problemas.areas_do_usuario; administrador
vê todas). O "onde ir" sai do menu de verdade (context_processors.GRUPOS): mudou o menu, a rotina acompanha.
Os módulos novos acrescentam as próprias tarefas com `tarefa(...)`. Rota que não existe é pulada.
"""
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, render

from . import problemas as PB
from .context_processors import GRUPOS, MENU, _url

MOMENTOS = ["Começo do dia", "Durante o dia", "Fim do dia", "Toda semana", "Todo mês"]
TAREFAS = [
    ("hoje", None, "Começo do dia", "Abrir a tela Hoje: ver o que pede ação, as filas de trabalho e os números do dia."),
    ("problemas", None, "Começo do dia", "Resolver os problemas críticos do sino; os de atenção, ao longo da semana."),
    ("resumo_dia", "Financeiro", "Começo do dia", "Ler o Resumo do dia: o que aconteceu ontem e o que vence hoje."),
    ("fin_receber", "Financeiro", "Começo do dia", "Conferir os títulos que vencem hoje e os atrasados; cobrar os atrasados."),
    ("fin_pagar", "Financeiro", "Começo do dia", "Separar o que vence hoje para pagamento."),
    ("fin_fluxo", "Financeiro", "Toda semana", "Olhar o fluxo de caixa projetado das próximas semanas."),
    ("fin_dre", "Financeiro", "Todo mês", "Fechar o mês na DRE gerencial e conferir as maiores despesas."),
    ("kpi_financeiro", "Financeiro", "Todo mês", "Acompanhar prazo médio de recebimento, inadimplência e dias de caixa."),
    ("vendas", "Vendas", "Começo do dia", "Ver o faturamento do mês e o ritmo contra o mês anterior."),
    ("fat_pedidos", "Vendas", "Durante o dia", "Acompanhar os pedidos na etapa Faturar e os atrasados."),
    ("kpi_clientes", "Vendas", "Toda semana", "Ver clientes novos, perdidos e \"caindo\" e ligar para quem parou de comprar."),
    ("kpi_produtos", "Vendas", "Todo mês", "Conferir preço médio por kg e a curva ABC dos produtos."),
    ("apontamentos", "Produção", "Fim do dia", "Lançar ou conferir os apontamentos de cada máquina e turno."),
    ("dashboard", "Produção", "Começo do dia", "Ver o Chão de Fábrica: produção, perdas e máquinas paradas de ontem."),
    ("kpi_producao", "Produção", "Toda semana", "Acompanhar kg produzido × vendido e as perdas por setor."),
    ("est_cobertura", "Estoque", "Toda semana", "Ver os produtos com cobertura baixa e o que falta para os pedidos."),
    ("kpi_saude", "Sistema", "Toda semana", "Corrigir no Omie o que a Saúde dos dados apontar."),
    ("omie", "Sistema", "Durante o dia", "Conferir se a sincronização com o Omie está rodando sem erro."),
]


def tarefa(rota, area, momento, texto):
    TAREFAS.append((rota, area, momento, texto))


def _onde(rota):
    """Caminho no menu: seção › grupo › aba."""
    for secao, _, itens in MENU:
        for it in itens:
            if it[0] == "g" and any(r == rota for r, _ in GRUPOS[it[1]][1]):
                aba = next(rot for r, rot in GRUPOS[it[1]][1] if r == rota)
                nome = GRUPOS[it[1]][0]
                return f"{secao} › {nome}" + ("" if aba == nome else f" › {aba}")
            if it[0] == rota:
                return f"{secao} › {it[1]}"
    return {"hoje": "Hoje (topo do menu)", "problemas": "Problemas para resolver (topo do menu)"}.get(rota, "")


def rotina_de(user):
    areas = PB.areas_do_usuario(user)
    por_momento = {m: [] for m in MOMENTOS}
    for rota, area, momento, texto in TAREFAS:
        if area and area not in areas:
            continue
        url = _url(rota)
        if not url:
            continue
        por_momento[momento].append(dict(texto=texto, url=url, onde=_onde(rota), area=area or "Todos"))
    return [(m, por_momento[m]) for m in MOMENTOS if por_momento[m]]


def minha(request):
    return render(request, "erp/rotina.html", dict(titulo="Minha rotina", pessoa=request.user, rotina=rotina_de(request.user)))


def de_usuario(request, pk):
    if not request.user.is_staff:
        raise PermissionDenied
    u = get_object_or_404(User, pk=pk)
    return render(request, "erp/rotina.html", dict(titulo=f"Rotina de {u.get_full_name() or u.username}", pessoa=u, rotina=rotina_de(u)))


def todos(request):
    if not request.user.is_staff:
        raise PermissionDenied
    pessoas = [dict(u=u, n=sum(len(t) for _, t in rotina_de(u)), areas=", ".join(sorted(PB.areas_do_usuario(u))))
               for u in User.objects.filter(is_active=True).order_by("first_name", "username")]
    return render(request, "erp/rotina_todos.html", dict(titulo="Rotina de todos", pessoas=pessoas))
