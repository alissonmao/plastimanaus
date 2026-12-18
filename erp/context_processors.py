from django.urls import NoReverseMatch, reverse

from secretaria.acesso import tem_secretaria

from . import acesso
from .cadastros import CADASTROS

# Telas parecidas viram abas no topo da página; no menu lateral aparece só o grupo, que leva à primeira aba.
# Rotas que ainda não existem são puladas sozinhas (os módulos novos entram aqui conforme ficam prontos).
GRUPOS = {
    "contas": ("Contas a receber e a pagar", [("fin_receber", "Contas a receber"), ("fin_pagar", "Contas a pagar"), ("fin_pagamentos", "Pagamentos do dia"),
                                             ("fin_atrasados", "Inadimplência"), ("fin_conciliacao", "Conciliação bancária"),
                                             ("fin_dda", "DDA")]),
    "analises": ("Fluxo, DRE e extrato", [("fin_fluxo", "Fluxo de caixa projetado"), ("fin_dre", "DRE gerencial"),
                                          ("fin_extrato", "Extrato por conta")]),
    "custos": ("Custos", [("custo_operacional", "Custo operacional"), ("custo_painel", "Painel de custos"),
                          ("custo_classificacao", "Classificação das contas")]),
    "vendas": ("Faturamento", [("vendas", "Visão geral"), ("fat_emitidas", "Todas as notas emitidas"), ("fat_canceladas", "Notas canceladas"),
                               ("fat_devolvidas", "Notas devolvidas"),
                               ("fat_notas", "Notas faturadas (itens)"), ("fat_clientes", "Clientes"),
                               ("fat_vendedores", "Vendedores"), ("fat_produtos", "Produtos")]),
    "fiscal": ("Fiscal", [("fiscal", "Resumo"), ("fiscal_uf", "Por estado (UF)"), ("fiscal_cfop", "Por CFOP"),
                          ("fiscal_pendencias", "Pendências")]),
    "pedidos": ("Orçamentos e pedidos", [("orc_lista", "Orçamentos"), ("orc_funil", "Funil"), ("ped_lista", "Pedidos de venda"),
                                         ("fat_pedidos", "Pedidos (Omie)"), ("vendas_plasti", "Pedidos e metas (Plasti)")]),
    "whats": ("WhatsApp", [("wa_conversas", "Conversas"), ("wa_atendimento", "Atendimento"), ("wa_campanhas", "Campanhas"),
                           ("wa_conectar", "Conectar celular"), ("wa_config", "Configurar")]),
    "compras": ("Compras", [("cmp_solicitacoes", "Solicitações"), ("cmp_cotacoes", "Cotações"), ("cmp_aprovacao", "Aprovação"),
                            ("cmp_pedidos", "Pedidos de compra"), ("cmp_fornecedores", "Fornecedores")]),
    "almox": ("Almoxarifado", [("alm_estoque", "Estoque de uso e consumo"), ("alm_entregas", "Entregas"),
                               ("alm_movimentos", "Movimentações"), ("alm_inventario", "Inventário")]),
    "estoque": ("Estoque (Omie)", [("est_posicao", "Posição de estoque"), ("est_movimentos", "Movimentações"),
                                   ("est_cobertura", "Cobertura"), ("est_produtos", "Produtos (Omie)")]),
    "producao": ("Chão de fábrica", [("dashboard", "Chão de fábrica"), ("apontamentos", "Apontamentos"), ("relatorios", "Relatórios")]),
    "frota": ("Frota", [("frota_cargas", "Cargas"), ("frota_mapa", "Mapa"), ("frota_veiculos", "Veículos"), ("frota_motoristas", "Motoristas"), ("frota_manutencoes", "Manutenções"),
                        ("frota_abastecimentos", "Abastecimentos"), ("frota_documentos", "Documentos"), ("frota_custos", "Custos")]),
    "kpis": ("Relatórios e KPIs", [("kpi_clientes", "Clientes"), ("kpi_produtos", "Produtos"), ("kpi_financeiro", "Financeiro"),
                                   ("kpi_producao", "Produção"), ("kpi_saude", "Saúde dos dados")]),
    "rotina": ("Rotina", [("rotina", "Minha rotina"), ("rotina_todos", "Rotina de todos"), ("resumo_dia", "Resumo do dia")]),
}

# (seção, ícone, itens): item = ("g", chave do grupo) ou (rota, rótulo, args)
MENU = [
    ("Painel", "🏠", [("sec_painel", "Painel", None)]),
    ("Secretaria", "🗓️", [
        ("sec_caixa", "E-mail", None),
        ("sec_agenda", "Agenda", None),
        ("sec_lembretes", "Lembretes", None),
        ("sec_diario", "Diário", None),
        ("sec_angel", "Angel", None),
        ("sec_preferencias", "Configurações", None),
    ]),
    ("Gestão", "📊", [("g", "kpis"), ("g", "rotina")]),
    ("Financeiro", "💰", [("fluxo_caixa", "Visão geral", None), ("g", "contas"), ("g", "analises"), ("g", "custos")]),
    ("Vendas", "📈", [("g", "vendas"), ("g", "fiscal"), ("g", "pedidos"), ("g", "whats")]),
    ("Compras e estoque", "📦", [("g", "compras"), ("g", "almox"), ("g", "estoque")]),
    ("Produção", "🏭", [("g", "producao")]),
    ("Logística", "🚚", [("g", "frota")]),
    ("Cadastros", "🗂️", [("cadastro", v["titulo"], [k]) for k, v in CADASTROS.items()]),
    ("Sistema", "⚙️", [
        ("omie", "Integração Omie", None),
        ("empresas_omie", "Empresas do Omie", None),
        ("clientes_ocultos", "Clientes ocultos", None),
        ("conector_claude", "Conector do Claude", None),
    ]),
]


