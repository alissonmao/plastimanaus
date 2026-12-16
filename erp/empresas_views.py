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
    app_key = forms.CharField(label="App Key", required=False, strip=True,
                              widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
                              help_text="Deixe em branco para manter a atual.")
    app_secret = forms.CharField(label="App Secret", required=False, strip=True,
                                 widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
                                 help_text="Deixe em branco para manter a atual.")

    class Meta:
        model = EmpresaOmie
        fields = ["codigo", "nome", "inscricao_estadual", "ativa", "ordem"]


def tela(request):
    if not request.user.is_staff:
        raise PermissionDenied
    from secretaria.configuracoes import _https
    from . import omie
    editar = request.GET.get("editar")
    obj = get_object_or_404(EmpresaOmie, pk=editar) if editar and editar.isdigit() else None
    form = EmpresaForm(instance=obj) if (obj or request.GET.get("nova")) else None
    if request.method == "POST":
        acao = request.POST.get("acao")
        obj = get_object_or_404(EmpresaOmie, pk=request.POST["id"]) if request.POST.get("id") else None
        if acao == "testar" and obj:
            key, secret = (obj.app_key, obj.app_secret) if obj.chaves_proprias else omie.chaves_gerais()
            try:
                info = omie.empresa_das_chaves(key, secret) if key and secret else None
            except Exception as e:  # mostra o erro do Omie
                info, erro = None, str(e)
            else:
                erro = "" if info else "Sem chaves: cadastre a App Key e a App Secret desta empresa."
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
            novas = request.POST.get("app_key", "").strip() or request.POST.get("app_secret", "").strip()
            if novas and not _https(request):
                messages.error(request, "Ative o HTTPS para salvar chaves.")
            elif form.is_valid():
                emp = form.save(commit=False)
                if form.cleaned_data["app_key"]:
                    emp.app_key = form.cleaned_data["app_key"]
                if form.cleaned_data["app_secret"]:
                    emp.app_secret = form.cleaned_data["app_secret"]
                if novas:
                    emp.testado_em, emp.ultimo_erro = None, ""
                emp.save()
                E.limpar_lista()
                messages.success(request, f"Empresa {emp.codigo} salva." + (" Use Testar para conferir as chaves." if novas else ""))
                return redirect("empresas_omie")
        elif acao == "remover_chaves" and obj:
            obj.app_key, obj.app_secret = "", ""
            obj.testado_em = None
            obj.save()
            messages.success(request, f"Chaves da {obj.codigo} removidas do ERP. Lembre de revogar também no Omie.")
            return redirect("empresas_omie")
    try:
        gerais = all(omie.chaves_gerais())
    except Exception:
        gerais = False
    return render(request, "erp/empresas_omie.html", dict(
        titulo="Empresas do Omie", empresas=EmpresaOmie.objects.all(), form=form, obj=obj, gerais=gerais, https=_https(request)))
