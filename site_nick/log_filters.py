"""
Filtro de logging para remover dados sensíveis (LGPD/compliance).
Remove/oculta: senhas, tokens, chaves de API, CPF, números de cartão, etc.
"""
import logging
import re
from typing import Any


# Padrões de dados sensíveis para detectar e remover
SENSITIVE_PATTERNS = [
    # Senhas e tokens
    (re.compile(r'(password|passwd|pwd|secret|token|api[_-]?key|access[_-]?token)["\']?\s*[:=]\s*["\']?([^"\'\s,}]+)', re.IGNORECASE), r'\1="***"'),
    # Authorization headers
    (re.compile(r'(authorization|bearer)\s+([^\s,}]+)', re.IGNORECASE), r'\1 ***'),
    # CPF (formato XXX.XXX.XXX-XX ou apenas dígitos)
    (re.compile(r'\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b'), '***.***.***-**'),
    # Cartão de crédito (13-19 dígitos, opcionalmente com espaços/hífens)
    (re.compile(r'\b(?:\d[ -]*?){13,19}\b'), '**** **** **** ****'),
    # Email (parcialmente mascarado)
    (re.compile(r'\b([a-zA-Z0-9._%+-]+)@([a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\b'), r'***@\2'),
    # Números de telefone/WhatsApp (10-13 dígitos)
    (re.compile(r'\b(?:\+55\s?)?(?:\(?\d{2}\)?\s?)?(?:9\s?)?\d{4}[-.\s]?\d{4}\b'), '(**) ****-****'),
    # CEP
    (re.compile(r'\b\d{5}-?\d{3}\b'), '***-***'),
    # Mercado Pago Access Token (APP_USR-...)
    (re.compile(r'APP_USR-[A-Za-z0-9_-]+'), 'APP_USR-***'),
    # UUIDs genéricos (podem ser IDs de pagamento/transaction)
    (re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.IGNORECASE), 'uuid-***'),
    # JWT tokens
    (re.compile(r'eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'), 'jwt-***'),
    # Cloudinary API secret
    (re.compile(r'(cloudinary[_-]?api[_-]?secret)["\']?\s*[:=]\s*["\']?([^"\'\s,}]+)', re.IGNORECASE), r'\1="***"'),
    # Database URLs com senha
    (re.compile(r'(postgres(?:ql)?://[^:]+:)([^@]+)(@)', re.IGNORECASE), r'\1***\3'),
]


class ScrubSensitiveFilter(logging.Filter):
    """
    Filtro que remove dados sensíveis de mensagens de log.
    Aplica-se tanto à mensagem quanto aos argumentos do log record.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # Formata antes de sanitizar: limpar o template separado dos argumentos
        # poderia apagar um "%s" e quebrar a formatação.
        if isinstance(record.msg, str):
            record.msg = self._scrub(record.getMessage())
            record.args = None

        # Sanitiza atributos extras do record
        for key, value in record.__dict__.items():
            if isinstance(value, str):
                record.__dict__[key] = self._scrub(value)
            elif isinstance(value, dict):
                record.__dict__[key] = {k: self._scrub(v) if isinstance(v, str) else v for k, v in value.items()}

        return True

    def _scrub(self, text: str) -> str:
        """Aplica todos os padrões de sanitização no texto."""
        for pattern, replacement in SENSITIVE_PATTERNS:
            text = pattern.sub(replacement, text)
        return text


class ScrubFormatter(logging.Formatter):
    """Sanitiza a saída final, incluindo tracebacks (que o filtro não alcança)."""

    def format(self, record: logging.LogRecord) -> str:
        return ScrubSensitiveFilter()._scrub(super().format(record))


def scrub_dict(data: dict, keys_to_scrub: set = None) -> dict:
    """
    Utilitário para sanitizar dicionários antes de logar.
    Útil para logar request.POST, request.body, etc.
    """
    if keys_to_scrub is None:
        keys_to_scrub = {
            'password', 'password1', 'password2', 'token', 'secret',
            'api_key', 'access_token', 'refresh_token', 'webhook_secret',
            'cpf', 'card_number', 'card_token', 'card_cvv', 'card_expiry',
            'card_bandeira', 'boleto_url', 'qr_code', 'qr_code_base64',
            'transaction_id', 'idempotency_key', 'whatsapp_retirada',
        }

    scrubbed = {}
    for key, value in data.items():
        if key.lower() in keys_to_scrub:
            scrubbed[key] = '***'
        elif isinstance(value, str):
            # Aplica patterns de sanitização
            scrubbed[key] = ScrubSensitiveFilter()._scrub(value)
        elif isinstance(value, dict):
            scrubbed[key] = scrub_dict(value, keys_to_scrub)
        elif isinstance(value, list):
            scrubbed[key] = [
                scrub_dict(item, keys_to_scrub) if isinstance(item, dict)
                else ScrubSensitiveFilter()._scrub(item) if isinstance(item, str)
                else item
                for item in value
            ]
        else:
            scrubbed[key] = value
    return scrubbed
