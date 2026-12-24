from django.core.management.base import BaseCommand

from pedidos.services.pagamento_expiracao_service import expirar_pix_vencidos


class Command(BaseCommand):
    help = "Expira PIX vencidos e devolve o estoque reservado."

    def handle(self, **options):
        r = expirar_pix_vencidos()
        self.stdout.write(f"Expirados: {r['expirados']}, pagos: {r['pagos']}, adiados: {r['adiados']}")
