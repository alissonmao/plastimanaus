from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Avisos do sistema pela Z-API (resumo do dia, críticos) e o próximo lote das campanhas do WhatsApp."

    def handle(self, *args, **kw):
        from erp import whats, zapi
        try:
            self.stdout.write(f"Z-API: {zapi.rodar()}")
        except Exception as e:  # um não derruba o outro
            self.stderr.write(f"Z-API: {type(e).__name__}: {e}")
        self.stdout.write(f"Campanhas: {whats.rodar_campanhas()} mensagem(ns)")
