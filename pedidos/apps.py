from django.apps import AppConfig


class PedidosConfig(AppConfig):
    name = 'pedidos'

    def ready(self):
        from . import checks  # noqa: F401 - registra as verificações do check --deploy
