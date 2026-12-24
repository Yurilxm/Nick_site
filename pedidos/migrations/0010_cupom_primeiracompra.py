from django.db import migrations


def criar(apps, schema_editor):
    """Cupom anunciado no banner da home. Se já existir, fica como a loja deixou."""
    Cupom = apps.get_model("pedidos", "Cupom")
    Cupom.objects.get_or_create(codigo="PRIMEIRACOMPRA", defaults={"percentual": 5, "primeira_compra": True})


class Migration(migrations.Migration):

    dependencies = [("pedidos", "0009_cupom")]

    # Voltar não apaga o cupom: pode haver pedidos ligados a ele.
    operations = [migrations.RunPython(criar, migrations.RunPython.noop)]
