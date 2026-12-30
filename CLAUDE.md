# CLAUDE.md

E-commerce Django 6.1 (Mimos da Nick). Produção: Render + Supabase PostgreSQL + Cloudinary + Mercado Pago.

## Comandos

```bash
python -m pip install -r requirements.txt   # rode após cada pull: o venv local costuma ficar defasado
python manage.py runserver
python manage.py test                       # tudo
python manage.py test pedidos.tests_seguranca   # regressões da auditoria
python manage.py makemigrations --check --dry-run
```

`test --parallel` quebra com "cannot pickle traceback" quando algum teste falha; rode por app para ver o erro.

Validar configuração de produção sem tocar no banco real (PowerShell):

```powershell
$env:ENVIRONMENT="production"; $env:DEBUG="False"; $env:DB_HOST="localhost"
python manage.py check --deploy
Remove-Item Env:ENVIRONMENT, Env:DEBUG, Env:DB_HOST
```

## Ambientes

- `ENVIRONMENT=development` (padrão): SQLite, rate limiting e MFA desligados (`ADMIN_MFA=True` liga o MFA).
- `ENVIRONMENT=production`: Supabase via Transaction Pooler (porta 6543). Recusa subir com `DEBUG=True`. Qualquer outro valor de `ENVIRONMENT` também impede a subida.
- `check --deploy` avisa (`pedidos.W001`) se faltar `MERCADO_PAGO_WEBHOOK_SECRET` em produção.
- `python manage.py resetar_mfa <usuario>` age no banco do ambiente atual; para produção veja o README. Só com pedido explícito.
- O build do Render aplica as migrações a cada deploy (cupom: `pedidos.0009` e `0010`; banner: `produtos.0014`).
- `MERCADO_PAGO_WEBHOOK_SECRET` ainda pendente em produção (dez/2026): sem ele o webhook recusa toda notificação.
- Nunca rode `migrate`/`flush` com `ENVIRONMENT=production` sem pedido explícito.

## Arquitetura

- `app/`: login por senha ou código, verificação de e-mail, perfil, MFA (`mfa.py`), handler de rate limit.
- `carrinho/`: carrinho, cotação de frete (Melhor Envio), etapa de confirmação.
- `pedidos/`: pagamento, webhook do Mercado Pago, admin, PDF, `/pedidos/health/`.
- `produtos/`, `marketing/`: catálogo, avaliações, newsletter.
- `site_nick/`: settings, storage Cloudinary, filtro de logs, IP do cliente.

- `.github/workflows/`: `testes.yml` (todo push: migrações, testes com navegador e `check --deploy`), keep-alive (6 h) e expiração de PIX (30 min, usa `TAREFAS_TOKEN`).

`templates/admin/login.html`, `admin/mfa.html` e as páginas de erro (`aviso.html`) não herdam de `base.html`; usam `admin/css/custom_login.css`.

Imagem que falha vira `sem-foto.svg` por `app/static/js/imagens.js`. Preço em template usa `|moeda`; ao ler preço da tela em JS, remova o ponto de milhar antes do `parseFloat`.
Mudou CSS ou template da loja: rode `app.tests_responsivo` (precisa do Playwright).

Banner da home: arte larga em `app/static/imagens/`; arte de celular em `BannerCelular` (admin, 1080×1080 px, até 2 MB), com retorno à larga.

O estado do checkout (endereço, frete, tipo de entrega, código do cupom) fica na sessão, não no banco.

## Regras de segurança

- Preço e frete nunca vêm do navegador. Grave frete só por `registrar_frete()` em `carrinho/views.py`.
- Cupom: a sessão guarda só o código. Validade e desconto saem de `pedidos/services/cupom_service.py`, e `criar_pedido()` confere de novo dentro da transação. Desconto só sobre produtos. `PRIMEIRACOMPRA` (5%) nasce na migração `pedidos.0010`.
- Total do pedido = produtos - `desconto` + frete. Para exibir o que foi cobrado use `pedido.valor_cobrado` (inclui os 5% do Pix); para o frete, `pedido.valor_frete`.
- Estoque se confere pela soma do produto no carrinho, não por linha: personalizações diferentes ocupam linhas separadas.
- Webhook: erro na consulta ao Mercado Pago responde 500, para ele reenviar. Só pagamento que não existe (404) ou sem registro local responde 200.
- Pedido não pago que falha deve passar por `cancelar_pedido_sem_pagamento()`, que devolve o estoque uma única vez.
- Para IP use `site_nick.client_ip.obter_ip`; `REMOTE_ADDR` no Render é o proxy.
- Redirecione para URL do usuário só com `_destino_seguro()` em `app/views.py`.
- Logs: sem e-mail, CPF, tokens ou resposta bruta do gateway. Eventos de segurança vão para o logger `app.security`.
- Consultas por ID em views de cliente filtram por `usuario=request.user`.
- Em JS, dados de cliente entram por `textContent` ou `esc()`, nunca direto em `innerHTML`.
- Campo novo não nulo: use `db_default` para que o código antigo continue funcionando durante deploy e rollback.

- Erro no login do admin usa uma única mensagem para qualquer motivo; não revele se a conta existe.
- Status vindo do Mercado Pago só muda pedido/pagamento/estoque por `aplicar_status_mercadopago()`.
- Ação em massa no admin precisa de `@admin.action(permissions=["change"])`.
- Área nova de equipe deve ficar sob `/admin/` ou `/pedidos/admin/` para exigir MFA (`app/mfa.py`).

## Git

Trabalhe em branch com nome em português (ex.: `seguranca/mfa-admin`). Não faça push nem merge na `main` sem confirmação: ela dispara deploy no Render.
O repositório é público. Não publique diagnósticos de falhas ainda abertas (`AUDITORIA.md` é local).
