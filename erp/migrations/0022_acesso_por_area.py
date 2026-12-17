"""As áreas do cadastro de usuários passam a liberar as telas (erp/acesso.py).

Para ninguém ficar sem trabalhar no dia da troca: quem não é administrador, está ativo, não é vendedor e ainda não
tinha nenhuma área marcada recebe todas as áreas (como era antes). O administrador ajusta depois em Cadastros → Usuários.
Vendedores (ligados a um vendedor do Omie) não recebem nada: continuam com Vendas, que vem do próprio vínculo.
"""
from django.db import migrations

AREAS = ["Financeiro", "Vendas", "Produção", "Estoque", "Compras", "Logística", "Cadastro"]


def liberar_quem_nao_tinha_area(apps, schema_editor):
    User = apps.get_model("auth", "User")
    Group = apps.get_model("auth", "Group")
    Perfil = apps.get_model("erp", "PerfilUsuario")
    grupos = [Group.objects.get_or_create(name=a)[0] for a in AREAS]
    vendedores = set(Perfil.objects.exclude(vendedor="").values_list("usuario_id", flat=True))
    for u in User.objects.filter(is_active=True, is_staff=False, is_superuser=False):
        if u.pk in vendedores or u.groups.filter(name__in=AREAS).exists():
            continue
        u.groups.add(*grupos)


class Migration(migrations.Migration):
    dependencies = [("erp", "0021_linhas_omie_padrao"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(liberar_quem_nao_tinha_area, migrations.RunPython.noop)]
