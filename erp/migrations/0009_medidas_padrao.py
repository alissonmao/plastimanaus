from decimal import Decimal

from django.db import migrations

LARGURAS = [290, 380, 400, 420, 480, 500, 530, 550, 570, 600, 630, 750, 850, 1000, 1050, 1140, 1160, 1200, 4000]
COMPRIMENTOS = [1, 350, 400, 450, 480, 520, 600, 700, 800, 1000, 1050]
ESPESSURAS = ["0.0150", "0.0190", "0.0300", "0.0350", "0.0385", "0.0400", "0.0460", "0.0500", "0.0570", "0.0800", "0.1100"]


def criar(apps, schema_editor):
    Medida = apps.get_model("erp", "Medida")
    for tipo, valores in [("largura", LARGURAS), ("comprimento", COMPRIMENTOS), ("espessura", ESPESSURAS)]:
        for v in valores:
            m, novo = Medida.objects.get_or_create(tipo=tipo, valor=Decimal(str(v)))
            if not novo and not m.ativo:
                m.ativo = True
                m.save(update_fields=["ativo"])


class Migration(migrations.Migration):
    dependencies = [("erp", "0008_estoque_omie")]
    operations = [migrations.RunPython(criar, migrations.RunPython.noop)]
