"""Endereço de volta ("voltar") vindo de formulário: só vale se for uma página do próprio ERP."""
from django.utils.http import url_has_allowed_host_and_scheme


def voltar(request, padrao):
    """O "voltar" do POST, se for endereço interno (começa com "/" e não aponta para outro site); senão, o padrão."""
    v = (request.POST.get("voltar") or "").strip()
    if v.startswith("/") and not v.startswith("//") and "\\" not in v and \
            url_has_allowed_host_and_scheme(v, {request.get_host()}, require_https=request.is_secure()):
        return v
    return padrao
