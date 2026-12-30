import os
from pathlib import Path
from decouple import config
from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP
import cloudinary
import cloudinary.uploader
import cloudinary.api

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY')
DEBUG = config('DEBUG', cast=bool, default=False)

ALLOWED_HOSTS = config(
    'ALLOWED_HOSTS',
    default='localhost,testserver',
    cast=lambda v: [s.strip() for s in v.split(',')]
)
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='',
    cast=lambda v: [s.strip() for s in v.split(',')] if v else []
)

INSTALLED_APPS = [
    'adminsortable2',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'cloudinary',
    'django_otp',
    'django_otp.plugins.otp_totp',
    'django_otp.plugins.otp_static',
    'django_ratelimit',  # Rate limiting para proteção contra brute force
    'app',
    'produtos',
    'carrinho',
    'marketing',
    'pedidos',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django_otp.middleware.OTPMiddleware',
    'app.mfa.ExigirMFAMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'django_ratelimit.middleware.RatelimitMiddleware',
]

ROOT_URLCONF = 'site_nick.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'carrinho.context_processors.carrinho_context',
                'produtos.context_processors.categorias_menu',
                'pedidos.context_processors.social_links',
            ],
        },
    },
]

WSGI_APPLICATION = 'site_nick.wsgi.application'

ENVIRONMENT = config('ENVIRONMENT', default='development')
if ENVIRONMENT not in ('development', 'production'):
    # Um valor errado ('prod') cairia em desenvolvimento: SQLite, sem MFA e sem rate limiting.
    raise ImproperlyConfigured("ENVIRONMENT deve ser 'development' ou 'production'.")
if ENVIRONMENT == 'production' and DEBUG:
    raise ImproperlyConfigured('DEBUG=True não é permitido com ENVIRONMENT=production.')

# ================================================================
# CACHE — Redis para produção (django-ratelimit requer atomic incr)
# ================================================================
# django-ratelimit precisa de cache com suporte a atomic increment (incr/decr).
# Backends suportados: Redis, Memcached. DatabaseCache e LocMemCache NÃO funcionam.
import sys
import logging
IS_TESTING = 'test' in sys.argv or 'pytest' in sys.modules

# O Render fica atrás da Cloudflare: REMOTE_ADDR é o IP do proxy, igual para todos.
RATELIMIT_IP_META_KEY = 'site_nick.client_ip.obter_ip'
RATELIMIT_VIEW = 'app.views.ratelimited_error'

if ENVIRONMENT == 'production':
    redis_url = config('REDIS_URL', default='')
    if redis_url:
        CACHES = {
            'default': {
                'BACKEND': 'django.core.cache.backends.redis.RedisCache',
                'LOCATION': redis_url,
                'KEY_PREFIX': 'mimosdanick',
            }
        }
    else:
        # Sem Redis, cada worker do gunicorn conta sozinho: o limite efetivo é
        # (limite x nº de workers) e zera a cada restart. É menos preciso, mas
        # muito melhor do que ficar sem proteção nenhuma contra força bruta.
        CACHES = {
            'default': {
                'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                'LOCATION': 'mimosdanick-prod-fallback',
            }
        }
        SILENCED_SYSTEM_CHECKS = ['django_ratelimit.E003', 'django_ratelimit.W001']
        logging.warning(
            'REDIS_URL não configurada: rate limiting ativo por worker (não compartilhado).'
        )
    RATELIMIT_ENABLE = True
elif IS_TESTING:
    # Testes: usar LocMemCache mas silenciar warnings do ratelimit
    # (ratelimit não funciona plenamente sem Redis, mas testes não precisam de rate limiting real)
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'mimosdanick-test',
        }
    }
    # Silenciar check do ratelimit em testes (não é erro crítico para test suite)
    SILENCED_SYSTEM_CHECKS = ['django_ratelimit.E003', 'django_ratelimit.W001']
    # Desabilitar rate limiting em testes para evitar flakiness
    RATELIMIT_ENABLE = False
else:
    # Desenvolvimento: cache em memória local, rate limiting desabilitado
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'mimosdanick-dev',
        }
    }
    RATELIMIT_ENABLE = False
    # Silenciar check do ratelimit em dev (não bloqueia startup)
    SILENCED_SYSTEM_CHECKS = ['django_ratelimit.E003', 'django_ratelimit.W001']

