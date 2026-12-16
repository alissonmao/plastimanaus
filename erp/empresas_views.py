"""Filtro de empresa (Todas / 201 / 301) e cadastro das chaves de cada empresa no Omie."""
from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from . import empresas as E
from .models import EmpresaOmie


def escolher(request):
    """?e=<id> mostra só essa empresa; sem e (ou e=todas) mostra todas juntas."""
    v = request.GET.get("e", "")
    if v.isdigit() and EmpresaOmie.objects.filter(pk=int(v)).exists():
        request.session[E.SESSAO] = int(v)
    else:
        request.session.pop(E.SESSAO, None)
    volta = request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(volta, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        volta = "/"
    return redirect(volta)


class EmpresaForm(forms.ModelForm):
    class Meta:
        model = EmpresaOmie
        fields = ["codigo", "nome", "inscricao_estadual", "ativa", "ordem"]


def _tem_chaves(omie, e):
    """A 201 usa as chaves gerais do Omie em Integrações; as outras, as com o código delas (ex.: Omie 301)."""
    return omie.tem_chaves_proprias(e) or (str(e.codigo) == "201" and all(omie.chaves_gerais()))


def tela(request):
    """Lista das empresas. As chaves de cada uma ficam em Sistema → Integrações (Omie 201 e Omie 301)."""
    if not request.user.is_staff:
        raise PermissionDenied
    from . import omie
    editar = request.GET.get("editar")
    obj = get_object_or_404(EmpresaOmie, pk=editar) if editar and editar.isdigit() else None
    form = EmpresaForm(instance=obj) if (obj or request.GET.get("nova")) else None
    if request.method == "POST":
        acao = request.POST.get("acao")
        obj = get_object_or_404(EmpresaOmie, pk=request.POST["id"]) if request.POST.get("id") else None
        if acao == "testar" and obj:
            with omie.com_empresa(obj):
                key, secret = omie.chaves() if _tem_chaves(omie, obj) else ("", "")
            erro, info = "", None
            if not (key and secret):
                erro = f"Sem chaves: cadastre as da {obj.codigo} em Sistema → Integrações."
            else:
                try:
                    info = omie.empresa_das_chaves(key, secret)
                except Exception as e:  # mostra o erro do Omie
                    erro = str(e)
            if info:
                ie = "".join(c for c in str(info.get("inscricao_estadual") or "") if c.isdigit())
                bate = ie and ie == obj.ie_digitos
                EmpresaOmie.objects.filter(pk=obj.pk).update(
                    razao_social=(info.get("razao_social") or "")[:200], cnpj=(info.get("cnpj") or "")[:20],
                    testado_em=timezone.now() if bate else None,
                    ultimo_erro="" if bate else f"As chaves abrem a inscrição {info.get('inscricao_estadual')}, não a {obj.inscricao_estadual}.")
                (messages.success if bate else messages.error)(
                    request, f"Omie respondeu: {info.get('razao_social') or 'empresa'} · IE {info.get('inscricao_estadual', '')}"
                    + ("" if bate else f" — não é a inscrição da {obj.codigo} ({obj.inscricao_estadual})."))
            else:
                EmpresaOmie.objects.filter(pk=obj.pk).update(testado_em=None, ultimo_erro=erro[:500])
                messages.error(request, erro)
            return redirect("empresas_omie")
        if acao == "salvar":
            form = EmpresaForm(request.POST, instance=obj)
            if form.is_valid():
                emp = form.save()
                E.limpar_lista()
                messages.success(request, f"Empresa {emp.codigo} salva.")
                return redirect("empresas_omie")
    linhas = []
    for e in EmpresaOmie.objects.all():
        linhas.append(dict(e=e, chaves=_tem_chaves(omie, e)))
    return render(request, "erp/empresas_omie.html", dict(titulo="Empresas do Omie", linhas=linhas, form=form, obj=obj))
