# Mimos da Nick — E-commerce Django

[![Django](https://img.shields.io/badge/Django-6.1-092E20?logo=django&logoColor=white)](https://www.djangoproject.com/)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Supabase](https://img.shields.io/badge/Supabase-Ready-3ECF8E?logo=supabase&logoColor=white)](https://supabase.com/)
[![Tests](https://img.shields.io/badge/Tests-171%20tests-brightgreen)](https://github.com/)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

E-commerce completo para **Mimos da Nick Personalizados** — loja de produtos personalizados artesanais. Desenvolvido com Django 6.1, preparado para produção no **Render** com banco **Supabase (PostgreSQL gerenciado)**, integração **Mercado Pago** (PIX, cartão, boleto), **Melhor Envio** para frete, **Cloudinary** para mídia e **Whitenoise** para estáticos.

---

## ✨ Destaques Técnicos

| Área | Implementação |
|------|---------------|
| **Concorrência & Estoque** | Reserva atômica com `select_for_update()`, modelo flexível: *sob encomenda* (`controlar_estoque=False`) vs *estoque controlado* (`estoque=N`) |
| **Idempotência** | Webhook Mercado Pago com log deduplicado (`select_for_update`); checkout com lock atômico no banco (60s) anti-duplo-clique |
| **Segurança** | HMAC validation no webhook; antifraude no pedido; CPF mascarado (LGPD) no admin/PDF; `@staff_member_required` no painel ao vivo; **Rate limiting** (`django-ratelimit`) em login, checkout, pagamento, webhooks, health check, live orders; **Logging LGPD** com `ScrubSensitiveFilter` (mascara senhas, tokens, CPF, cartões, PII); rate limiting ativo por worker sem Redis e compartilhado com `REDIS_URL` |
| **Observabilidade** | Health check `/pedidos/health/` (`SELECT 1`); GitHub Actions keep-alive a cada 6 horas para Supabase free tier |
| **Admin em tempo real** | Painel "Pedidos ao Vivo" no changelist do admin — polling 15s via `fetch()`, highlight visual de pedidos novos pagos |
| **Connection Pooling** | Auto-detecta Supabase Pooler (PgBouncer porta 6543): `CONN_MAX_AGE=0`, `DISABLE_SERVER_SIDE_CURSORS=True`, `sslmode=require` |
| **Testes** | 171 testes (pytest/Django TestCase) cobrindo: estoque, webhooks, checkout, PDF, admin, health check, live orders |

---

## 🏗 Arquitetura

```
Nick_site/
├── app/                    # Autenticação, perfil, tokens, páginas institucionais
├── carrinho/               # Carrinho AJAX, frete (Melhor Envio), checkout, retirada
├── pedidos/                # Pedidos, pagamentos, webhooks, PDF, admin live orders
├── produtos/               # Catálogo, categorias, estoque flexível, avaliações
├── marketing/              # Newsletter, contatos, landing pages
├── site_nick/              # Settings, wsgi, storage (Cloudinary), URLs root
├── templates/              # Templates base + admin customizado (live orders)
├── .github/workflows/      # keep-alive.yml (health check ping a cada 6 horas)
├── manage.py
├── requirements.txt
├── requirements-dev.txt
├── .env.example            # Documentado: Supabase Pooler / Direct / Render
└── README.md
```

---

## 🚀 Stack Principal

| Camada | Tecnologia |
|--------|------------|
| **Framework** | Django 6.1 (LTS) |
| **Banco** | PostgreSQL 16 (Supabase gerenciado / Render) |
| **Pooling** | PgBouncer (Supabase Session Pooler) + `CONN_MAX_AGE` adaptativo |
| **Pagamentos** | Mercado Pago SDK (PIX, Cartão, Boleto) + Webhooks HMAC |
| **Frete** | Melhor Envio API (cálculo assíncrono, cache em sessão) |
| **Mídia** | Cloudinary (Storage backend customizado) |
| **Estáticos** | Whitenoise `CompressedManifestStaticFilesStorage` |
| **PDF** | ReportLab (ficha de produção LGPD-compliant) |
| **Email** | SMTP (Gmail) com templates HTML |
| **Rate Limiting** | `django-ratelimit` 4.1.0 (Redis backend em produção) |
| **Deploy** | Render (Gunicorn + Whitenoise) + Supabase (DB) |
| **CI/CD** | GitHub Actions (keep-alive com validação JSON sem heredoc, future: tests on PR) |

---

## 🔐 Segurança & Compliance

- **LGPD**: CPF mascarado (`***.***.789-00`) no admin Django e PDFs gerados
- **Logging LGPD**: `ScrubSensitiveFilter` em todos os logs — mascara senhas, tokens, CPF, cartões, e-mails, telefones, CEPs, JWTs, segredos Mercado Pago/Cloudinary/Supabase
- **Rate Limiting**: `django-ratelimit` (4.1.0) em endpoints sensíveis — login (10/m IP), envio verificação (5/m IP), checkout/pagamento (20/m user), parcelas (60/m IP), webhook/health check (30/m IP), live orders (120/m user), busca/CEP (20-30/m IP)
- **Webhook Integrity**: Validação HMAC-SHA256 (`MERCADO_PAGO_WEBHOOK_SECRET`) + idempotência por `payment_id`
- **Anti-Fraude**: Service dedicado validando pedido antes de confirmar pagamento
- **Double-Click Protection**: Lock atômico no banco (60s) no checkout — retorna `429` se concorrente
- **Admin Actions**: Transições de status validadas (`STATUS_TRANSICOES_VALIDAS`) + `transaction.atomic()`
- **Headers**: `SECURE_PROXY_SSL_HEADER`, HSTS (1 ano), SSL Redirect, Secure Cookies, `CSRF_COOKIE_HTTPONLY`, CSP-ready, Referrer-Policy, `X-Frame-Options: DENY`
- **Auth**: Login por senha **ou** código por e-mail; verificação de e-mail obrigatória; reset de senha seguro
- **MFA da equipe**: TOTP obrigatório em `/admin/` e `/pedidos/admin/` em produção (`ADMIN_MFA`). Celular perdido: `python manage.py resetar_mfa <usuario>`
- **Expiração de PIX**: 35 min; o Mercado Pago cancela e avisa pelo webhook, e `expirar_pix` (GitHub Actions, secret `TAREFAS_TOKEN`) cobre avisos perdidos
- **Cache/Rate Limit Produção**: sem `REDIS_URL` cada worker conta sozinho; com Redis (Render Key Value) o limite é compartilhado. IP real via `CF-Connecting-IP`

---

## 📦 Modelo de Estoque Flexível

```python
# produtos/models.py
class Produto(models.Model):
    controlar_estoque = models.BooleanField(default=True)  # True = estoque limitado
    estoque = models.PositiveIntegerField(default=0)        # Ignorado se controlar_estoque=False

    @property
    def tem_estoque_disponivel(self):
        if not self.controlar_estoque:
            return True  # Sob encomenda: sempre permite
        return self.estoque > 0

    def reservar_estoque(self, qtd):
        with transaction.atomic():
            prod = Produto.objects.select_for_update().get(pk=self.pk)
            if prod.controlar_estoque and prod.estoque < qtd:
                raise ValidationError("Estoque insuficiente")
            if prod.controlar_estoque:
                prod.estoque -= qtd
                prod.save(update_fields=["estoque"])
```

| Tipo | `controlar_estoque` | `estoque` | Comportamento |
|------|---------------------|-----------|---------------|
| **Sob encomenda** | `False` | `0` (ignorado) | Sempre permite compra; sem reserva |
| **Estoque limitado** | `True` | `N > 0` | Reserva atômica (`select_for_update`); webhook `cancelled`/`chback_pending` libera estoque |

---

## 🩺 Health Check & Keep-Alive

### Endpoint
```
GET /pedidos/health/
```
**Resposta saudável (200):**
```json
{
  "status": "healthy",
  "database": "ok",
  "timestamp": "2026-12-10T16:11:54.062950+00:00"
}
```
**Resposta degradada (503):** `"database": "error"`

### GitHub Actions Keep-Alive
Arquivo: `.github/workflows/keep-alive.yml`
- Executa a cada **6 horas** (`23 */6 * * *`); a cadência antiga de 3 dias não evitou a pausa
- Faz `curl` na `APP_HEALTH_URL` (secret do repo) com **3 retries**, `timeout=120s`, pausa `20s` entre tentativas
- Valida `status` e `database` no JSON com `jq` e informa se a falha é do banco, do Render ou da URL
- Reduz o risco de pausa do **Supabase free tier** (baixa atividade em 7 dias). Projeto já pausado só volta com **Restore project** no painel

---

## 📊 Painel de Pedidos ao Vivo (Admin)

Acessível em `/admin/pedidos/pedido/` (apenas `is_staff=True`):

- **Polling automático** a cada 15 segundos via `fetch()` nativo
- **Filtra status relevantes**: `pago`, `em_producao`, `enviado`, `aguardando_pagamento`
- **Highlight visual** (borda verde + badge) para pedidos **pagos há < 5 min** (`is_novo_pago`)
- **Indicador "vivo"**: pulse verde animado no cabeçalho do painel
- **Pausa inteligente**: para polling quando aba não visível (`visibilitychange`)
- **Zero dependências**: vanilla JS + CSS inline no template admin customizado

**Template:** `templates/admin/pedidos/pedido/change_list.html` (estende `admin/change_list.html`)

---

## 🛠 Instalação & Desenvolvimento

### 1. Clone & Ambiente
```bash
git clone <URL_DO_REPOSITORIO>
cd Nick_site

# Windows
python -m venv venv
venv\Scripts\activate

# Linux/macOS
python3 -m venv venv
source venv/bin/activate
```

### 2. Dependências
```bash
pip install -r requirements.txt
# Dev (opcional): pip install -r requirements-dev.txt
```

### 3. Variáveis de Ambiente
```bash
cp .env.example .env
# Edite .env com suas credenciais (ver seção abaixo)
```

### 4. Banco & Migrações
```bash
python manage.py migrate
python manage.py createsuperuser
```

### 5. Servidor Local
```bash
python manage.py runserver
# Loja: http://localhost:8000/
# Admin: http://localhost:8000/admin/
```

---

## ⚙️ Variáveis de Ambiente (`.env`)

Consulte **`.env.example`** para versão documentada completa.

| Variável | Obrigatória | Descrição |
|----------|-------------|-----------|
| `SECRET_KEY` | ✅ | Chave secreta Django (gere com `django.core.management.utils.get_random_secret_key()`) |
| `DEBUG` | ✅ | `True` dev / `False` prod |
| `ALLOWED_HOSTS` | ✅ | CSV: `localhost,127.0.0.1,seudominio.com,.onrender.com` |
| `CSRF_TRUSTED_ORIGINS` | ✅ | CSV: `https://seudominio.com,https://*.onrender.com` |
| `ENVIRONMENT` | ✅ | `development` ou `production` |

### Banco de Dados (Supabase **recomendado**)

| Variável | Pooler (porta 6543) | Direct (porta 5432) | Render PG |
|----------|---------------------|---------------------|-----------|
| `DB_HOST` | `aws-0-xxx.pooler.supabase.com` | `db.xxx.supabase.co` | `dpg-xxx.onrender.com` |
| `DB_PORT` | `6543` | `5432` | `5432` |
| `DB_NAME` | `postgres` | `postgres` | `seu_db` |
| `DB_USER` | `postgres.xxx` | `postgres` | `seu_user` |
| `DB_PASSWORD` | `sua_senha` | `sua_senha` | `sua_senha` |
| `DB_CONN_MAX_AGE` | *(auto: 0)* | *(auto: 600)* | `600` |

> **Detecção automática**: se `DB_HOST` contém `pooler.supabase.com` **e** `DB_PORT=6543`, o Django configura `CONN_MAX_AGE=0`, `DISABLE_SERVER_SIDE_CURSORS=True`, `sslmode=require`.

### Integrações
| Variável | Descrição |
|----------|-----------|
| `MERCADO_PAGO_ACCESS_TOKEN` | Token produção/teste (APP_USR-...) |
| `MERCADO_PAGO_PUBLIC_KEY` | Chave pública (APP_USR-...) |
| `MERCADO_PAGO_WEBHOOK_SECRET` | Segredo HMAC para validar webhooks |
| `SITE_URL` | URL base (ex: `https://seudominio.com`) |
| `MELHOR_ENVIO_TOKEN` | Token API Melhor Envio (sandbox/produção) |
| `CEP_LOJA` | CEP origem para cálculo de frete |
| `CLOUDINARY_CLOUD_NAME/KEY/SECRET` | Credenciais Cloudinary |
| `EMAIL_HOST/PORT/USER/PASSWORD` | SMTP (Gmail: porta 587, TLS) |
| `LOJA_*` | Endereço/referência para retirada na loja |

### Keep-Alive
| Variável | Descrição |
|----------|-----------|
| `APP_HEALTH_URL` | URL completa do health check (ex: `https://seudominio.com/pedidos/health/`) — **usada no GitHub Actions secret** |

---

## 🧪 Testes

```bash
# Todos os testes (171)
python manage.py test

# Por app
python manage.py test pedidos
python manage.py test produtos
python manage.py test carrinho
python manage.py test app

# Classes específicas
python manage.py test pedidos.tests.NovosTestesCriticos
python manage.py test pedidos.tests.HealthCheckTests
python manage.py test pedidos.tests.LiveOrdersTests

# Verboso
python manage.py test -v 2
```

### Cobertura de Testes (Resumo)
| Módulo | Testes | Foco |
|--------|--------|------|
| `NovosTestesCriticos` | 10 | Double-click, estoque sob encomenda/limitado, webhook idempotência/cancel/chargeback, PDF auth, CPF masking |
| `HealthCheckTests` | 2 | `/pedidos/health/` retorna 200 + `database:ok`; público sem auth |
| `LiveOrdersTests` | 7 | Staff only; status relevantes; ordenação; campos JSON; `is_novo_pago` |
| `PedidoTests` | 7 | Webhook aprovado/assinatura inválida/status não aprovado; retirada; PDF |
| `PagamentoSincronizacaoTests` | 6 | Frete/sessão/etapas checkout |
| `App/Produtos/Carrinho/Marketing` | 38 | Auth, catálogo, carrinho, newsletter, etc. |

---

## 🚀 Deploy no Render + Supabase

### 1. Supabase (Banco)
1. Crie projeto em [supabase.com](https://supabase.com)
2. Settings → Database → **Session Pooler** (porta 6543)
3. Copie: Host, Port, Database (`postgres`), User (`postgres.<ref>`), Password

### 2. Render (Web Service)
1. New → Web Service → Conecte repo GitHub
2. Build Command: `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate --noinput`
3. Start Command: `gunicorn site_nick.wsgi:application`
4. Environment Variables → adicione todas do `.env` (use valores do Supabase pooler)
5. **Adicione secret `APP_HEALTH_URL`** no GitHub Actions (Settings → Secrets → Actions)

### 3. Primeira Migração no Supabase
```bash
# No shell do Render (ou local apontando pro Supabase via DATABASE_URL)
python manage.py migrate --noinput
```

### 4. Validação Pós-Deploy
- `https://seudominio.onrender.com/pedidos/health/` → `{"status":"healthy","database":"ok"}`
- `/admin/pedidos/pedido/` → painel "Pedidos ao Vivo" funcional
- GitHub Actions → "Keep-Alive" → Run workflow → ✅ passa

---

## 📄 Licença

MIT License — uso livre para fins educacionais e comerciais.

---

## 👨‍💻 Autor

**Yuri L X Miranda** — Desenvolvedor Full Stack  
🔗 [GitHub](https://github.com/yurilxm) | 📧 mimosdanickpersonalizados@gmail.com

---

> **Mimos da Nick Personalizados** — Produtos únicos, feitos com dedicação, qualidade, carinho e atenção aos detalhes.