from urllib.parse import quote

from django.conf import settings
from django.shortcuts import redirect, render
from django.urls import reverse

from . import acesso

LIVRES = ("/login/", "/admin/", "/static/", "/saude/", "/whatsapp/hook/", "/frota/gps/",   # hook e GPS: só com token
          "/mcp", "/.well-known/", "/oauth/register", "/oauth/token",                        # conector do Claude: só com o token OAuth
          "/secretaria/api/angel/")                                                          # Angel (WhatsApp): só com o token do Angel


class LoginObrigatorioMiddleware:
    """Todo o ERP exige login, exceto as rotas livres; e cada área só abre para quem tem a área no cadastro (erp/acesso.py)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.user.is_authenticated and not request.path.startswith(LIVRES):
            return redirect(f"{reverse(settings.LOGIN_URL)}?next={quote(request.get_full_path())}")
        if request.user.is_authenticated and not acesso.pode(request.user, request.path, request.method):
            area = acesso.area_exigida(request.path, request.method)
            return render(request, "erp/sem_acesso.html", dict(titulo="Sem acesso", area=area), status=403)
        return self.get_response(request)
