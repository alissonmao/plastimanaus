from django import template

register = template.Library()


def _br(v, casas):
    s = f"{float(v):,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


@register.filter
def brl(v):
    return "" if v in (None, "") else f"R$ {_br(v, 2)}"


@register.filter
def num(v, casas=2):
    return "" if v in (None, "") else _br(v, int(casas))


@register.filter
def pct(v, casas=1):
    return "—" if v in (None, "") else f"{_br(float(v) * 100, int(casas))}%"


@register.filter
def item(d, k):
    return d.get(k) if hasattr(d, "get") else d[k]


@register.filter
def rs(v):
    """Moeda como o Lovable/Intl (pt-BR): "-R$ 1.234,56" para negativos."""
    if v in (None, ""):
        return ""
    v = float(v)
    return f"{'-' if v < 0 else ''}R$ {_br(abs(v), 2)}"


@register.filter
def mi(v):
    return "" if v in (None, "") else _br(float(v) / 1e6, 2)


@register.filter
def get_item(d, k):
    """{{ dicionario|get_item:chave }}"""
    try:
        return d.get(k, "")
    except AttributeError:
        return ""


@register.filter
def emp(obj):
    """Etiqueta com o código da empresa do Omie (201, 301) — só quando há mais de uma empresa."""
    from django.utils.html import format_html

    from erp import empresas
    eid = obj.get("empresa_id") if isinstance(obj, dict) else getattr(obj, "empresa_id", None)
    if not eid or len(empresas.lista()) < 2:
        return ""
    c = empresas.codigo_de(eid)
    return format_html('<span class="emp emp-{}" title="Empresa {}">{}</span> ', c, c, c) if c else ""
