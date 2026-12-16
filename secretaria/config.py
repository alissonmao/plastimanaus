"""Chaves dos serviços externos: cadastradas na tela Sistema → Integrações (criptografadas no banco).
Se não houver nada no banco, usa o .env como reserva."""
import os
import secrets

from django.conf import settings
from django.core.cache import cache

# (nome, título, ajuda, secreto, opcional)
CHAVES = [
    ("OMIE_APP_KEY", "Omie 201 (IE 06.201.286-0): App Key", "No Omie da empresa 201: menu do usuário → Desenvolvedor (ou developer.omie.com.br → Minhas aplicações) → copie a App Key. Use Testar para conferir a inscrição estadual.", True),
    ("OMIE_APP_SECRET", "Omie 201 (IE 06.201.286-0): App Secret", "Na mesma tela do Omie da 201, a App Secret que acompanha a App Key.", True),
    ("OMIE_301_APP_KEY", "Omie 301 (IE 06.301.030-5): App Key", "No Omie da empresa 301: menu do usuário → Desenvolvedor → copie a App Key. Use Testar para conferir a inscrição estadual.", True),
    ("OMIE_301_APP_SECRET", "Omie 301 (IE 06.301.030-5): App Secret", "Na mesma tela do Omie da 301, a App Secret que acompanha a App Key.", True),
    ("ANTHROPIC_API_KEY", "Anthropic: chave da API", "console.anthropic.com → API Keys. Começa com sk-ant-. Usada na IA (rascunhos, triagem, diário, Angel).", True),
    ("ELEVENLABS_API_KEY", "ElevenLabs: chave da API", "elevenlabs.io → Profile → API Keys. Voz do Angel.", True),
    ("ELEVENLABS_VOICE_ID", "ElevenLabs: ID da voz feminina", "Na biblioteca de vozes, copie o Voice ID da voz escolhida para o Angel.", False),
    ("ANGEL_WHATSAPP", "WhatsApp do Angel (número dedicado)", "Número do chip do Angel, com DDD. O pareamento é por QR code.", False),
    ("ZAPI_INSTANCIA", "Z-API: ID da instância (avisos do sistema)", "No painel da Z-API → Instâncias → copie o ID da instância do número que manda os avisos do sistema (resumo do dia, críticos).", False),
    ("ZAPI_TOKEN", "Z-API: token da instância", "Na mesma instância da Z-API, o Token.", True),
    ("ZAPI_CLIENT_TOKEN", "Z-API: token de segurança da conta", "Z-API → Segurança → Token de segurança da conta (Client-Token). Deixe vazio se não usa.", True),
    ("ANGEL_TOKEN", "Token interno do Angel", "Gerado automaticamente. É a senha que o Angel usa para falar com o ERP. Gere outro para revogar.", True),
]
NOMES = [c[0] for c in CHAVES]
CACHE = 30


def obter(nome: str) -> str:
    chave = f"sec-cfg-{nome}"
    v = cache.get(chave)
    if v is None:
        from .models import Integracao
        obj = Integracao.objects.filter(nome=nome).first()
        v = obj.valor if obj and obj.valor_cifrado else (getattr(settings, nome, "") or os.getenv(nome, ""))
        cache.set(chave, v, CACHE)
    return v


def salvar(nome: str, valor: str, usuario=None):
    from .models import Integracao
    obj, _ = Integracao.objects.get_or_create(nome=nome)
    obj.valor = valor.strip()
    obj.atualizado_por = usuario
    obj.ultimo_erro = ""
    obj.testado_em = None
    obj.save()
    cache.delete(f"sec-cfg-{nome}")
    return obj


def token_angel() -> str:
    t = obter("ANGEL_TOKEN")
    if not t:
        t = secrets.token_urlsafe(32)
        salvar("ANGEL_TOKEN", t)
    return t


def mascarar(v: str) -> str:
    if not v:
        return ""
    return ("•" * 8) + v[-4:] if len(v) > 8 else "•" * len(v)
