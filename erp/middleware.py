from urllib.parse import quote

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse

LIVRES = ("/login/", "/admin/", "/static/", "/saude/", "/whatsapp/hook/", "/frota/gps/",   # hook e GPS: só com token
          "/mcp", "/.well-known/", "/oauth/register", "/oauth/token")                        # conector do Claude: só com o token OAuth


class LoginObrigatorioMiddleware:
    """Todo o ERP exige login, exceto as rotas livres."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.user.is_authenticated and not request.path.startswith(LIVRES):
            return redirect(f"{reverse(settings.LOGIN_URL)}?next={quote(request.get_full_path())}")
        return self.get_response(request)
