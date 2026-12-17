"""Configurações do ERP Plasti Manaus.

Valores sensíveis vêm do arquivo .env (veja .env.example).
"""
import os
import sys
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(nome, padrao=False):
    return os.getenv(nome, str(padrao)).strip().lower() in {"1", "true", "sim", "yes", "on"}


def env_list(nome, padrao=""):
    return [x.strip() for x in os.getenv(nome, padrao).split(",") if x.strip()]


DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or ("dev-inseguro-troque" if DEBUG else None)
if not SECRET_KEY:
    raise RuntimeError("Defina DJANGO_SECRET_KEY no .env")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "erp",
    "secretaria",
]

# Abas da Rotina abrem as telas num quadro da própria página: só o próprio site pode emoldurar.
X_FRAME_OPTIONS = "SAMEORIGIN"

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "erp.middleware.LoginObrigatorioMiddleware",
    "erp.empresas.EmpresaMiddleware",
    "erp.ocultos.ClientesMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "erp.context_processors.menu",
                "erp.empresas.contexto",
                "erp.ocultos.contexto",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Cache em arquivo: compartilhado pelos 3 processos do gunicorn (o padrão em memória era um por processo)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
        "LOCATION": os.getenv("DJANGO_CACHE_DIR", str(BASE_DIR / ".cache")),
        "TIMEOUT": 600,
        "OPTIONS": {"MAX_ENTRIES": 2000},
    }
}
if "test" in sys.argv[1:2]:  # nos testes, nada guardado entre um teste e outro
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}", conn_max_age=600
    )
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Manaus"
USE_I18N = True
USE_TZ = True
USE_THOUSAND_SEPARATOR = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

import sys
if "test" in sys.argv[1:2]:  # testes renderizam telas sem rodar collectstatic
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "inicio"
LOGOUT_REDIRECT_URL = "login"
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20000
FILE_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024
# Anexos (boletos e comprovantes do contas a pagar): fora do Git e fora do /static, só abrem logado
ARQUIVOS_DIR = Path(os.getenv("ARQUIVOS_DIR", BASE_DIR / "arquivos"))

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = env_bool("DJANGO_HTTPS", True)
    CSRF_COOKIE_SECURE = env_bool("DJANGO_HTTPS", True)

# Importação inicial a partir do Supabase do projeto Lovable (opcional)
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

# API do Omie (Configurações → Desenvolvedor → Aplicativos no Omie)
OMIE_APP_KEY = os.getenv("OMIE_APP_KEY", "")
OMIE_APP_SECRET = os.getenv("OMIE_APP_SECRET", "")
# Contas correntes do Omie que ficam fora do fluxo de caixa (separadas por vírgula)
OMIE_EXCLUIR_CONTAS = env_list("OMIE_EXCLUIR_CONTAS", "Santander")

# Secretaria (e-mail, agenda, lembretes, diário, Angel)
# Chave que criptografa as senhas guardadas no banco. Gerada pelo deploy; não troque, senão as senhas salvas se perdem.
SECRETARIA_CHAVE = os.getenv("SECRETARIA_CHAVE", "")
# Só para testes locais: permite cadastrar senhas sem HTTPS
SECRETARIA_PERMITIR_HTTP = env_bool("SECRETARIA_PERMITIR_HTTP", DEBUG)
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
SECRETARIA_MODELO = os.getenv("SECRETARIA_MODELO", "claude-opus-5-5")
SECRETARIA_CALDAV_URL = os.getenv("SECRETARIA_CALDAV_URL", "")  # vazio = iCloud (só para testes locais)