# ================================================================
# DATABASE CONFIGURATION — Supabase / Render PostgreSQL
# ================================================================
# Para Supabase, use a string de conexão do "Session Pooler" (PgBouncer)
# Porta 6543 (pooler) em vez de 5432 (direct)
# SSL é obrigatório no Supabase
# DISABLE_SERVER_SIDE_CURSORS=True evita erros "cursor does not exist" com PgBouncer
# CONN_MAX_AGE: 0 desabilita pooling do Django (PgBouncer já faz pooling)
#   - Para Direct connection (porta 5432): CONN_MAX_AGE=600
#   - Para Pooler/Session (porta 6543): CONN_MAX_AGE=0 (recomendado)
#   - Para Transaction Pooler (porta 6543, modo transação): CONN_MAX_AGE=0 + DISABLE_SERVER_SIDE_CURSORS=True
# ================================================================

_db_host = config('DB_HOST', default='')
_db_port = config('DB_PORT', cast=int, default=5432)
_is_supabase_pooler = _db_host and 'pooler.supabase.com' in _db_host and _db_port == 6543

if ENVIRONMENT == 'production':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': config('DB_NAME'),
            'USER': config('DB_USER'),
            'PASSWORD': config('DB_PASSWORD'),
            'HOST': _db_host,
            'PORT': _db_port,
            # SSL obrigatório no Supabase (e em Render PostgreSQL)
            'OPTIONS': {
                'sslmode': 'require',
                'connect_timeout': 10,
            },
            # Desabilita server-side cursors para compatibilidade com PgBouncer (pooler)
            # Necessário quando usa Session Pooler (porta 6543)
            # Esta é uma opção do Django, NÃO do psycopg2 — deve ficar fora de OPTIONS
            'DISABLE_SERVER_SIDE_CURSORS': _is_supabase_pooler,
            # Pool de conexões:
            # - Direct connection (porta 5432): CONN_MAX_AGE=600 (pool persistente do Django)
            # - Pooler/Session (porta 6543): CONN_MAX_AGE=0 (PgBouncer gerencia o pool)
            'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', cast=int, default=0 if _is_supabase_pooler else 600),
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

if IS_TESTING:
    # PBKDF2 é lento de propósito; nos testes isso só atrasa a suíte.
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

LANGUAGE_CODE = 'pt-BR'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
MEDIA_URL = '/media/'
MEDIA_ROOT = config('MEDIA_ROOT', default=os.path.join(BASE_DIR, 'media'))
STATIC_ROOT = config('STATIC_ROOT', default=os.path.join(BASE_DIR, 'staticfiles'))

LOGIN_URL = 'login'
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24  # 24 horas, como informado no e-mail
LOGIN_REDIRECT_URL = 'home'
LOGOUT_REDIRECT_URL = 'home'

# ================================================================
# SESSÃO — Configuração segura (produção via DEBUG=False)
# ================================================================
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # 30 dias para "lembrar-me"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'  # CSRF protection + permite links externos
SESSION_COOKIE_SECURE = not DEBUG  # True em produção (HTTPS)
SESSION_SAVE_EVERY_REQUEST = True  # Renova expiração a cada request autenticado

# MFA da equipe: obrigatório em produção; em desenvolvimento, ligue com ADMIN_MFA=True.
ADMIN_MFA = config('ADMIN_MFA', cast=bool, default=ENVIRONMENT == 'production')
OTP_TOTP_ISSUER = 'Mimos da Nick'
OTP_ADMIN_HIDE_SENSITIVE_DATA = True

# O Mercado Pago recebe este prazo; a tela mostra 30 min, deixando folga para o relógio.
PIX_EXPIRACAO_MINUTOS = 35
# Autoriza POST /pedidos/tarefas/expirar-pix/ (GitHub Actions). Vazio = endpoint desligado.
TAREFAS_TOKEN = config('TAREFAS_TOKEN', default='')

# ENDEREÇO DA LOJA (usado na opção de retirada)
LOJA_ENDERECO = {
    "rua":         config('LOJA_RUA',        default=''),
    "numero":      config('LOJA_NUMERO',     default=''),
    "complemento": config('LOJA_COMPLEMENTO', default=''),
    "bairro":      config('LOJA_BAIRRO',     default=''),
    "cidade":      config('LOJA_CIDADE',     default=''),
    "estado":      config('LOJA_ESTADO',     default='RJ'),
    "cep":         config('LOJA_CEP',        default=''),
    "referencia":  config('LOJA_REFERENCIA', default=''),
}

MERCADO_PAGO_ACCESS_TOKEN = config('MERCADO_PAGO_ACCESS_TOKEN')
MERCADO_PAGO_PUBLIC_KEY = config('MERCADO_PAGO_PUBLIC_KEY')
SITE_URL = config('SITE_URL', default='http://localhost:8000').rstrip('/')
MERCADO_PAGO_WEBHOOK_SECRET = config('MERCADO_PAGO_WEBHOOK_SECRET', default='')

MELHOR_ENVIO_TOKEN = config('MELHOR_ENVIO_TOKEN', default='')
CEP_LOJA = config('CEP_LOJA', default='')

EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = config('EMAIL_HOST', default='smtp.gmail.com')
EMAIL_PORT = config('EMAIL_PORT', cast=int, default=587)
EMAIL_USE_TLS = config('EMAIL_USE_TLS', cast=bool, default=True)
EMAIL_TIMEOUT = 10  # SMTP travado não pode prender o worker
EMAIL_HOST_USER = config('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD')
DEFAULT_FROM_EMAIL = 'Mimos da Nick Personalizados <mimosdanickpersonalizados@gmail.com>'

SOCIAL_LINKS = {
    "facebook":  "https://www.facebook.com/people/Mimos-da-Nick-Personalizados/61557583673989/?rdid=czuOSwCRiSq5nO7C&share_url=https%3A%2F%2Fwww.facebook.com%2Fshare%2F14YgUSQvCeY%2F",
    "instagram": "https://instagram.com/mimosdanickpersonalizados",
    "whatsapp":  "https://wa.me/5521992536502?text=Olá%2C%20vim%20pelo%20site%20e%20gostaria%20de%20mais%20informações",
    "email":     "mimosdanickpersonalizados@gmail.com",
}

cloudinary.config(
    cloud_name=config('CLOUDINARY_CLOUD_NAME'),
    api_key=config('CLOUDINARY_API_KEY'),
    api_secret=config('CLOUDINARY_API_SECRET'),
)

STORAGES = {
    "default": {
        "BACKEND": "site_nick.storage.CloudinaryMediaStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = 'Lax'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# ================================================================
# CABEÇALHOS DE SEGURANÇA (HTTP Security Headers)
# ================================================================
# CSP mínima: bloqueia iframe, plugins e <base> injetado. Não restringe scripts,
# porque os templates ainda usam <script> inline.
SECURE_CSP = {
    'frame-ancestors': [CSP.NONE],
    'object-src': [CSP.NONE],
    'base-uri': [CSP.SELF],
}

# Ativos apenas em produção (DEBUG=False)
if not DEBUG:
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = 'DENY'
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # HSTS: 1 ano (31536000) - ativar após validar que HTTPS funciona 100%
    # Começar com valor menor (ex: 3600) e aumentar gradualmente
    SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', cast=int, default=31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# ================================================================
# LOGGING — Estruturado, sem vazar dados sensíveis (LGPD)
# ================================================================
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            '()': 'site_nick.log_filters.ScrubFormatter',
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
        'json': {
            '()': 'site_nick.log_filters.ScrubFormatter',
            'format': '{"level": "%(levelname)s", "time": "%(asctime)s", "module": "%(module)s", "message": "%(message)s"}',
        },
        'security': {
            '()': 'site_nick.log_filters.ScrubFormatter',
            'format': '[SECURITY] {levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'filters': {
        'require_debug_false': {
            '()': 'django.utils.log.RequireDebugFalse',
        },
        'require_debug_true': {
            '()': 'django.utils.log.RequireDebugTrue',
        },
        # Filtro para remover dados sensíveis dos logs
        'scrub_sensitive': {
            '()': 'site_nick.log_filters.ScrubSensitiveFilter',
        },
    },
    'handlers': {
        'console': {
            'level': 'INFO',
            'filters': ['require_debug_true', 'scrub_sensitive'],
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'console_prod': {
            'level': 'WARNING',
            'filters': ['require_debug_false', 'scrub_sensitive'],
            'class': 'logging.StreamHandler',
            'formatter': 'json',
        },
        'security_file': {
            'level': 'WARNING',
            'filters': ['scrub_sensitive'],
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': BASE_DIR / 'logs' / 'security.log',
            'maxBytes': 1024 * 1024 * 5,  # 5 MB
            'backupCount': 5,
            'formatter': 'security',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console', 'console_prod'],
            'level': 'INFO',
            'propagate': True,
        },
        'django.security': {
            'handlers': ['console_prod', 'security_file'],
            'level': 'WARNING',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console_prod', 'security_file'],
            'level': 'ERROR',
            'propagate': False,
        },
        'app.security': {
            'handlers': ['console', 'console_prod', 'security_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'pedidos.webhooks': {
            'handlers': ['console_prod', 'security_file'],
            'level': 'INFO',
            'propagate': False,
        },
        'pedidos.views': {
            'handlers': ['console', 'console_prod'],
            'level': 'INFO',
            'propagate': False,
        },
        'app.views': {
            'handlers': ['console', 'console_prod'],
            'level': 'INFO',
            'propagate': False,
        },
    },
    'root': {
        'handlers': ['console', 'console_prod'],
        'level': 'INFO',
    },
}

# Criar diretório de logs se não existir
LOGS_DIR = BASE_DIR / 'logs'
LOGS_DIR.mkdir(exist_ok=True)
