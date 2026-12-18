"""Modelos do ERP Plasti Manaus.

Espelham as tabelas do projeto Lovable (Supabase), com os mesmos UUIDs,
para permitir importar os dados existentes sem perder relacionamentos.
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models

from .empresas import PorEmpresa, atual as empresa_atual
from .ocultos import OcultaClientes, com_filtro

PROCESSO_EXTRUSAO = "extrusao"
PROCESSO_CORTE = "corte"
PROCESSOS = [(PROCESSO_EXTRUSAO, "Extrusão"), (PROCESSO_CORTE, "Corte")]
PRODUTO_BOBINA = "Bobina"


class Visiveis(PorEmpresa):
    """Esconde os registros de planilha substituídos pelo Omie (ver erp/fontes.py) e respeita o filtro de empresa."""
    def get_queryset(self):
        return super().get_queryset().filter(sobreposto=False)


class EmpresaOmie(models.Model):
    """Empresa no Omie (cada inscrição estadual tem a sua conta e as suas chaves da API).
    Sem chaves próprias, usa as de Sistema → Integrações (caso da empresa que já existia)."""
    codigo = models.CharField("código", max_length=10, unique=True, help_text="Aparece nas telas, ex.: 201")
    nome = models.CharField("nome curto", max_length=60)
    razao_social = models.CharField("razão social", max_length=200, blank=True)
    cnpj = models.CharField("CNPJ", max_length=20, blank=True)
    inscricao_estadual = models.CharField("inscrição estadual", max_length=30, blank=True)
    app_key_cifrada = models.TextField(blank=True, editable=False)
    app_secret_cifrada = models.TextField(blank=True, editable=False)
    ativa = models.BooleanField("sincronizar", default=True)
    ordem = models.PositiveSmallIntegerField(default=1)
    testado_em = models.DateTimeField(null=True, blank=True)
    ultimo_erro = models.TextField(blank=True)

    class Meta:
        db_table = "empresa_omie"
        ordering = ["ordem", "id"]
        verbose_name = "empresa (Omie)"
        verbose_name_plural = "empresas (Omie)"

    def __str__(self):
        return self.codigo

    @property
    def ie_digitos(self):
        return "".join(c for c in self.inscricao_estadual if c.isdigit())

    @staticmethod
    def _ler(v):
        from secretaria import cripto
        return cripto.decifrar(v) if v else ""

    @staticmethod
    def _gravar(v):
        from secretaria import cripto
        return cripto.cifrar(v.strip()) if v and v.strip() else ""

    @property
    def app_key(self):
        return self._ler(self.app_key_cifrada)

    @app_key.setter
    def app_key(self, v):
        self.app_key_cifrada = self._gravar(v)

    @property
    def app_secret(self):
        return self._ler(self.app_secret_cifrada)

    @app_secret.setter
    def app_secret(self, v):
        self.app_secret_cifrada = self._gravar(v)

    @property
    def chaves_proprias(self):
        return bool(self.app_key_cifrada and self.app_secret_cifrada)


def _empresa_fk():
    return models.ForeignKey("EmpresaOmie", on_delete=models.PROTECT, null=True, blank=True, related_name="+",
                             verbose_name="empresa")


ORIGENS = [("omie", "Omie"), ("planilha", "Planilha")]


class Base(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField("criado em", auto_now_add=True)

    class Meta:
        abstract = True


class Cadastro(Base):
    nome = models.CharField(max_length=200, unique=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        abstract = True
        ordering = ["nome"]

    def __str__(self):
        return self.nome


# ---------------------------------------------------------------- Cadastros
class Setor(Cadastro):
    processo = models.CharField(max_length=20, choices=PROCESSOS)

    class Meta(Cadastro.Meta):
        db_table = "setores"
        verbose_name_plural = "setores"


class Familia(Cadastro):
    setor = models.ForeignKey(Setor, on_delete=models.PROTECT, related_name="familias")

    class Meta(Cadastro.Meta):
        db_table = "familias"
        verbose_name = "família"


class Maquina(Base):
    codigo = models.CharField("código", max_length=50, unique=True)
    descricao = models.CharField("descrição", max_length=200)
    familia = models.ForeignKey(Familia, on_delete=models.PROTECT, related_name="maquinas")
    capacidade_kg_h = models.DecimalField("capacidade kg/h", max_digits=12, decimal_places=3, null=True, blank=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "maquinas"
        ordering = ["codigo"]
        verbose_name = "máquina"

    def __str__(self):
        return self.descricao

    @property
    def setor(self):
        return self.familia.setor


class Turno(Base):
    codigo = models.CharField("código", max_length=20, unique=True)
    processo = models.CharField(max_length=20, choices=PROCESSOS)
    setor = models.ForeignKey(Setor, on_delete=models.SET_NULL, null=True, blank=True,
                              help_text="Obsoleto: mantido por compatibilidade; use o processo.")
    hora_inicio = models.TimeField("início", null=True, blank=True)
    hora_fim = models.TimeField("fim", null=True, blank=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "turnos"
        ordering = ["codigo"]

    def __str__(self):
        return self.codigo

    @property
    def horas(self):
        """hora_fim − hora_inicio (+24 h quando passa da meia-noite); None sem horário."""
        if not self.hora_inicio or not self.hora_fim:
            return None
        ini = self.hora_inicio.hour * 60 + self.hora_inicio.minute
        fim = self.hora_fim.hour * 60 + self.hora_fim.minute
        d = fim - ini
        if d <= 0:
            d += 24 * 60
        return d / 60


class Produto(Cadastro):
    class Meta(Cadastro.Meta):
        db_table = "produtos"


class Cor(Cadastro):
    class Meta(Cadastro.Meta):
        db_table = "cores"
        verbose_name_plural = "cores"


class TipoSacola(Cadastro):
    class Meta(Cadastro.Meta):
        db_table = "tipos_sacola"
        ordering = ["created_at"]
        verbose_name = "tipo de sacola"
        verbose_name_plural = "tipos de sacola"


class Medida(Base):
    TIPOS = [("largura", "Largura"), ("comprimento", "Comprimento"), ("espessura", "Espessura")]
    tipo = models.CharField(max_length=20, choices=TIPOS)
    valor = models.DecimalField(max_digits=12, decimal_places=4)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "medidas"
        ordering = ["tipo", "valor"]
        constraints = [models.UniqueConstraint(fields=["tipo", "valor"], name="medida_unica")]

    def __str__(self):
        return f"{self.get_tipo_display()} {self.valor.normalize()}"


class Cliente(Cadastro):
    class Meta(Cadastro.Meta):
        db_table = "clientes"


class OrdemProducao(Base):
    numero = models.CharField("número", max_length=50, unique=True)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name="ordens")
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "ordens_producao"
        ordering = ["numero"]
        verbose_name = "ordem de produção"
        verbose_name_plural = "ordens de produção"

    def __str__(self):
        return self.numero


# ---------------------------------------------------------------- Produção
class Apontamento(Base):
    data = models.DateField(db_index=True)
    turno = models.ForeignKey(Turno, on_delete=models.PROTECT)
    maquina = models.ForeignKey(Maquina, on_delete=models.PROTECT, verbose_name="máquina")
    produto = models.ForeignKey(Produto, on_delete=models.PROTECT, null=True, blank=True)
    cor = models.ForeignKey(Cor, on_delete=models.PROTECT, null=True, blank=True)
    tipo_sacola = models.ForeignKey(TipoSacola, on_delete=models.PROTECT, null=True, blank=True, verbose_name="tipo de sacola")
    largura_mm = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    comprimento_mm = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    espessura_mm = models.DecimalField(max_digits=12, decimal_places=5, null=True, blank=True)
    op = models.CharField("OP", max_length=50, blank=True, null=True)
    ok_kg = models.DecimalField("produzido OK kg", max_digits=14, decimal_places=3, default=0)
    apara_kg = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    alca_kg = models.DecimalField("alça kg", max_digits=14, decimal_places=3, default=0)
    borra_kg = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    qtd_milheiro = models.DecimalField(max_digits=14, decimal_places=3, null=True, blank=True)
    observacao = models.TextField("observação", blank=True, null=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "apontamentos"
        ordering = ["data", "created_at"]

    def __str__(self):
        return f"{self.data:%d/%m/%Y} {self.turno} {self.maquina}"


# ---------------------------------------------------------------- Comercial
class Venda(Base):
    """Faturamento base Omie (aba "Base de Dados")."""
    data = models.DateField(db_index=True)
    cliente = models.CharField(max_length=300, db_index=True)
    produto = models.CharField(max_length=300)
    linha = models.CharField(max_length=100, db_index=True)
    quantidade = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    valor_unitario = models.DecimalField(max_digits=16, decimal_places=4, null=True, blank=True)
    total = models.DecimalField(max_digits=16, decimal_places=2)
    kg = models.DecimalField(max_digits=16, decimal_places=3, null=True, blank=True)
    familia = models.CharField(max_length=200, blank=True, null=True)
    descricao = models.CharField(max_length=300, blank=True, null=True)
    grupo = models.CharField(max_length=200, blank=True, null=True, db_index=True)
    cor = models.CharField(max_length=100, blank=True, null=True, db_index=True)
    produto_simplificado = models.CharField(max_length=300, blank=True, null=True)
    nota_fiscal = models.CharField(max_length=100, blank=True, null=True)
    tipo_documento = models.CharField(max_length=100, blank=True, null=True)
    orcamento = models.CharField(max_length=100, blank=True, null=True)
    bairro = models.CharField(max_length=200, blank=True, null=True)
    cidade = models.CharField(max_length=200, blank=True, null=True, db_index=True)
    estado = models.CharField(max_length=50, blank=True, null=True)
    vendedor = models.CharField(max_length=200, blank=True, null=True, db_index=True)
    cnpj_cpf = models.CharField(max_length=30, blank=True, null=True)
    unidade = models.CharField(max_length=20, blank=True, null=True)
    empresa = _empresa_fk()
    origem = models.CharField(max_length=10, choices=ORIGENS, default="planilha", db_index=True)
    sobreposto = models.BooleanField("substituído pelo Omie", default=False, db_index=True)

    objects = com_filtro(Visiveis)("cliente", "cnpj_cpf")
    todos = models.Manager()

    class Meta:
        db_table = "vendas"
        ordering = ["data"]


class VendaPlasti(Base):
    """Pedidos base Plasti Manaus."""
    data_pedido = models.DateField(db_index=True)
    numero_pedido = models.CharField(max_length=100, blank=True, null=True)
    data_entrega = models.DateField(null=True, blank=True)
    cliente = models.CharField(max_length=300)
    vendedor = models.CharField(max_length=200)
    valor = models.DecimalField(max_digits=16, decimal_places=2)
    forma_pagamento = models.CharField(max_length=100)
    status = models.CharField(max_length=100, blank=True, null=True)

    objects = OcultaClientes("cliente")

    class Meta:
        db_table = "vendas_plasti"
        ordering = ["data_pedido"]
        verbose_name = "pedido Plasti"


class MetaVendedor(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendedor = models.CharField(max_length=200)
    mes = models.DateField("mês", help_text="Use o primeiro dia do mês.")
    meta = models.DecimalField(max_digits=16, decimal_places=2)

    class Meta:
        db_table = "metas_vendedor"
        ordering = ["mes", "vendedor"]
        verbose_name = "meta de vendedor"
        verbose_name_plural = "metas de vendedor"

    def __str__(self):
        return f"{self.vendedor} {self.mes:%m/%Y}"


# ---------------------------------------------------------------- Financeiro
class FluxoCaixa(Base):
    """Entradas e saídas base Omie."""
    fornecedor = models.CharField(max_length=300)
    categoria = models.CharField(max_length=200)
    data_emissao = models.DateField(db_index=True)
    data_pagamento = models.DateField(null=True, blank=True)
    departamento = models.CharField(max_length=200, blank=True, null=True)
    cnpj_cpf = models.CharField(max_length=30, blank=True, null=True)
    grupo = models.CharField(max_length=200, db_index=True)
    forma_pagamento = models.CharField(max_length=100, blank=True, null=True)
    situacao = models.CharField(max_length=100)
    tipo = models.CharField(max_length=100)
    valor_conta = models.DecimalField(max_digits=16, decimal_places=2)
    valor_pago = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    conta_corrente = models.CharField(max_length=200, blank=True, null=True)
    # Campos vindos da API do Omie (vazios nos lançamentos importados de planilha)
    data_vencimento = models.DateField("vencimento", null=True, blank=True, db_index=True)
    data_previsao = models.DateField("previsão", null=True, blank=True)
    numero_documento = models.CharField("documento", max_length=100, blank=True, null=True)
    parcela = models.CharField(max_length=20, blank=True, null=True)
    omie_codigo = models.BigIntegerField("código Omie", null=True, blank=True, db_index=True)
    observacao = models.TextField("observação", blank=True, null=True)
    vendedor = models.CharField(max_length=200, blank=True, null=True, db_index=True)
    empresa = _empresa_fk()
    origem = models.CharField(max_length=10, choices=ORIGENS, default="planilha", db_index=True)
    sobreposto = models.BooleanField("substituído pelo Omie", default=False, db_index=True)

    objects = com_filtro(Visiveis)("fornecedor", "cnpj_cpf")   # recebimentos: o cliente fica em "fornecedor"
    todos = models.Manager()

    class Meta:
        db_table = "fluxo_caixa"
        ordering = ["data_emissao"]
        verbose_name = "lançamento"
        verbose_name_plural = "fluxo de caixa"

    @property
    def receber(self):
        return self.valor_conta > 0

    @property
    def quitado(self):
        return (self.situacao or "").strip() in ("Pago", "Recebido")

    @property
    def saldo_aberto(self):
        return max(abs(self.valor_conta) - abs(self.valor_pago or 0), 0) if not self.quitado else 0

    @property
    def vencimento(self):
        return self.data_vencimento or self.data_previsao or self.data_emissao


class SincronizacaoOmie(models.Model):
    inicio = models.DateTimeField(auto_now_add=True)
    fim = models.DateTimeField(null=True, blank=True)
    de = models.DateField()
    ate = models.DateField()
    status = models.CharField(max_length=20, default="rodando")  # rodando | ok | erro
    mensagem = models.TextField(blank=True)
    usuario = models.CharField(max_length=150, blank=True)

    class Meta:
        db_table = "sincronizacoes_omie"
        ordering = ["-inicio"]
        verbose_name = "sincronização Omie"
        verbose_name_plural = "sincronizações Omie"


class CoberturaOmie(models.Model):
    """Períodos que o Omie já sincronizou com sucesso, por tipo: nesses dias o Omie vale mais que a planilha."""
    tipo = models.CharField(max_length=10, choices=[("vendas", "Faturamento"), ("fluxo", "Entradas e saídas")], db_index=True)
    empresa = _empresa_fk()
    de = models.DateField()
    ate = models.DateField()
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "cobertura_omie"
        ordering = ["-em"]


class AuditoriaOmie(models.Model):
    """O que mudou no Omie entre uma leitura e outra (só cresce; não é apagado pelas telas)."""
    TIPOS = [("novo", "Novo"), ("alterado", "Alterado"), ("excluido", "Excluído/cancelado")]
    detectado_em = models.DateTimeField(auto_now_add=True, db_index=True)
    sincronizacao = models.ForeignKey(SincronizacaoOmie, on_delete=models.SET_NULL, null=True, blank=True, related_name="auditoria")
    entidade = models.CharField(max_length=20, default="titulo")  # titulo | nf
    chave = models.CharField("código Omie", max_length=60, db_index=True)
    tipo = models.CharField(max_length=10, choices=TIPOS, db_index=True)
    natureza = models.CharField(max_length=10, blank=True)  # pagar | receber
    documento = models.CharField(max_length=120, blank=True)
    parte = models.CharField("fornecedor/cliente", max_length=300, blank=True, db_index=True)
    valor = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    campo = models.CharField(max_length=40, blank=True, db_index=True)
    antes = models.TextField(blank=True)
    depois = models.TextField(blank=True)
    sensivel = models.BooleanField(default=False, db_index=True)
    motivo = models.CharField(max_length=200, blank=True)
    usuario_omie = models.CharField(max_length=40, blank=True, db_index=True)
    alterado_no_omie = models.CharField(max_length=30, blank=True)
    empresa = _empresa_fk()

    objects = com_filtro(PorEmpresa)("parte")

    class Meta:
        db_table = "auditoria_omie"
        ordering = ["-detectado_em", "id"]
        verbose_name = "auditoria Omie"
        verbose_name_plural = "auditoria Omie"


class UsuarioOmie(models.Model):
    """Nome de cada usuário do Omie (o Omie só informa o código, ex.: P001333838)."""
    codigo = models.CharField(max_length=40, unique=True)
    nome = models.CharField(max_length=150)

    class Meta:
        db_table = "usuarios_omie"


class SaldoContaOmie(models.Model):
    """Saldo atual de cada conta corrente no Omie (lido junto com a sincronização de hora em hora)."""
    empresa = _empresa_fk()
    codigo = models.BigIntegerField()
    descricao = models.CharField(max_length=200)
    saldo = models.DecimalField(max_digits=16, decimal_places=2)
    fluxo_caixa = models.BooleanField("entra no fluxo de caixa", default=True)
    atualizado_em = models.DateTimeField(auto_now=True)

    objects = PorEmpresa()

    class Meta:
        db_table = "saldo_conta_omie"
        constraints = [models.UniqueConstraint(fields=["empresa", "codigo"], name="saldo_empresa_conta")]
        verbose_name = "saldo de conta (Omie)"
        verbose_name_plural = "saldos de contas (Omie)"


class PerfilUsuario(models.Model):
    """Dados extras do usuário: vendedor ligado (vê só a própria carteira em Problemas para resolver)."""
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil_erp")
    vendedor = models.CharField("vendedor (nome no Omie)", max_length=200, blank=True)

    class Meta:
        db_table = "perfil_usuario"


class DispensaProblema(models.Model):
    """Problema escondido até uma data. Depois dela, se o problema continuar, ele volta."""
    regra = models.CharField(max_length=60, db_index=True)
    volta_em = models.DateField("volta em")
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "dispensa_problema"
        ordering = ["-criado_em"]


class Favorito(models.Model):
    """Tela favoritada pelo usuário: aparece no menu Rotina."""
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="favoritos")
    url = models.CharField(max_length=300)
    titulo = models.CharField(max_length=200)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "favorito"
        ordering = ["criado_em"]
        constraints = [models.UniqueConstraint(fields=["usuario", "url"], name="favorito_unico")]


DIAS_PEDIDO_ATUAL = 30


class PedidosAtuais(models.QuerySet):
    def atuais(self, hoje=None):
        """Pedidos que contam nas telas e nos painéis: previsão (ou inclusão, se não houver previsão) nos últimos 30 dias ou no futuro.
        Os mais antigos só aparecem quando alguém filtra por data ou busca o pedido/cliente."""
        from datetime import date, timedelta
        lim = (hoje or date.today()) - timedelta(days=DIAS_PEDIDO_ATUAL)
        return self.filter(models.Q(data_previsao__gte=lim) | models.Q(data_previsao=None, data_inclusao__gte=lim)
                           | models.Q(data_previsao=None, data_inclusao=None))  # sem data: não dá para saber a idade


class PedidoOmie(models.Model):
    """Pedido de venda do Omie (só leitura; atualizado de hora em hora)."""
    empresa = _empresa_fk()
    codigo = models.BigIntegerField("código Omie", db_index=True)
    numero = models.CharField("número", max_length=40, db_index=True)
    data_previsao = models.DateField("previsão", null=True, blank=True, db_index=True)
    data_inclusao = models.DateField("incluído em", null=True, blank=True, db_index=True)
    data_alteracao = models.DateField("alterado em", null=True, blank=True)
    cliente = models.CharField(max_length=300, db_index=True)
    cnpj_cpf = models.CharField(max_length=30, blank=True)
    vendedor = models.CharField(max_length=200, blank=True, db_index=True)
    etapa = models.CharField(max_length=4, db_index=True)
    situacao = models.CharField("situação", max_length=40, db_index=True)
    faturado = models.BooleanField(default=False)
    cancelado = models.BooleanField(default=False)
    devolvido = models.BooleanField(default=False)
    valor_mercadorias = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    valor_descontos = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    valor_total = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    qtd_itens = models.IntegerField(default=0)
    peso_liquido = models.DecimalField(max_digits=14, decimal_places=3, default=0)
    parcelas = models.CharField(max_length=300, blank=True)
    observacao = models.TextField(blank=True)
    sincronizado_em = models.DateTimeField(auto_now=True)


    objects = com_filtro(PorEmpresa.from_queryset(PedidosAtuais))("cliente", "cnpj_cpf")

    class Meta:
        db_table = "pedido_omie"
        constraints = [models.UniqueConstraint(fields=["empresa", "codigo"], name="pedido_empresa_codigo")]
        ordering = ["-data_previsao", "-numero"]
        verbose_name = "pedido (Omie)"
        verbose_name_plural = "pedidos (Omie)"


class PedidoItemOmie(models.Model):
    pedido = models.ForeignKey(PedidoOmie, on_delete=models.CASCADE, related_name="itens")
    codigo_produto = models.CharField(max_length=60, blank=True)
    descricao = models.CharField(max_length=300)
    unidade = models.CharField(max_length=10, blank=True)
    quantidade = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    valor_unitario = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    valor_desconto = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    valor_total = models.DecimalField(max_digits=16, decimal_places=2, default=0)

    class Meta:
        db_table = "pedido_item_omie"


class ProdutoOmie(models.Model):
    """Cadastro de produtos do Omie (só leitura; atualizado de hora em hora)."""
    empresa = _empresa_fk()
    codigo_produto = models.BigIntegerField("código Omie", db_index=True)
    codigo = models.CharField("código", max_length=60, db_index=True)
    descricao = models.CharField("descrição", max_length=300)
    familia = models.CharField("família", max_length=120, blank=True, db_index=True)
    unidade = models.CharField(max_length=10, blank=True)
    tipo_item = models.CharField("tipo", max_length=40, blank=True)
    ncm = models.CharField(max_length=20, blank=True)
    ean = models.CharField(max_length=30, blank=True)
    peso_liquido = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    peso_bruto = models.DecimalField(max_digits=14, decimal_places=4, default=0)
    estoque_minimo = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    preco = models.DecimalField("preço de venda", max_digits=16, decimal_places=4, default=0)
    inativo = models.BooleanField(default=False)
    alterado_em = models.DateField(null=True, blank=True)
    sincronizado_em = models.DateTimeField(auto_now=True)

    objects = PorEmpresa()

    class Meta:
        db_table = "produto_omie"
        constraints = [models.UniqueConstraint(fields=["empresa", "codigo_produto"], name="produto_empresa_codigo")]
        ordering = ["descricao"]


class EstoqueOmie(models.Model):
    """Posição de estoque por produto e local, como o Omie mostra hoje."""
    empresa = _empresa_fk()
    local = models.CharField(max_length=80, db_index=True)
    local_codigo = models.CharField(max_length=10, blank=True)
    codigo_produto = models.BigIntegerField(db_index=True)
    codigo = models.CharField(max_length=60, db_index=True)
    descricao = models.CharField(max_length=300)
    saldo = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    fisico = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    reservado = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    pendente = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    minimo = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    custo_medio = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    preco = models.DecimalField(max_digits=16, decimal_places=4, default=0)
    valor = models.DecimalField("valor em estoque", max_digits=18, decimal_places=2, default=0)
    sincronizado_em = models.DateTimeField(auto_now=True)

    objects = PorEmpresa()

    class Meta:
        db_table = "estoque_omie"
        ordering = ["local", "descricao"]
        constraints = [models.UniqueConstraint(fields=["empresa", "local", "codigo_produto"], name="estoque_empresa_local_produto")]


class MovEstoqueOmie(models.Model):
    """Movimentação de estoque do Omie (entradas e saídas)."""
    empresa = _empresa_fk()
    id_mov = models.BigIntegerField(db_index=True)
    data = models.DateField(db_index=True)
    local = models.CharField(max_length=80, blank=True, db_index=True)
    codigo_produto = models.BigIntegerField(db_index=True)
    descricao = models.CharField(max_length=300)
    tipo = models.CharField(max_length=10)  # entrada / saida
    origem = models.CharField(max_length=10, blank=True, db_index=True)
    origem_desc = models.CharField("origem", max_length=120, blank=True)
    documento = models.CharField(max_length=60, blank=True)
    pedido = models.CharField(max_length=120, blank=True)
    quantidade = models.DecimalField(max_digits=16, decimal_places=4, default=0)  # negativa nas saídas
    saldo = models.DecimalField("saldo depois", max_digits=16, decimal_places=4, default=0)
    custo_medio = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    cancelado = models.BooleanField(default=False)
    devolucao = models.BooleanField(default=False)

    objects = PorEmpresa()

    class Meta:
        db_table = "mov_estoque_omie"
        ordering = ["-data", "-id_mov"]
        constraints = [models.UniqueConstraint(fields=["empresa", "id_mov"], name="mov_empresa_id")]


# ===================================================================== Conciliação bancária (OFX) e DDA
class ExtratoArquivo(models.Model):
    """Cada OFX importado: banco, conta, período e a conferência da leitura (saldo do banco fechou ou não)."""
    banco = models.CharField(max_length=20)
    conta = models.CharField(max_length=40)
    nome = models.CharField("arquivo", max_length=150)
    de = models.DateField()
    ate = models.DateField()
    linhas = models.IntegerField(default=0)
    conferencia = models.CharField(max_length=300, blank=True)
    importado_em = models.DateTimeField(auto_now_add=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        db_table = "extrato_arquivos"
        ordering = ["-importado_em"]


class ExtratoLinha(models.Model):
    """Uma linha do extrato. `chave` = data|valor|histórico|ordem entre iguais: reimportar não perde o que foi conferido à mão."""
    banco = models.CharField(max_length=20, db_index=True)
    conta = models.CharField(max_length=40, db_index=True)
    data = models.DateField(db_index=True)
    valor = models.DecimalField(max_digits=16, decimal_places=2)
    memo = models.CharField("histórico", max_length=300, blank=True)
    fitid = models.CharField(max_length=80, blank=True)
    chave = models.CharField(max_length=140)
    tipo = models.CharField(max_length=20)
    conferido = models.BooleanField(default=False)
    obs = models.CharField("observação", max_length=300, blank=True)
    conferido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    conferido_em = models.DateTimeField(null=True, blank=True)
    importado_em = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "extrato_linhas"
        ordering = ["data", "id"]
        constraints = [models.UniqueConstraint(fields=["conta", "chave"], name="extrato_conta_chave")]


class DdaImportacao(models.Model):
    quando = models.DateTimeField(auto_now_add=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    arquivo = models.CharField(max_length=150, blank=True)
    conta = models.CharField(max_length=60, blank=True)
    empresa_cnpj = models.CharField(max_length=20, blank=True)
    n = models.IntegerField(default=0)
    novos = models.IntegerField(default=0)
    de = models.DateField(null=True)
    ate = models.DateField(null=True)

    class Meta:
        db_table = "dda_importacoes"
        ordering = ["-quando"]


class DdaBoleto(models.Model):
    """Boleto do DDA (um por código de barras). Importar de novo atualiza; `ultimo` = importação mais recente que o trouxe."""
    barras = models.CharField(max_length=60, unique=True)
    pagador = models.CharField(max_length=120, blank=True)
    beneficiario = models.CharField("beneficiário", max_length=120, blank=True)
    cnpj = models.CharField(max_length=20, blank=True, db_index=True)
    venc = models.DateField("vencimento", db_index=True)
    doc = models.CharField("documento", max_length=40, blank=True)
    valor = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    valor_pagar = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    tipo = models.CharField(max_length=60, blank=True)
    banco = models.CharField(max_length=10, blank=True)
    obs = models.CharField(max_length=300, blank=True)
    conta = models.CharField(max_length=60, blank=True)
    proprio = models.BooleanField("boleto da própria empresa", default=False)
    primeiro = models.ForeignKey(DdaImportacao, on_delete=models.SET_NULL, null=True, related_name="+")
    ultimo = models.ForeignKey(DdaImportacao, on_delete=models.SET_NULL, null=True, related_name="+")
    conferido_em = models.DateTimeField(null=True, blank=True)
    conferido_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    conferido_obs = models.CharField(max_length=300, blank=True)
    nn_motivo = models.CharField("não é nosso: motivo", max_length=30, blank=True)
    nn_obs = models.CharField(max_length=300, blank=True)
    nn_em = models.DateTimeField(null=True, blank=True)
    nn_por = models.CharField(max_length=150, blank=True)

    class Meta:
        db_table = "dda_boletos"
        ordering = ["venc"]


class DdaNaoNosso(models.Model):
    """Regra: os boletos deste CNPJ entram marcados como "não é nosso"."""
    cnpj = models.CharField(max_length=20, unique=True)
    motivo = models.CharField(max_length=30)
    obs = models.CharField(max_length=300, blank=True)
    por = models.CharField(max_length=150, blank=True)
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "dda_nao_nosso"


# ===================================================================== Custo operacional
CLASSES_CUSTO = [("fabrica", "Fábrica"), ("despesas", "Despesas da empresa"), ("materia_prima", "Matéria-prima e embalagem"),
                 ("fora", "Fora do custo")]


class CustoClasse(models.Model):
    """Como cada categoria do Omie entra no custo operacional (conferido pelo financeiro uma vez)."""
    categoria = models.CharField(max_length=200, unique=True)
    classe = models.CharField(max_length=20, choices=CLASSES_CUSTO)
    pct_fabrica = models.DecimalField("% da fábrica", max_digits=5, decimal_places=2, default=100,
                                      help_text="Para conta dividida (ex.: folha): a parte que é da fábrica; o resto vai para despesas.")
    atualizado_em = models.DateTimeField(auto_now=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        db_table = "custo_classes"
        ordering = ["categoria"]


class CustoConfig(models.Model):
    """Parâmetros do custo operacional (uma linha só)."""
    margem = models.DecimalField("margem alvo %", max_digits=5, decimal_places=2, default=20)
    depreciacao = models.DecimalField("depreciação por mês (R$)", max_digits=14, decimal_places=2, default=0)
    provisao = models.DecimalField("provisão de 13º e férias por mês (R$)", max_digits=14, decimal_places=2, default=0)
    meses_media = models.PositiveSmallIntegerField("meses na média", default=3)
    impostos_venda = models.DecimalField("impostos sobre a venda % (padrão do orçamento)", max_digits=5, decimal_places=2, default=0)
    base_kg = models.CharField("kg de referência", max_length=20, default="extrusao",
                               choices=[("extrusao", "Kg OK da extrusão"), ("todos", "Kg OK de todos os setores")])
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "custo_config"

    @classmethod
    def atual(cls):
        return cls.objects.first() or cls.objects.create()


# ===================================================================== Orçamentos e pedidos de venda (só no ERP)
SIT_ORC = [("aberto", "Aberto"), ("enviado", "Enviado ao cliente"), ("aprovado", "Aprovado"), ("perdido", "Perdido"), ("cancelado", "Cancelado")]
SIT_PED = [("aberto", "Aberto"), ("producao", "Em produção"), ("faturado", "Faturado"), ("entregue", "Entregue"), ("cancelado", "Cancelado")]
UNIDADES = [("kg", "kg"), ("mil", "milheiro"), ("un", "unidade"), ("cx", "caixa"), ("fd", "fardo"), ("rl", "rolo")]


class Orcamento(models.Model):
    numero = models.PositiveIntegerField("número", unique=True)
    data = models.DateField(default=date.today)
    validade = models.DateField(null=True, blank=True)
    cliente = models.CharField(max_length=300, db_index=True)
    cnpj_cpf = models.CharField("CNPJ/CPF", max_length=30, blank=True)
    contato = models.CharField(max_length=120, blank=True)
    telefone = models.CharField(max_length=40, blank=True)
    email = models.CharField("e-mail", max_length=200, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    vendedor = models.CharField(max_length=200, blank=True, db_index=True)
    condicao_pagamento = models.CharField("condição de pagamento", max_length=120, blank=True)
    prazo_entrega = models.CharField("prazo de entrega", max_length=120, blank=True)
    frete = models.CharField(max_length=10, blank=True, choices=[("CIF", "CIF (por nossa conta)"), ("FOB", "FOB (por conta do cliente)")])
    observacao = models.TextField("observação", blank=True)
    situacao = models.CharField("situação", max_length=12, choices=SIT_ORC, default="aberto", db_index=True)
    motivo_perda = models.CharField("motivo da perda", max_length=200, blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)
    decidido_em = models.DateTimeField(null=True, blank=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    objects = OcultaClientes("cliente", "cnpj_cpf")

    class Meta:
        db_table = "orcamentos"
        ordering = ["-numero"]

    @property
    def total(self):
        return sum((i.total for i in self.itens.all()), Decimal(0))

    @property
    def kg(self):
        return sum((i.kg or Decimal(0) for i in self.itens.all()), Decimal(0))


class OrcamentoItem(models.Model):
    orcamento = models.ForeignKey(Orcamento, on_delete=models.CASCADE, related_name="itens")
    ordem = models.PositiveSmallIntegerField(default=0)
    produto = models.CharField(max_length=300)
    unidade = models.CharField(max_length=4, choices=UNIDADES, default="kg")
    quantidade = models.DecimalField(max_digits=14, decimal_places=3)
    kg_unidade = models.DecimalField("kg por unidade", max_digits=12, decimal_places=4, null=True, blank=True)
    preco = models.DecimalField("preço unitário", max_digits=14, decimal_places=4)
    preco_sugerido = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    origem_sugerido = models.CharField(max_length=80, blank=True)
    custo_unit = models.DecimalField("custo unitário", max_digits=14, decimal_places=4, null=True, blank=True)
    impostos_pct = models.DecimalField("impostos %", max_digits=5, decimal_places=2, default=0)

    class Meta:
        db_table = "orcamento_itens"
        ordering = ["ordem", "id"]

    @property
    def total(self):
        return (self.quantidade or 0) * (self.preco or 0)

    @property
    def kg(self):
        if self.unidade == "kg":
            return self.quantidade
        return (self.quantidade * self.kg_unidade) if self.kg_unidade else None

    @property
    def margem(self):
        """(preço sem impostos − custo) ÷ preço."""
        if not self.preco or self.custo_unit is None:
            return None
        liquido = self.preco * (1 - (self.impostos_pct or Decimal(0)) / 100)
        return (liquido - self.custo_unit) / self.preco


class PedidoVenda(models.Model):
    numero = models.PositiveIntegerField("número", unique=True)
    orcamento = models.OneToOneField(Orcamento, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedido")
    data = models.DateField(default=date.today)
    previsao_entrega = models.DateField("previsão de entrega", null=True, blank=True)
    cliente = models.CharField(max_length=300, db_index=True)
    cnpj_cpf = models.CharField("CNPJ/CPF", max_length=30, blank=True)
    contato = models.CharField(max_length=120, blank=True)
    telefone = models.CharField(max_length=40, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    vendedor = models.CharField(max_length=200, blank=True, db_index=True)
    condicao_pagamento = models.CharField("condição de pagamento", max_length=120, blank=True)
    frete = models.CharField(max_length=10, blank=True)
    observacao = models.TextField("observação", blank=True)
    situacao = models.CharField("situação", max_length=12, choices=SIT_PED, default="aberto", db_index=True)
    nota_fiscal = models.CharField("nota fiscal", max_length=40, blank=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    criado_em = models.DateTimeField(auto_now_add=True)
    alterado_em = models.DateTimeField(auto_now=True)

    objects = OcultaClientes("cliente", "cnpj_cpf")

    class Meta:
        db_table = "pedidos_venda"
        ordering = ["-numero"]

    @property
    def total(self):
        return sum((i.total for i in self.itens.all()), Decimal(0))


class PedidoVendaItem(models.Model):
    pedido = models.ForeignKey(PedidoVenda, on_delete=models.CASCADE, related_name="itens")
    ordem = models.PositiveSmallIntegerField(default=0)
    produto = models.CharField(max_length=300)
    unidade = models.CharField(max_length=4, choices=UNIDADES, default="kg")
    quantidade = models.DecimalField(max_digits=14, decimal_places=3)
    kg_unidade = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    preco = models.DecimalField("preço unitário", max_digits=14, decimal_places=4)

    class Meta:
        db_table = "pedido_venda_itens"
        ordering = ["ordem", "id"]

    @property
    def total(self):
        return (self.quantidade or 0) * (self.preco or 0)


class HistoricoVenda(models.Model):
    """O que aconteceu com cada orçamento ou pedido (quem, quando, o quê)."""
    orcamento = models.ForeignKey(Orcamento, on_delete=models.CASCADE, null=True, blank=True, related_name="historico")
    pedido = models.ForeignKey(PedidoVenda, on_delete=models.CASCADE, null=True, blank=True, related_name="historico")
    quando = models.DateTimeField(auto_now_add=True)
    quem = models.CharField(max_length=150, blank=True)
    texto = models.CharField(max_length=300)

    class Meta:
        db_table = "historico_vendas"
        ordering = ["-quando"]


# ===================================================================== Compras e almoxarifado (só no ERP)
CAT_ITEM = [("pecas", "Peças e manutenção"), ("epi", "EPI"), ("limpeza", "Limpeza"), ("escritorio", "Escritório"), ("informatica", "Informática"),
            ("ferramentas", "Ferramentas"), ("embalagem", "Embalagem"), ("insumo", "Insumo da produção"), ("outros", "Outros")]
SIT_SOL = [("aberta", "Aberta"), ("cotacao", "Em cotação"), ("comprada", "Comprada"), ("retirada", "Separada no almoxarifado"),
           ("entregue", "Entregue"), ("confirmada", "Recebida por quem pediu"), ("cancelada", "Cancelada")]
SIT_COT = [("aberta", "Aberta"), ("aprovacao", "Esperando aprovação"), ("aprovada", "Aprovada"), ("devolvida", "Devolvida"), ("cancelada", "Cancelada")]
SIT_PC = [("aprovado", "Aprovado"), ("enviado", "Enviado ao fornecedor"), ("parcial", "Recebido em parte"), ("recebido", "Recebido"),
          ("cancelado", "Cancelado")]
TIPO_MOV = [("entrada", "Entrada"), ("saida", "Saída"), ("devolucao", "Devolução"), ("ajuste", "Ajuste de inventário")]


class Fornecedor(models.Model):
    nome = models.CharField(max_length=200)
    cnpj = models.CharField("CNPJ/CPF", max_length=30, blank=True, db_index=True)
    contato = models.CharField(max_length=120, blank=True)
    telefone = models.CharField(max_length=40, blank=True)
    email = models.CharField("e-mail", max_length=200, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    categorias = models.CharField("o que fornece", max_length=200, blank=True)
    observacao = models.TextField("observação", blank=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "fornecedores"
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class ItemEstoque(models.Model):
    """Item de uso e consumo controlado pelo almoxarifado (peças, EPI, limpeza...)."""
    codigo = models.CharField("código", max_length=40, blank=True)
    descricao = models.CharField("descrição", max_length=200)
    unidade = models.CharField(max_length=10, default="un")
    categoria = models.CharField(max_length=20, choices=CAT_ITEM, default="outros")
    estoque_minimo = models.DecimalField("estoque mínimo", max_digits=12, decimal_places=3, default=0)
    local = models.CharField("onde fica guardado", max_length=120, blank=True)
    codigo_fabricante = models.CharField("código do fabricante", max_length=80, blank=True)
    retirada_direta = models.BooleanField("sai direto do estoque", default=False,
                                          help_text="Com saldo, a solicitação vai direto para o almoxarifado separar, sem passar pelo comprador.")
    maquinas = models.ManyToManyField(Maquina, blank=True, verbose_name="serve nas máquinas")
    custo_medio = models.DecimalField("custo médio", max_digits=14, decimal_places=4, default=0)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "almox_itens"
        ordering = ["descricao"]

    def __str__(self):
        return self.descricao


class Solicitacao(models.Model):
    numero = models.PositiveIntegerField("número", unique=True)
    solicitante = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    setor = models.CharField(max_length=80, blank=True)
    data = models.DateField(auto_now_add=True)
    necessidade = models.DateField("precisa até", null=True, blank=True)
    justificativa = models.TextField(blank=True)
    situacao = models.CharField("situação", max_length=12, choices=SIT_SOL, default="aberta", db_index=True)
    entregue_em = models.DateTimeField(null=True, blank=True)
    confirmada_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "compras_solicitacoes"
        ordering = ["-numero"]


class SolicitacaoItem(models.Model):
    solicitacao = models.ForeignKey(Solicitacao, on_delete=models.CASCADE, related_name="itens")
    item = models.ForeignKey(ItemEstoque, on_delete=models.SET_NULL, null=True, blank=True)
    descricao = models.CharField("descrição", max_length=200)
    unidade = models.CharField(max_length=10, default="un")
    quantidade = models.DecimalField(max_digits=12, decimal_places=3)
    servico = models.BooleanField("é serviço", default=False)

    class Meta:
        db_table = "compras_solicitacao_itens"


class Cotacao(models.Model):
    numero = models.PositiveIntegerField("número", unique=True)
    titulo = models.CharField("título", max_length=200, blank=True)
    data = models.DateField(auto_now_add=True)
    situacao = models.CharField("situação", max_length=12, choices=SIT_COT, default="aberta", db_index=True)
    criada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    fornecedores = models.ManyToManyField(Fornecedor, blank=True, related_name="cotacoes")
    obs_aprovacao = models.CharField("observação da aprovação", max_length=300, blank=True)
    aprovada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    aprovada_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "compras_cotacoes"
        ordering = ["-numero"]


class CotacaoItem(models.Model):
    cotacao = models.ForeignKey(Cotacao, on_delete=models.CASCADE, related_name="itens")
    item = models.ForeignKey(ItemEstoque, on_delete=models.SET_NULL, null=True, blank=True)
    solicitacao_item = models.ForeignKey(SolicitacaoItem, on_delete=models.SET_NULL, null=True, blank=True)
    descricao = models.CharField("descrição", max_length=200)
    unidade = models.CharField(max_length=10, default="un")
    quantidade = models.DecimalField(max_digits=12, decimal_places=3)
    escolhido = models.ForeignKey(Fornecedor, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "compras_cotacao_itens"
        ordering = ["id"]


class CotacaoPreco(models.Model):
    item = models.ForeignKey(CotacaoItem, on_delete=models.CASCADE, related_name="precos")
    fornecedor = models.ForeignKey(Fornecedor, on_delete=models.CASCADE)
    preco = models.DecimalField("preço unitário", max_digits=14, decimal_places=4)
    prazo_dias = models.PositiveIntegerField("prazo (dias)", null=True, blank=True)
    condicao = models.CharField("condição de pagamento", max_length=120, blank=True)
    origem = models.CharField(max_length=20, default="digitado")

    class Meta:
        db_table = "compras_cotacao_precos"
        constraints = [models.UniqueConstraint(fields=["item", "fornecedor"], name="cot_item_fornecedor")]


class CotacaoLeitura(models.Model):
    """Resposta do fornecedor (PDF, foto ou planilha) lida pela IA, para conferir antes de gravar os preços."""
    cotacao = models.ForeignKey(Cotacao, on_delete=models.CASCADE, related_name="leituras")
    fornecedor = models.ForeignKey(Fornecedor, on_delete=models.CASCADE)
    arquivo = models.CharField(max_length=200)
    status = models.CharField(max_length=12, default="lendo")  # lendo | lido | erro | importado
    resultado = models.JSONField(default=dict, blank=True)
    erro = models.CharField(max_length=300, blank=True)
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "compras_cotacao_leituras"
        ordering = ["-em"]


class PedidoCompra(models.Model):
    numero = models.PositiveIntegerField("número", unique=True)
    fornecedor = models.ForeignKey(Fornecedor, on_delete=models.PROTECT)
    cotacao = models.ForeignKey(Cotacao, on_delete=models.SET_NULL, null=True, blank=True, related_name="pedidos")
    data = models.DateField(auto_now_add=True)
    previsao = models.DateField("previsão de entrega", null=True, blank=True)
    condicao = models.CharField("condição de pagamento", max_length=120, blank=True)
    observacao = models.TextField("observação", blank=True)
    situacao = models.CharField("situação", max_length=12, choices=SIT_PC, default="aprovado", db_index=True)
    aprovado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    enviado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "compras_pedidos"
        ordering = ["-numero"]

    @property
    def total(self):
        return sum((i.total for i in self.itens.all()), Decimal(0))


class PedidoCompraItem(models.Model):
    pedido = models.ForeignKey(PedidoCompra, on_delete=models.CASCADE, related_name="itens")
    cotacao_item = models.ForeignKey(CotacaoItem, on_delete=models.SET_NULL, null=True, blank=True)
    item = models.ForeignKey(ItemEstoque, on_delete=models.SET_NULL, null=True, blank=True)
    descricao = models.CharField("descrição", max_length=200)
    unidade = models.CharField(max_length=10, default="un")
    quantidade = models.DecimalField(max_digits=12, decimal_places=3)
    preco = models.DecimalField("preço unitário", max_digits=14, decimal_places=4)
    recebido = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        db_table = "compras_pedido_itens"
        ordering = ["id"]

    @property
    def total(self):
        return self.quantidade * self.preco


class MovimentoAlmox(models.Model):
    item = models.ForeignKey(ItemEstoque, on_delete=models.PROTECT, related_name="movimentos")
    tipo = models.CharField(max_length=10, choices=TIPO_MOV)
    quantidade = models.DecimalField(max_digits=12, decimal_places=3, help_text="Positiva entra, negativa sai.")
    custo_unit = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    data = models.DateField(default=date.today, db_index=True)
    pessoa = models.CharField("quem pegou / entregou", max_length=120, blank=True)
    setor = models.CharField(max_length=80, blank=True)
    maquina = models.ForeignKey(Maquina, on_delete=models.SET_NULL, null=True, blank=True)
    solicitacao = models.ForeignKey(Solicitacao, on_delete=models.SET_NULL, null=True, blank=True)
    pedido = models.ForeignKey(PedidoCompra, on_delete=models.SET_NULL, null=True, blank=True)
    nota_fiscal = models.CharField(max_length=40, blank=True)
    motivo = models.CharField(max_length=200, blank=True)
    sem_pedido = models.BooleanField(default=False)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "almox_movimentos"
        ordering = ["-em"]


class ReservaAlmox(models.Model):
    """O que chegou (ou já estava no estoque) para uma solicitação fica separado para quem pediu até a entrega."""
    item = models.ForeignKey(ItemEstoque, on_delete=models.CASCADE, related_name="reservas")
    solicitacao = models.ForeignKey(Solicitacao, on_delete=models.CASCADE, related_name="reservas")
    quantidade = models.DecimalField(max_digits=12, decimal_places=3)
    aberta = models.BooleanField(default=True, db_index=True)
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "almox_reservas"


# ===================================================================== WhatsApp de vendas
class WaSessao(models.Model):
    """Celular do vendedor conectado pelo QR code (serviço plastimanaus-whats)."""
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wa_sessao")
    status = models.CharField(max_length=20, default="desconectado")
    fone = models.CharField(max_length=20, blank=True)
    nome = models.CharField(max_length=120, blank=True)
    motivo = models.CharField(max_length=200, blank=True)
    atualizado = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "wa_sessoes"

    @property
    def chave(self):
        return f"u{self.usuario_id}"


class WaConversa(models.Model):
    dono = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wa_conversas")
    jid = models.CharField(max_length=80)
    fone = models.CharField(max_length=20, blank=True, db_index=True)
    nome = models.CharField("nome no WhatsApp", max_length=120, blank=True)
    cliente = models.CharField(max_length=300, blank=True, db_index=True)
    ultima_em = models.DateTimeField(null=True, db_index=True)
    ultima_texto = models.CharField(max_length=200, blank=True)
    espera_desde = models.DateTimeField("cliente esperando desde", null=True, blank=True)
    nao_lidas = models.PositiveIntegerField(default=0)
    arquivada = models.BooleanField(default=False)
    sem_campanha = models.BooleanField("não quer receber campanhas", default=False)

    objects = OcultaClientes("cliente")

    class Meta:
        db_table = "wa_conversas"
        ordering = ["-ultima_em"]
        constraints = [models.UniqueConstraint(fields=["dono", "jid"], name="wa_conversa_dono_jid")]

    @property
    def titulo(self):
        return self.cliente or self.nome or self.fone or self.jid.split("@")[0]


class WaMensagem(models.Model):
    conversa = models.ForeignKey(WaConversa, on_delete=models.CASCADE, related_name="mensagens")
    msg_id = models.CharField(max_length=80)
    from_me = models.BooleanField(default=False)
    tipo = models.CharField(max_length=20, default="texto")
    texto = models.TextField(blank=True)
    em = models.DateTimeField(db_index=True)
    origem = models.CharField(max_length=20, blank=True)  # '' celular | sistema | campanha | orcamento
    tempo_resposta_min = models.PositiveIntegerField(null=True, blank=True)  # na 1ª resposta depois de o cliente esperar

    class Meta:
        db_table = "wa_mensagens"
        ordering = ["em", "id"]
        constraints = [models.UniqueConstraint(fields=["conversa", "msg_id"], name="wa_msg_unica")]


class WaConfig(models.Model):
    hora_ini = models.TimeField("início do expediente", default="07:30")
    hora_fim = models.TimeField("fim do expediente", default="17:30")
    sabado = models.BooleanField("atende no sábado", default=False)
    parada_min = models.PositiveIntegerField("conversa parada depois de (minutos de expediente)", default=30)
    campanha_por_dia = models.PositiveIntegerField("campanha: máximo por celular por dia", default=40)
    campanha_intervalo = models.PositiveIntegerField("campanha: segundos entre mensagens", default=45)
    resumo_ligado = models.BooleanField("mandar o resumo do dia pela Z-API", default=False)
    resumo_hora = models.TimeField("hora do resumo", default="18:00")
    criticos_ligado = models.BooleanField("avisar problemas críticos novos pela Z-API", default=False)
    resumo_enviado = models.DateField(null=True, blank=True)
    criticos_avisados = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "wa_config"

    @classmethod
    def atual(cls):
        return cls.objects.first() or cls.objects.create()


class WaDestinatario(models.Model):
    """Quem recebe os avisos do sistema pelo número da Z-API."""
    nome = models.CharField(max_length=120)
    fone = models.CharField(max_length=20)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    resumo = models.BooleanField("resumo do dia", default=True)
    criticos = models.BooleanField("problemas críticos", default=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "wa_destinatarios"
        ordering = ["nome"]


class WaAviso(models.Model):
    destino = models.CharField(max_length=20)
    nome = models.CharField(max_length=120, blank=True)
    tipo = models.CharField(max_length=20)  # resumo | critico | teste
    texto = models.TextField()
    ok = models.BooleanField(default=False)
    erro = models.CharField(max_length=300, blank=True)
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "wa_avisos"
        ordering = ["-em"]


class WaCampanha(models.Model):
    nome = models.CharField(max_length=120)
    texto = models.TextField(help_text="Use {nome} para o nome do cliente.")
    dono = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+", help_text="Sai pelo celular deste vendedor.")
    filtro = models.CharField(max_length=200, blank=True)
    situacao = models.CharField(max_length=12, default="rascunho")  # rascunho | enviando | pausada | concluida
    criada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    criada_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "wa_campanhas"
        ordering = ["-criada_em"]


class WaCampanhaEnvio(models.Model):
    campanha = models.ForeignKey(WaCampanha, on_delete=models.CASCADE, related_name="envios")
    conversa = models.ForeignKey(WaConversa, on_delete=models.CASCADE)
    status = models.CharField(max_length=10, default="fila")  # fila | enviado | erro | pulado
    erro = models.CharField(max_length=200, blank=True)
    enviado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "wa_campanha_envios"
        constraints = [models.UniqueConstraint(fields=["campanha", "conversa"], name="wa_camp_conversa")]


# ===================================================================== Frota
TIPO_VEIC = [("caminhao", "Caminhão"), ("van", "Van / utilitário"), ("carro", "Carro"), ("moto", "Moto")]
TIPO_DOC = [("licenciamento", "Licenciamento (CRLV)"), ("ipva", "IPVA"), ("seguro", "Seguro"), ("tacografo", "Tacógrafo"), ("antt", "ANTT / RNTRC"),
            ("vistoria", "Vistoria"), ("outro", "Outro")]
SIT_CARGA = [("montando", "Montando"), ("rota", "Em rota"), ("finalizada", "Finalizada"), ("cancelada", "Cancelada")]


class Motorista(models.Model):
    nome = models.CharField(max_length=120)
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="motorista",
                                   help_text="Login que ele usa no app do motorista.")
    telefone = models.CharField(max_length=40, blank=True)
    cnh_categoria = models.CharField("categoria da CNH", max_length=5, blank=True)
    cnh_validade = models.DateField("validade da CNH", null=True, blank=True)
    rastrear = models.BooleanField("localização ligada", default=True)
    intervalo = models.PositiveIntegerField("enviar a localização a cada (segundos)", default=120)
    token = models.CharField(max_length=64, blank=True, db_index=True)
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "frota_motoristas"
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class Veiculo(models.Model):
    placa = models.CharField(max_length=10, unique=True)
    modelo = models.CharField(max_length=120, blank=True)
    tipo = models.CharField(max_length=10, choices=TIPO_VEIC, default="caminhao")
    ano = models.PositiveIntegerField(null=True, blank=True)
    renavam = models.CharField(max_length=20, blank=True)
    capacidade_kg = models.DecimalField("capacidade (kg)", max_digits=10, decimal_places=0, null=True, blank=True)
    km_atual = models.PositiveIntegerField("km atual", default=0)
    motorista = models.ForeignKey(Motorista, on_delete=models.SET_NULL, null=True, blank=True, related_name="veiculos", verbose_name="motorista de sempre")
    ativo = models.BooleanField(default=True)

    class Meta:
        db_table = "frota_veiculos"
        ordering = ["placa"]

    def __str__(self):
        return f"{self.placa} {self.modelo}".strip()

    def subir_km(self, km):
        if km and km > self.km_atual:
            self.km_atual = km
            self.save(update_fields=["km_atual"])


class DocumentoVeiculo(models.Model):
    veiculo = models.ForeignKey(Veiculo, on_delete=models.CASCADE, related_name="documentos")
    tipo = models.CharField(max_length=15, choices=TIPO_DOC)
    descricao = models.CharField("descrição", max_length=120, blank=True)
    vencimento = models.DateField(db_index=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    pago_em = models.DateField(null=True, blank=True)
    renovado = models.BooleanField(default=False, help_text="Marcado quando um documento novo do mesmo tipo substitui este.")

    class Meta:
        db_table = "frota_documentos"
        ordering = ["vencimento"]


class PlanoManutencao(models.Model):
    veiculo = models.ForeignKey(Veiculo, on_delete=models.CASCADE, related_name="planos")
    servico = models.CharField("serviço", max_length=120)
    cada_km = models.PositiveIntegerField("a cada (km)", null=True, blank=True)
    cada_dias = models.PositiveIntegerField("a cada (dias)", null=True, blank=True)
    ultimo_km = models.PositiveIntegerField(null=True, blank=True)
    ultima_data = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "frota_planos"
        ordering = ["veiculo", "servico"]

    def situacao(self, hoje=None):
        """(vencido?, texto do que falta)"""
        hoje = hoje or date.today()
        partes, vencido = [], False
        if self.cada_km:
            falta = (self.ultimo_km or 0) + self.cada_km - self.veiculo.km_atual
            vencido |= falta <= 0
            partes.append(f"{'passou ' + str(-falta) if falta <= 0 else 'faltam ' + str(falta)} km")
        if self.cada_dias:
            base = self.ultima_data or hoje
            falta = (base + timedelta(days=self.cada_dias) - hoje).days
            vencido |= falta <= 0 and bool(self.ultima_data)
            partes.append(f"{'passou ' + str(-falta) if falta <= 0 else 'faltam ' + str(falta)} dias")
        return vencido, " · ".join(partes)


class Manutencao(models.Model):
    veiculo = models.ForeignKey(Veiculo, on_delete=models.CASCADE, related_name="manutencoes")
    plano = models.ForeignKey(PlanoManutencao, on_delete=models.SET_NULL, null=True, blank=True)
    data = models.DateField(default=date.today, db_index=True)
    km = models.PositiveIntegerField(null=True, blank=True)
    tipo = models.CharField(max_length=10, choices=[("preventiva", "Preventiva"), ("corretiva", "Corretiva")], default="corretiva")
    servico = models.CharField("serviço", max_length=200)
    oficina = models.CharField(max_length=120, blank=True)
    valor = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "frota_manutencoes"
        ordering = ["-data", "-id"]


class Abastecimento(models.Model):
    veiculo = models.ForeignKey(Veiculo, on_delete=models.CASCADE, related_name="abastecimentos")
    motorista = models.ForeignKey(Motorista, on_delete=models.SET_NULL, null=True, blank=True)
    data = models.DateField(default=date.today, db_index=True)
    km = models.PositiveIntegerField()
    litros = models.DecimalField(max_digits=8, decimal_places=2)
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    posto = models.CharField(max_length=120, blank=True)
    tanque_cheio = models.BooleanField(default=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "frota_abastecimentos"
        ordering = ["-data", "-km"]


class Carga(models.Model):
    numero = models.PositiveIntegerField(unique=True)
    data = models.DateField(default=date.today, db_index=True)
    veiculo = models.ForeignKey(Veiculo, on_delete=models.PROTECT, related_name="cargas")
    motorista = models.ForeignKey(Motorista, on_delete=models.PROTECT, related_name="cargas")
    situacao = models.CharField(max_length=12, choices=SIT_CARGA, default="montando", db_index=True)
    km_saida = models.PositiveIntegerField(null=True, blank=True)
    km_chegada = models.PositiveIntegerField(null=True, blank=True)
    saida_em = models.DateTimeField(null=True, blank=True)
    chegada_em = models.DateTimeField(null=True, blank=True)
    observacao = models.TextField(blank=True)
    criada_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta:
        db_table = "frota_cargas"
        ordering = ["-data", "-numero"]

    @property
    def km_rodado(self):
        return (self.km_chegada - self.km_saida) if self.km_saida and self.km_chegada and self.km_chegada >= self.km_saida else None


class CargaEntrega(models.Model):
    carga = models.ForeignKey(Carga, on_delete=models.CASCADE, related_name="entregas")
    pedido = models.ForeignKey(PedidoVenda, on_delete=models.SET_NULL, null=True, blank=True, related_name="entregas")
    ordem = models.PositiveSmallIntegerField(default=0)
    cliente = models.CharField(max_length=300)
    endereco = models.CharField("endereço", max_length=300, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    peso_kg = models.DecimalField(max_digits=10, decimal_places=1, null=True, blank=True)
    entregue_em = models.DateTimeField(null=True, blank=True)
    recebedor = models.CharField("quem recebeu", max_length=120, blank=True)
    problema = models.CharField(max_length=200, blank=True)
    lat = models.FloatField(null=True, blank=True)
    lon = models.FloatField(null=True, blank=True)

    objects = OcultaClientes("cliente")

    class Meta:
        db_table = "frota_entregas"
        ordering = ["ordem", "id"]


class PosicaoGps(models.Model):
    motorista = models.ForeignKey(Motorista, on_delete=models.CASCADE, related_name="posicoes")
    em = models.DateTimeField(db_index=True)
    lat = models.FloatField()
    lon = models.FloatField()
    vel = models.FloatField(null=True, blank=True)   # m/s
    prec = models.FloatField(null=True, blank=True)
    bat = models.SmallIntegerField(null=True, blank=True)

    class Meta:
        db_table = "frota_posicoes"
        ordering = ["em"]
        indexes = [models.Index(fields=["motorista", "em"], name="pos_mot_em")]


# ===================================================================== Boletos e comprovantes do contas a pagar
class BoletoTitulo(models.Model):
    """Código de barras de um título a pagar. chave = 'omie:<código>' (sobrevive à sincronização, que recria as linhas) ou 'id:<uuid>'."""
    chave = models.CharField(max_length=60, unique=True)
    fornecedor = models.CharField(max_length=300, blank=True)
    barras = models.CharField("código de barras", max_length=44)
    linha = models.CharField("linha digitável", max_length=60)
    valor = models.DecimalField("valor no boleto", max_digits=14, decimal_places=2, null=True, blank=True)
    vencimento = models.DateField("vencimento no boleto", null=True, blank=True)
    origem = models.CharField(max_length=12, default="digitado")  # arquivo | ia | digitado | dda
    arquivo = models.CharField(max_length=200, blank=True)
    nome_arquivo = models.CharField(max_length=200, blank=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    em = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fin_boletos"


class ComprovanteTitulo(models.Model):
    chave = models.CharField(max_length=60, db_index=True)
    fornecedor = models.CharField(max_length=300, blank=True)
    arquivo = models.CharField(max_length=200)
    nome_arquivo = models.CharField(max_length=200)
    observacao = models.CharField(max_length=200, blank=True)
    por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "fin_comprovantes"
        ordering = ["em"]


# ===================================================================== Conector MCP do Claude (OAuth próprio, só leitura)
class OAuthCliente(models.Model):
    """Cliente registrado pelo próprio Claude (Dynamic Client Registration)."""
    client_id = models.CharField(max_length=64, unique=True)
    nome = models.CharField(max_length=200, blank=True)
    redirect_uris = models.JSONField(default=list)
    criado = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "oauth_clientes"


class OAuthCodigo(models.Model):
    codigo_hash = models.CharField(max_length=64, unique=True)
    cliente = models.ForeignKey(OAuthCliente, on_delete=models.CASCADE)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.CharField(max_length=500)
    challenge = models.CharField(max_length=128)
    expira = models.DateTimeField()
    usado = models.BooleanField(default=False)

    class Meta:
        db_table = "oauth_codigos"


class OAuthToken(models.Model):
    cliente = models.ForeignKey(OAuthCliente, on_delete=models.CASCADE)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conexoes_claude")
    acesso_hash = models.CharField(max_length=64, unique=True)
    acesso_expira = models.DateTimeField()
    refresh_hash = models.CharField(max_length=64, unique=True)
    refresh_expira = models.DateTimeField()
    revogado = models.BooleanField(default=False)
    criado = models.DateTimeField(auto_now_add=True)
    ultimo_uso = models.DateTimeField(null=True, blank=True)
    usos = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "oauth_tokens"
        ordering = ["-criado"]


class ClienteOculto(models.Model):
    """Cliente marcado em Sistema → Clientes ocultos: some das telas na opção 01 e é o único que aparece na 02 (erp/ocultos.py)."""
    nome = models.CharField(max_length=300, unique=True)
    nomes = models.JSONField("grafias do nome", default=list, blank=True)
    docs = models.JSONField("CNPJ/CPF", default=list, blank=True)
    criado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "cliente_oculto"
        ordering = ["nome"]

    def __str__(self):
        return self.nome


class NotaFiscalOmie(models.Model):
    """Cabeçalho de cada NF-e de saída do Omie, autorizada ou não (Faturamento → Todas as notas e Notas canceladas).
    O faturamento (Venda) continua só com as notas válidas; aqui ficam também as canceladas, denegadas e devoluções."""
    AUTORIZADA, CANCELADA, DENEGADA, DEVOLUCAO = "autorizada", "cancelada", "denegada", "devolucao"
    SITUACOES = [(AUTORIZADA, "Autorizada"), (CANCELADA, "Cancelada"), (DENEGADA, "Denegada"), (DEVOLUCAO, "Devolução")]
    empresa = _empresa_fk()
    id_omie = models.BigIntegerField("id da NF no Omie", null=True, blank=True, db_index=True)
    numero = models.CharField("número", max_length=20, db_index=True)
    serie = models.CharField("série", max_length=5, blank=True)
    chave = models.CharField("chave de acesso", max_length=60, blank=True, db_index=True)
    emissao = models.DateField("emissão", db_index=True)
    cancelada_em = models.DateField("cancelada em", null=True, blank=True, db_index=True)
    situacao = models.CharField("situação", max_length=12, choices=SITUACOES, default=AUTORIZADA, db_index=True)
    cliente = models.CharField(max_length=300, db_index=True)
    cnpj_cpf = models.CharField("CNPJ/CPF", max_length=30, blank=True)
    cidade = models.CharField(max_length=120, blank=True)
    estado = models.CharField(max_length=2, blank=True)
    vendedor = models.CharField(max_length=200, blank=True)
    pedido = models.CharField(max_length=60, blank=True)
    valor = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    itens = models.PositiveIntegerField(default=0)
    tipo = models.CharField(max_length=7, choices=[("saida", "Saída"), ("entrada", "Entrada")], default="saida", db_index=True)
    # Impostos destacados na nota (total.ICMSTot do Omie) — tela Fiscal
    impostos_lidos = models.BooleanField(default=False)
    valor_produtos = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    desconto = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    frete = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    base_icms = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    icms = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    icms_st = models.DecimalField("ICMS ST", max_digits=16, decimal_places=2, default=0)
    icms_desonerado = models.DecimalField("ICMS desonerado", max_digits=16, decimal_places=2, default=0)
    ipi = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    pis = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    cofins = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    tributos_aprox = models.DecimalField("tributos aproximados (Lei 12.741)", max_digits=16, decimal_places=2, default=0)
    cfops = models.JSONField("valor por CFOP", default=dict, blank=True)
    nf_referenciada = models.CharField("chave da NF referenciada", max_length=60, blank=True, db_index=True)
    cancelamento_visto_em = models.DateTimeField("ERP viu o cancelamento em", null=True, blank=True, db_index=True)
    devolucao_vista_em = models.DateTimeField("ERP viu a devolução em", null=True, blank=True, db_index=True)
    sincronizado_em = models.DateTimeField(auto_now=True)

    objects = com_filtro(PorEmpresa)("cliente", "cnpj_cpf")
    todos = models.Manager()

    class Meta:
        db_table = "nota_fiscal_omie"
        ordering = ["-emissao", "-numero"]
        constraints = [models.UniqueConstraint(fields=["empresa", "tipo", "serie", "numero"], name="nf_empresa_tipo_serie_numero")]

    @property
    def devolucao_de_cliente(self):
        return self.situacao == self.DEVOLUCAO and self.tipo == "entrada"

    def __str__(self):
        return f"NF {self.numero}"
