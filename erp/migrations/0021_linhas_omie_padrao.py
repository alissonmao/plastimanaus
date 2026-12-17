"""Notas do Omie que ficaram com a família do cadastro em maiúsculas (BOBINAS, SACOLAS...) passam para a linha usada nas telas."""
from django.db import migrations


def corrigir(apps, schema_editor):
    from erp.omie import linha_padrao
    Venda = apps.get_model("erp", "Venda")
    for nome in list(Venda.objects.values_list("linha", flat=True).distinct()):
        novo = linha_padrao(nome)
        if novo and novo != nome:
            Venda.objects.filter(linha=nome).update(linha=novo)


class Migration(migrations.Migration):
    dependencies = [("erp", "0020_empresas_omie")]
    operations = [migrations.RunPython(corrigir, migrations.RunPython.noop)]