def _url(rota, args=None):
    try:
        return reverse(rota, args=args or [])
    except NoReverseMatch:
        return None


def abas_do_grupo(chave):
    """[(url, rótulo)] das abas que existem no grupo."""
    out = []
    for rota, rotulo in GRUPOS[chave][1]:
        u = _url(rota)
        if u:
            out.append((u, rotulo))
    return out


def _ativo(path, url):
    return path == url or (url != "/" and len(url) > 1 and path.startswith(url))


def grupo_da_pagina(path):
    """O grupo que tem a tela aberta (a mais específica)."""
    melhor, tam = None, -1
    for chave in GRUPOS:
        for u, _ in abas_do_grupo(chave):
            if _ativo(path, u) and len(u) > tam:
                melhor, tam = chave, len(u)
    return melhor


def abas_da_pagina(path, user=None):
    """Abas para o topo da página atual."""
    melhor = grupo_da_pagina(path)
    if melhor is None:
        return None
    abas = abas_do_grupo(melhor) if user is None else [a for a in abas_do_grupo(melhor) if acesso.pode(user, a[0])]
    if len(abas) < 2:
        return None
    ativos = [u for u, _ in abas if _ativo(path, u)]
    mais = max(ativos, key=len) if ativos else None
    return [dict(url=u, label=r, ativo=u == mais) for u, r in abas]


def menu(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    path = request.path
    grupo_atual = grupo_da_pagina(path)
    secoes = []
    secretaria = tem_secretaria(request.user)
    for titulo, icone, itens in MENU:
        if titulo in ("Painel", "Secretaria") and not secretaria:
            continue
        if titulo == "Cadastros" and request.user.is_staff:
            itens = itens + [("usuarios", "Usuários", None)]
        links = []
        for item in itens:
            if item[0] == "g":
                abas = [a for a in abas_do_grupo(item[1]) if acesso.pode(request.user, a[0])]
                if not abas:
                    continue
                url = abas[0][0]
                ativo = item[1] == grupo_atual
                links.append(dict(url=url, label=GRUPOS[item[1]][0], ativo=ativo, grupo=True))
                continue
            rota, rotulo, args = item
            url = _url(rota, args)
            if not url or not acesso.pode(request.user, url):
                continue
            links.append(dict(url=url, label=rotulo,
                              ativo=path == url or (titulo != "Painel" and url != "/" and path.startswith(url) and len(url) > 1)))
        if not links:
            continue
        # Só o mais específico fica ativo (ex.: /secretaria/email/ e /secretaria/email/contas/)
        ativos = [l for l in links if l["ativo"] and not l.get("grupo")]
        for l in ativos:
            l["ativo"] = len(l["url"]) == max(len(x["url"]) for x in ativos)
        secoes.append(dict(titulo=titulo, icone=icone, itens=links, aberta=any(l["ativo"] for l in links), direto=titulo == "Painel"))
    url = reverse("problemas")
    try:
        from .problemas_views import criticos
        n = criticos(request.user)
    except Exception:
        n = None
    url_hoje = _url("hoje")
    hoje_sec = dict(titulo="Hoje", icone="☀️", itens=[dict(url=url_hoje, label="Hoje", ativo=path == url_hoje)],
                    aberta=path == url_hoje, direto=True) if url_hoje else None
    sino = dict(titulo="Problemas para resolver", icone="🔔", itens=[dict(url=url, label="Problemas para resolver", ativo=path.startswith(url))],
                aberta=path.startswith(url), direto=True, badge=n)
    secoes.insert(1 if secoes and secoes[0]["titulo"] == "Painel" else 0, sino)
    if hoje_sec:
        secoes.insert(0, hoje_sec)
    # Rotina (telas com ☆): não fica no menu lateral; vira abas no topo do conteúdo (static/js/abas.js), como na Rainha.
    favs = list(request.user.favoritos.all())
    if request.user.is_staff:
        url = reverse("auditoria_omie")
        secoes[-1]["itens"].append(dict(url=url, label="Auditoria Omie", ativo=path.startswith(url)))
        url = reverse("sec_integracoes")
        secoes[-1]["itens"].append(dict(url=url, label="Integrações (chaves)", ativo=path.startswith(url)))
        if any(i["ativo"] for i in secoes[-1]["itens"]):
            secoes[-1]["aberta"] = True
        secoes[-1]["itens"].append(dict(url="/admin/", label="Administração", ativo=False))
    return {"menu": secoes, "tem_secretaria": secretaria, "favorito_atual": any(f.url == path for f in favs),
            "abas_tela": abas_da_pagina(path, request.user),
            "rotina_abas": [dict(url=f.url, titulo=f.titulo) for f in favs]}
