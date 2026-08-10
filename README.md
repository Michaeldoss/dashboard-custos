# dashboard-custos

Painel único de custo de infraestrutura da Doss Group (e futuramente outras
organizações — a tabela `custos_infra` no Supabase já guarda `org_slug`).

Acesse em `/dashboard`. Dados brutos em `/api/infra` (infraestrutura) e
`/api/consolidado` (agentes de IA: Bruno, Liz).

## Fornecedores automáticos (via API real — configure a variável e funciona sozinho)

| Fornecedor | Variáveis | Onde pegar |
|---|---|---|
| Vercel | `VERCEL_TOKEN`, `VERCEL_TEAM_ID` | vercel.com/account/tokens (token pessoal) + ID do team já usado no CRM |
| Twilio | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | console.twilio.com → página inicial |
| OpenAI | `OPENAI_ADMIN_KEY` | platform.openai.com/settings/organization/admin-keys |
| GitHub | `GITHUB_TOKEN`, `GITHUB_USERNAME` | mesmo tipo de fine-grained token usado nos outros repos |

## Fornecedores manuais (sem API pública de fatura em $ — atualizar 1x/mês)

| Fornecedor | Variável | Onde conferir |
|---|---|---|
| Anthropic | `ANTHROPIC_MANUAL_PROJECTED_USD` | platform.claude.com/cost → "Projeção mensal" (Admin API exige organização Team/Enterprise; conta individual da Doss não tem acesso — confirmado 10/08) |
| Render | `RENDER_MANUAL_PROJECTED_USD` | dashboard.render.com → Billing → "Projected total for [mês]" |
| Supabase (overage) | `SUPABASE_OVERAGE_MANUAL_USD` (base US$25 já vem fixa) | supabase.com/dashboard/org/_/billing |

## Fixos (não precisam de variável, já vêm certos)

- VPS Rollin Host: `VPS_ROLLIN_BRL` (padrão R$69,90)
- n8n: sempre R$0 extra — roda dentro da mesma VPS

## Outras

- `USD_BRL_RATE`: cotação usada pra converter USD→BRL nos cards (padrão 5.10, atualizar de vez em quando)
- `ORG_SLUG`: identifica a organização no histórico salvo (padrão `doss`)
- `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`: mesmas credenciais já usadas pelo Bruno IA, servem pra salvar o histórico diário em `custos_infra`

## Adicionar uma nova organização no futuro

Hoje só roda pra Doss (`org_slug=doss`, fixo no código). Pra rodar pra outra
empresa, a forma mais simples é subir uma segunda instância deste serviço
com `ORG_SLUG` diferente e as credenciais da outra empresa nas variáveis —
sem misturar tokens de clientes diferentes no mesmo processo.
