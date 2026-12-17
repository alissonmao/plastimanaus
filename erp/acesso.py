"""Quem abre cada tela do ERP.

As áreas são os mesmos grupos de Cadastros → Usuários (Financeiro, Vendas, Produção, Estoque, Compras, Logística, Cadastro).
Administrador (is_staff) abre tudo. Vendedor ligado ao Omie ganha Vendas sozinho (erp/problemas.py: areas_do_usuario).
A regra vale pelo começo do endereço; o mais específico da lista vem primeiro.
Telas fora da lista (Hoje, Problemas, Rotina, Secretaria, app do motorista…) ficam abertas a quem tem login,
e cada uma já filtra o que mostra.
"""
import re

from . import problemas as PB

ADMIN = "admin"

# (começo do endereço, área exigida, só para gravar?)
REGRAS = [
    ("/relatorios/kpi/financeiro/", "Financeiro", False),
    ("/relatorios/kpi/clientes/", "Vendas", False),
    ("/relatorios/kpi/produtos/", "Vendas", False),
    ("/relatorios/kpi/producao/", "Produção", False),
    ("/relatorios/kpi/saude/", ADMIN, False),
    ("/relatorios/", "Produção", False),
    ("/financeiro/", "Financeiro", False),
    ("/fluxo-caixa/", "Financeiro", False),
    ("/vendas-plasti/", "Vendas", False),
    ("/vendas/", "Vendas", False),
    ("/faturamento/", "Vendas", False),
    ("/chao-de-fabrica/", "Produção", False),
    ("/apontamentos/", "Produção", False),
    ("/estoque/", "Estoque", False),
    ("/almoxarifado/", "Estoque", False),
    ("/compras/solicitacoes/", None, False),   # qualquer pessoa pede material; a tela já mostra só as próprias
    ("/compras/", "Compras", False),
    ("/logistica/", "Logística", False),
    ("/cadastros/", "Cadastro", True),        # consultar é livre; incluir, alterar e excluir pede a área Cadastro
    ("/omie/", ADMIN, False),
    ("/sistema/", ADMIN, False),
]


# Carga aberta pelo app do motorista: a própria tela confere se a carga é dele (frota._pode_carga).
LIVRES_COM_CHECAGEM = re.compile(r"^/logistica/cargas/\d+/(romaneio/)?$")


def area_exigida(path, metodo="GET"):
    """Área que o endereço exige (None = livre para quem tem login)."""
    if LIVRES_COM_CHECAGEM.match(path):
        return None
    for inicio, area, so_gravar in REGRAS:
        if path.startswith(inicio):
            if so_gravar and metodo in ("GET", "HEAD", "OPTIONS"):
                return None
            return area
    return None


def pode(user, path, metodo="GET"):
    if not user or not user.is_authenticated:
        return False
    if user.is_staff or user.is_superuser:
        return True
    area = area_exigida(path, metodo)
    if area is None:
        return True
    if area == ADMIN:
        return False
    areas = getattr(user, "_areas_acesso", None)
    if areas is None:   # uma consulta por pedido (o menu pergunta por dezenas de telas)
        areas = PB.areas_do_usuario(user)
        try:
            user._areas_acesso = areas
        except AttributeError:
            pass
    return area in areas
