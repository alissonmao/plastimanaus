from django.apps import AppConfig


class ErpConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'erp'

    def ready(self):
        # Regras de "Problemas para resolver" que ficam fora de problemas.py (valem também nas rotinas, sem passar pelas telas)
        from . import notas_fiscais  # noqa: F401
