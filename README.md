# Mimos da Nick — E-commerce Django

[![Django](https://img.shields.io/badge/Django-6.1-092E20?logo=django&logoColor=white)](https://www.djangoproject.com/)
[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Supabase](https://img.shields.io/badge/Supabase-Ready-3ECF8E?logo=supabase&logoColor=white)](https://supabase.com/)
[![Testes](https://github.com/Yurilxm/Nick_site/actions/workflows/testes.yml/badge.svg?branch=main)](https://github.com/Yurilxm/Nick_site/actions/workflows/testes.yml)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](#-licença)

E-commerce completo para **Mimos da Nick Personalizados** — loja de produtos personalizados artesanais. Desenvolvido com Django 6.1, preparado para produção no **Render** com banco **Supabase (PostgreSQL gerenciado)**, integração **Mercado Pago** (PIX, cartão, boleto), **Melhor Envio** para frete, **Cloudinary** para mídia e **Whitenoise** para estáticos.

---

## ✨ Destaques Técnicos

| Área | Implementação |
|------|---------------|
| **Concorrência & Estoque** | Reserva atômica com `select_for_update()`, modelo flexível: *sob encomenda* (`controlar_estoque=False`) vs *estoque controlado* (`estoque=N`) |
| **Idempotência** | Webhook Mercado Pago com log deduplicado (`select_for_update`); checkout com lock atômico no banco (60s) anti-duplo-clique |
| **Segurança** | HMAC validation no webhook; antifraude no pedido; CPF mascarado (LGPD) no admin/PDF; `@staff_member_required` no painel ao vivo; **Rate limiting** (`django-ratelimit`) em login, checkout, pagamento, webhooks, health check, live orders; **Logging LGPD** com `ScrubSensitiveFilter` (mascara senhas, tokens, CPF, cartões, PII); rate limiting ativo por worker sem Redis e compartilhado com `REDIS_URL` |
| **Observabilidade** | Health check `/pedidos/health/` (`SELECT 1`); GitHub Actions: keep-alive a cada 6 horas e expiração de PIX a cada 30 minutos |
| **Admin em tempo real** | Painel "Pedidos ao Vivo" no changelist do admin — polling 15s via `fetch()`, highlight visual de pedidos novos pagos |
| **Connection Pooling** | Auto-detecta Supabase Pooler (PgBouncer porta 6543): `CONN_MAX_AGE=0`, `DISABLE_SERVER_SIDE_CURSORS=True`, `sslmode=require` |
| **Testes** | Mais de 240 testes (Django TestCase e Playwright), rodados no GitHub a cada push, cobrindo: estoque, webhooks, checkout, PIX, cupom, MFA, permissões, telas de acesso, PDF, health check e live orders |

---

## 🏗 Arquitetura

```
Nick_site/
├── app/                    # Login, perfil, verificação de e-mail e MFA
│   ├── mfa.py              # Segundo fator do admin (view + middleware)
│   └── management/commands/resetar_mfa.py
├── carrinho/               # Carrinho AJAX, frete (Melhor Envio), checkout, retirada
├── pedidos/                # Pedidos, pagamentos, webhooks, PDF, admin live orders
│   ├── services/           # Mercado Pago, antifraude, status do pagamento
│   └── management/commands/expirar_pix.py
├── produtos/               # Catálogo, categorias, estoque flexível, avaliações
├── marketing/              # Newsletter e página Sobre
├── site_nick/              # Settings, storage (Cloudinary), filtro de logs, IP do cliente
├── templates/              # Admin (login, MFA, live orders), e-mails e páginas de erro
├── .github/workflows/      # testes.yml, keep-alive.yml e expirar-pix.yml
├── Dockerfile              # Alternativa ao Render (python:3.14-slim)
├── requirements.txt
├── requirements-dev.txt
├── .env.example            # Variáveis documentadas
├── CLAUDE.md               # Regras do projeto para assistentes de código
└── README.md
```

---

## 🚀 Stack Principal

| Camada | Tecnologia |
|--------|------------|
| **Framework** | Django 6.1 |
| **Banco** | PostgreSQL 16 (Supabase gerenciado / Render) |
| **Pooling** | PgBouncer (Supabase Transaction Pooler) + `CONN_MAX_AGE` adaptativo |
| **Pagamentos** | Mercado Pago SDK (PIX, Cartão, Boleto) + Webhooks HMAC |
| **Frete** | Melhor Envio API (cálculo assíncrono, cache em sessão) |
| **Mídia** | Cloudinary (Storage backend customizado) |
| **Estáticos** | Whitenoise `CompressedManifestStaticFilesStorage` |
| **PDF** | ReportLab (ficha de produção LGPD-compliant) |
| **Email** | SMTP (Gmail) com templates HTML |
| **Rate Limiting** | `django-ratelimit` 4.1.0 (Redis opcional via `REDIS_URL`) |
| **Deploy** | Render (Gunicorn + Whitenoise) + Supabase (DB) |
| **CI/CD** | GitHub Actions (testes a cada push, keep-alive e expiração de PIX); deploy automático do Render a cada push na `main` |

---

## 🔐 Segurança & Compliance

- **LGPD**: CPF mascarado (`***.***.789-00`) no admin Django e PDFs gerados
- **Logging LGPD**: `ScrubSensitiveFilter` em todos os logs — mascara senhas, tokens, CPF, cartões, e-mails, telefones, CEPs, JWTs, segredos Mercado Pago/Cloudinary/Supabase
- **Rate Limiting**: `django-ratelimit` (4.1.0) em endpoints sensíveis — login (10/m IP), envio verificação (5/m IP), checkout/pagamento (20/m user), parcelas (60/m IP), webhook/health check (30/m IP), live orders (120/m user), busca/CEP (20-30/m IP)
- **Webhook Integrity**: Validação HMAC-SHA256 (`MERCADO_PAGO_WEBHOOK_SECRET`) + idempotência por `payment_id`
- **Anti-Fraude**: Service dedicado validando pedido antes de confirmar pagamento
- **Double-Click Protection**: Lock atômico no banco (60s) no checkout — retorna `429` se concorrente
- **Admin Actions**: Transições de status validadas (`STATUS_TRANSICOES_VALIDAS`) + `transaction.atomic()`
- **Headers**: `SECURE_PROXY_SSL_HEADER`, HSTS (1 ano), SSL Redirect, Secure Cookies, `CSRF_COOKIE_HTTPONLY`, CSP mínima (`frame-ancestors`, `object-src`, `base-uri`), Referrer-Policy, `X-Frame-Options: DENY`
- **Auth**: Login por senha **ou** código por e-mail; verificação de e-mail obrigatória; reset de senha com link de uso único válido por 24 horas
- **MFA da equipe**: TOTP obrigatório em `/admin/` e `/pedidos/admin/` em produção. Veja [MFA do painel](#-mfa-do-painel-admin)
- **Login do admin**: a mesma mensagem ("Usuário ou senha incorretos.") para usuário inexistente, senha errada ou conta sem acesso, com limite de 10 tentativas por minuto por IP
- **Expiração de PIX**: 35 min; o Mercado Pago cancela e avisa pelo webhook, e `expirar_pix` (GitHub Actions, secret `TAREFAS_TOKEN`) cobre avisos perdidos
- **Cache/Rate Limit Produção**: sem `REDIS_URL` cada worker conta sozinho; com Redis (Render Key Value) o limite é compartilhado. IP real via `CF-Connecting-IP`

---

## 🔑 MFA do Painel (`/admin/`)

1. Entre em `/admin/` com usuário e senha.
2. No primeiro acesso, leia o QR Code com Google Authenticator, Authy ou similar e digite o código de 6 dígitos.
3. Guarde os **8 códigos de reserva** (há botões para copiar e imprimir). Eles aparecem uma única vez e cada um funciona uma única vez.
4. Nos acessos seguintes, digite o código do aplicativo ou um código de reserva.

Em produção o MFA é sempre exigido. Em desenvolvimento fica desligado; use `ADMIN_MFA=True` para testar.

### Perdeu o celular e os códigos de reserva

`resetar_mfa` remove o segundo fator, e o próximo acesso pede um novo cadastro. A senha não muda. O comando age no banco para o qual o ambiente aponta: com `ENVIRONMENT=development` ele altera só o SQLite local e **não resolve produção**.

No Shell do Render (disponível em planos pagos), basta:

```bash
python manage.py resetar_mfa <usuario>
```

Do seu computador, com as credenciais do Supabase no `.env` (PowerShell):

```powershell
$env:ENVIRONMENT="production"; $env:DEBUG="False"
python manage.py shell -c "from django.conf import settings; print(settings.DATABASES['default']['HOST'])"  # confira: host do Supabase
python manage.py resetar_mfa <usuario>
Remove-Item Env:ENVIRONMENT, Env:DEBUG
```

Confirme antes, por outro canal, que o pedido veio mesmo da pessoa dona da conta.

---

## 📦 Modelo de Estoque Flexível

```python
# produtos/models.py
class Produto(models.Model):
    controlar_estoque = models.BooleanField(default=False)  # True = estoque limitado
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
| **Estoque limitado** | `True` | `N > 0` | Reserva atômica (`select_for_update`); webhook `cancelled`/`charged_back` libera estoque |

---

## 🎟️ Cupons de Desconto

Cadastre e altere em `/admin/` → **Pedidos → Cupons**. A migração `pedidos.0010` cria o `PRIMEIRACOMPRA` (5%, só na primeira compra) anunciado no banner; se ele já existir, nada muda.

| Regra | Comportamento |
|-------|---------------|
| **Cálculo** | Sempre no servidor. O navegador envia apenas o código; o desconto incide sobre os produtos, nunca sobre o frete |
| **Com Pix** | Os 5% do Pix são calculados depois do cupom. Produtos de R$ 100,00 sem frete: R$ 95,00 no cartão e R$ 90,25 no Pix |
| **Uso único** | Uma vez por conta, garantido por uma restrição no banco (`cupom_uma_vez_por_conta`) |
| **Primeira compra** | Recusado para contas com pedido pago, em produção, enviado ou entregue |
| **Visitante** | Pode aplicar, mas a conta é conferida depois do login, que é obrigatório para comprar |
| **Pedido não pago** | Pedido cancelado ou expirado libera o cupom |
| **Troca de pagamento** | Se já havia um Pix com cupom, ele é cancelado no Mercado Pago antes da nova cobrança. Se não for possível cancelar, o cupom não vale na nova |

O limite é por conta: quem criar outra conta com outro e-mail consegue usar o cupom de novo. O pedido guarda `cupom` e `desconto`, e `Pagamento.valor` guarda o valor enviado ao Mercado Pago. Para encerrar uma promoção, desmarque **ativo**; cupom já usado em pedido não pode ser excluído.

---

## 🖼️ Banners da Home no Celular

Cadastre em `/admin/` → **Produtos → Banners da home para celular**, escolhendo qual dos três banners a arte substitui.

- **Arte**: quadrada, 1080 × 1080 px (mínimo 750 × 750), JPG, PNG ou WebP, até 2 MB. O admin recusa outra proporção, para que nada seja cortado nem sobre espaço.
- **Onde aparece**: telas de até 600 px. Nas maiores continua a arte larga (`app/static/imagens/banner1.jpg` a `banner3.jpg`).
- **Sem arte, desativada ou fora do ar**: volta para a arte larga, inteira.
- **Cadastre os três juntos**: misturar arte quadrada e larga faz o carrossel mudar de altura a cada troca.
- **Trocar**: abra o banner e envie outra imagem.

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

### Workflows (GitHub Actions)

| Workflow | Frequência | Secrets do repositório | Função |
|----------|------------|------------------------|--------|
| `testes.yml` | a cada push | nenhum | Confere migrações, roda os testes com navegador e o `check --deploy` |
| `keep-alive.yml` | a cada 6 h | `APP_HEALTH_URL` | Consulta o health check e mantém o Supabase ativo |
| `expirar-pix.yml` | a cada 30 min | `APP_HEALTH_URL`, `TAREFAS_TOKEN` | Cancela PIX vencidos e devolve o estoque |

`TAREFAS_TOKEN` precisa ter o mesmo valor no Render e no GitHub. Os três workflows podem ser executados à mão em **Actions → Run workflow**. O GitHub pode desativar agendamentos de repositórios públicos após 60 dias sem atividade; se isso ocorrer, reative na aba Actions.

**Keep-alive** (`.github/workflows/keep-alive.yml`):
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
| `ENVIRONMENT` | ✅ | `development` ou `production`; qualquer outro valor impede a subida |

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
| `MERCADO_PAGO_WEBHOOK_SECRET` | Segredo HMAC para validar webhooks. **Obrigatório em produção**, veja a nota abaixo |
| `SITE_URL` | URL base (ex: `https://seudominio.com`) |
| `MELHOR_ENVIO_TOKEN` | Token API Melhor Envio (sandbox/produção) |
| `CEP_LOJA` | CEP origem para cálculo de frete |
| `CLOUDINARY_CLOUD_NAME/KEY/SECRET` | Credenciais Cloudinary |
| `EMAIL_HOST/PORT/USER/PASSWORD` | SMTP (Gmail: porta 587, TLS) |
| `LOJA_*` | Endereço/referência para retirada na loja |

> **Webhook do Mercado Pago**: copie a assinatura secreta em *Suas integrações → aplicação → Webhooks* e cadastre no Render como `MERCADO_PAGO_WEBHOOK_SECRET`. A URL é `https://seudominio.com/pedidos/webhook/mercadopago/`. Sem o segredo correto, toda notificação é recusada e a confirmação automática do pagamento pelo webhook não funciona. Depois de configurar, use "Simular notificação" no painel e faça uma compra de teste.

### Segurança e Tarefas
| Variável | Descrição |
|----------|-----------|
| `ADMIN_MFA` | `True` liga o MFA em desenvolvimento; em produção ele é sempre exigido |
| `TAREFAS_TOKEN` | Token longo e aleatório da tarefa `expirar-pix` (igual no Render e no GitHub) |
| `REDIS_URL` | Opcional. Compartilha o rate limit entre workers; sem ela, cada worker conta sozinho |

### Keep-Alive
| Variável | Descrição |
|----------|-----------|
| `APP_HEALTH_URL` | URL completa do health check (ex: `https://seudominio.com/pedidos/health/`) — **usada no GitHub Actions secret** |

---

## 🧪 Testes

```bash
# Todos os testes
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

# Os testes de navegador são pulados sem o Playwright:
# pip install playwright && playwright install chromium
# Para revisar o visual, salve capturas de todas as telas em uma pasta existente:
# CAPTURAS=capturas python manage.py test app.tests_responsivo

# Verboso
python manage.py test -v 2
```

### Cobertura de Testes (Resumo)
| Arquivo | Foco |
|---------|------|
| `app/tests.py` | Login, cadastro, formulários e modelos |
| `app/tests_mfa.py` | Cadastro do MFA, códigos de reserva, bloqueio sem segundo fator, `resetar_mfa` |
| `app/tests_responsivo.py` | Navegador real em 5 larguras (320 a 1440 px): nada estoura a tela, banner inteiro, foto quebrada, totais, gavetas e modal |
| `app/tests_telas.py` | Mensagens do login do admin, link de senha expirado, páginas de erro |
| `pedidos/tests.py` | Webhook, estoque, PDF, health check, pedidos ao vivo |
| `pedidos/tests_fluxos.py` | PIX, cartão, boleto, expiração, e-mail de envio, permissões, rate limit |
| `pedidos/tests_seguranca.py` | Regressões de segurança: frete, pagamento, webhook, códigos, logs |
| `pedidos/tests_revisao.py` | Estoque somado por produto, falha na consulta ao Mercado Pago, cartão em análise, configuração |
| `pedidos/tests_cupom.py` | Cupom: cálculo no servidor, uso único, liberação, valor cobrado |
| `produtos/tests_banner.py` | Arte de celular: cadastro, validação e volta à arte padrão |
| `carrinho/tests.py`, `carrinho/tests_e2e.py` | Carrinho, sincronização do checkout e teste em navegador |
| `produtos/tests.py` | Catálogo e avaliações |

---

## 🚀 Deploy no Render + Supabase

### 1. Supabase (Banco)
1. Crie projeto em [supabase.com](https://supabase.com)
2. Settings → Database → **Transaction Pooler** (porta 6543)
3. Copie: Host, Port, Database (`postgres`), User (`postgres.<ref>`), Password

### 2. Render (Web Service)
1. New → Web Service → Conecte repo GitHub
2. Build Command: `pip install -r requirements.txt && python manage.py migrate && python manage.py collectstatic --noinput`
3. Start Command: `gunicorn site_nick.wsgi:application`
4. Environment Variables → adicione todas do `.env` (use valores do Supabase pooler)
5. **Adicione os secrets `APP_HEALTH_URL` e `TAREFAS_TOKEN`** no GitHub Actions (Settings → Secrets → Actions)

### 3. Migrações
O build command já aplica as migrações a cada deploy. Não é preciso rodar `migrate` à mão. As de cupom (`pedidos.0009`, `pedidos.0010`) e banner (`produtos.0014`) não exigem nenhuma variável nova.

### 4. Validação Pós-Deploy
- `https://seudominio.onrender.com/pedidos/health/` → `{"status":"healthy","database":"ok"}`
- `/admin/pedidos/pedido/` → pede MFA e mostra o painel "Pedidos ao Vivo"
- GitHub Actions → "Keep-Alive / Health Check" e "Expirar PIX vencidos" → Run workflow → ✅ passam
- Mercado Pago → Webhooks → "Simular notificação" → resposta aceita (exige `MERCADO_PAGO_WEBHOOK_SECRET`, **ainda pendente em produção**)
- `/admin/` → confira se há produtos ativos e se o cupom `PRIMEIRACOMPRA` está ativo

---

## 📄 Licença

MIT License — uso livre para fins educacionais e comerciais.

---

## 👨‍💻 Autor

**Yuri L X Miranda** — Desenvolvedor Full Stack  
🔗 [GitHub](https://github.com/yurilxm) | 📧 mimosdanickpersonalizados@gmail.com

---

> **Mimos da Nick Personalizados** — Produtos únicos, feitos com dedicação, qualidade, carinho e atenção aos detalhes.