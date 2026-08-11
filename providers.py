"""
Um fetcher por fornecedor de infraestrutura. Cada um devolve o mesmo
formato, pra caber igual no dashboard e na tabela custos_infra:

{
  "status": "online" | "erro" | "nao_configurado",
  "tipo_coleta": "auto" | "manual",
  "hoje_usd": float | None,
  "ultimos_7d_usd": float | None,
  "ultimos_30d_usd": float | None,
  "projecao_mensal_usd": float | None,
  "detalhe": {...} ou None,
}

Fornecedores SEM api publica de fatura em $ (Render, Supabase overage)
usam valor MANUAL, configurado por env var -- ninguem finge que isso
vem de uma API que nao existe.
"""
import os
import logging
from datetime import datetime, timedelta, timezone

import httpx

logger = logging.getLogger(__name__)

USD_BRL = float(os.getenv("USD_BRL_RATE", "5.10"))


def _vazio(status="nao_configurado", tipo_coleta="auto"):
    return {
        "status": status,
        "tipo_coleta": tipo_coleta,
        "hoje_usd": None,
        "ultimos_7d_usd": None,
        "ultimos_30d_usd": None,
        "projecao_mensal_usd": None,
        "detalhe": None,
    }


def _projetar(usd_30d: float, dias_decorridos: int) -> float:
    if dias_decorridos <= 0:
        return usd_30d
    return round((usd_30d / dias_decorridos) * 30, 2)


# ---------------------------------------------------------------------------
# ANTHROPIC — Admin API (Usage & Cost), conta inteira (nao so um agente)
# https://docs.claude.com/en/api/admin-api/usage-cost/get-cost-report
# Precisa de uma Admin API Key (comeca com sk-ant-admin...), diferente da
# chave normal usada pelo Bruno pra conversar. Confirmado 10/08: a conta
# da Doss TEM acesso a essa tela (platform.claude.com/settings/admin-keys),
# ao contrario do que pesquisa anterior sugeria.
# ---------------------------------------------------------------------------
async def fetch_anthropic() -> dict:
    key = os.getenv("ANTHROPIC_ADMIN_KEY", "")
    if not key:
        return _vazio()
    try:
        hoje = datetime.now(timezone.utc).date()
        inicio_30d = hoje - timedelta(days=30)
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                "https://api.anthropic.com/v1/organizations/cost_report",
                headers={
                    "x-api-key": key,
                    "anthropic-version": "2023-06-01",
                },
                params={
                    "starting_at": inicio_30d.isoformat() + "T00:00:00Z",
                    "ending_at": hoje.isoformat() + "T23:59:59Z",
                    "group_by[]": "description",
                },
            )
        if r.status_code != 200:
            logger.warning("Anthropic cost API status %s: %s", r.status_code, r.text[:300])
            return {**_vazio(status="erro"), "detalhe": {"erro_http": r.status_code, "erro_body": r.text[:300]}}

        data = r.json()
        total_30d = 0.0
        total_7d = 0.0
        total_hoje = 0.0
        por_dia = {}

        def _acumular(payload):
            nonlocal total_30d, total_7d, total_hoje
            for bucket in payload.get("data", []):
                data_bucket = bucket.get("starting_at", "")[:10]
                # A API devolve "amount" em CENTAVOS (menor unidade de USD),
                # nao em dolares -- confirmado na doc oficial ("reported as
                # decimal strings in lowest units (cents)"). Sem dividir por
                # 100 aqui, o total sai 100x maior que o real.
                custo_bucket = sum(
                    float(item.get("amount", 0) or 0) / 100
                    for item in bucket.get("results", [])
                )
                por_dia[data_bucket] = por_dia.get(data_bucket, 0.0) + custo_bucket
                total_30d += custo_bucket
                if data_bucket == hoje.isoformat():
                    total_hoje += custo_bucket
                if data_bucket >= (hoje - timedelta(days=7)).isoformat():
                    total_7d += custo_bucket

        _acumular(data)
        # A API pagina em blocos de ~7 dias -- segue next_page ate acabar.
        pagina_atual = data
        paginas_seguidas = 0
        while pagina_atual.get("has_more") and paginas_seguidas < 10:
            async with httpx.AsyncClient(timeout=15) as client:
                r2 = await client.get(
                    "https://api.anthropic.com/v1/organizations/cost_report",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                    params={
                        "starting_at": inicio_30d.isoformat() + "T00:00:00Z",
                        "ending_at": hoje.isoformat() + "T23:59:59Z",
                        "group_by[]": "description",
                        "page": pagina_atual["next_page"],
                    },
                )
            if r2.status_code != 200:
                break
            pagina_atual = r2.json()
            _acumular(pagina_atual)
            paginas_seguidas += 1

        return {
            "status": "online",
            "tipo_coleta": "auto",
            "hoje_usd": round(total_hoje, 4),
            "ultimos_7d_usd": round(total_7d, 4),
            "ultimos_30d_usd": round(total_30d, 4),
            "projecao_mensal_usd": _projetar(total_7d, 7),
            "detalhe": {"por_dia": por_dia},
        }
    except Exception as exc:
        logger.exception("Erro Anthropic cost API: %s", exc)
        return {**_vazio(status="erro"), "detalhe": {"excecao": str(exc)[:300]}}


# ---------------------------------------------------------------------------
# VERCEL — Billing charges API (FOCUS format)
# https://vercel.com/docs/rest-api reference: GET /v1/billing/charges
# Precisa de um token pessoal (Settings > Tokens) com acesso ao team.
# ---------------------------------------------------------------------------
async def fetch_vercel() -> dict:
    token = os.getenv("VERCEL_TOKEN", "")
    team_id = os.getenv("VERCEL_TEAM_ID", "")
    if not token or not team_id:
        return _vazio()
    try:
        hoje = datetime.now(timezone.utc).date()
        inicio_mes = hoje.replace(day=1)
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                "https://api.vercel.com/v1/billing/charges",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "teamId": team_id,
                    "from": inicio_mes.isoformat(),
                    "to": hoje.isoformat(),
                },
            )
        if r.status_code == 404 and "costs_not_found" in r.text:
            return {
                "status": "online",
                "tipo_coleta": "auto",
                "hoje_usd": None, "ultimos_7d_usd": None,
                "ultimos_30d_usd": 0.0,
                "projecao_mensal_usd": 0.0,
                "detalhe": {"nota": "Sem cobranças ainda (conta em Hobby). Some sozinho quando o upgrade pra Pro for concluído."},
            }
        if r.status_code != 200:
            logger.warning("Vercel billing API status %s: %s", r.status_code, r.text[:300])
            return _vazio(status="erro")

        data = r.json()
        total_mes = sum(float(c.get("amount", 0) or 0) for c in data.get("charges", []))
        dias_decorridos = max((hoje - inicio_mes).days, 1)

        return {
            "status": "online",
            "tipo_coleta": "auto",
            "hoje_usd": None,
            "ultimos_7d_usd": None,
            "ultimos_30d_usd": round(total_mes, 2),
            "projecao_mensal_usd": _projetar(total_mes, dias_decorridos),
            "detalhe": {"cobrancas": len(data.get("charges", []))},
        }
    except Exception as exc:
        logger.exception("Erro Vercel billing API: %s", exc)
        return _vazio(status="erro")


# ---------------------------------------------------------------------------
# TWILIO — Usage Records API
# https://www.twilio.com/docs/usage/api/usage-record
# ---------------------------------------------------------------------------
async def fetch_twilio() -> dict:
    sid = os.getenv("TWILIO_ACCOUNT_SID", "")
    token = os.getenv("TWILIO_AUTH_TOKEN", "")
    if not sid or not token:
        return _vazio()
    try:
        async with httpx.AsyncClient(timeout=15, auth=(sid, token)) as client:
            r_mes = await client.get(
                f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Usage/Records/ThisMonth.json"
            )
            r_hoje = await client.get(
                f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Usage/Records/Today.json"
            )
        if r_mes.status_code != 200:
            logger.warning("Twilio usage API status %s: %s", r_mes.status_code, r_mes.text[:300])
            return _vazio(status="erro")

        registros_mes = r_mes.json().get("usage_records", [])
        registros_hoje = r_hoje.json().get("usage_records", []) if r_hoje.status_code == 200 else []
        total_mes = round(sum(float(x.get("price", 0) or 0) for x in registros_mes) * -1, 4) + 0.0
        total_hoje = round(sum(float(x.get("price", 0) or 0) for x in registros_hoje) * -1, 4) + 0.0

        hoje = datetime.now(timezone.utc).date()
        dias_decorridos = max(hoje.day, 1)

        return {
            "status": "online",
            "tipo_coleta": "auto",
            "hoje_usd": round(total_hoje, 4),
            "ultimos_7d_usd": None,
            "ultimos_30d_usd": round(total_mes, 2),
            "projecao_mensal_usd": _projetar(total_mes, dias_decorridos),
            "detalhe": {"categorias": len(registros_mes)},
        }
    except Exception as exc:
        logger.exception("Erro Twilio usage API: %s", exc)
        return _vazio(status="erro")


# ---------------------------------------------------------------------------
# OPENAI — Usage & Costs API (precisa de Admin key da org, nao a key normal)
# https://platform.openai.com/docs/api-reference/usage
# ---------------------------------------------------------------------------
async def fetch_openai() -> dict:
    key = os.getenv("OPENAI_ADMIN_KEY", "")
    if not key:
        return _vazio()
    try:
        hoje = datetime.now(timezone.utc)
        inicio_30d = int((hoje - timedelta(days=30)).timestamp())
        params = {"start_time": inicio_30d, "bucket_width": "1d", "limit": 31}

        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                "https://api.openai.com/v1/organization/costs",
                headers={"Authorization": f"Bearer {key}"},
                params=params,
            )
        if r.status_code != 200:
            logger.warning("OpenAI costs API status %s: %s", r.status_code, r.text[:300])
            return {**_vazio(status="erro"), "detalhe": {"erro_http": r.status_code, "erro_body": r.text[:300]}}

        total_30d = 0.0
        total_hoje = 0.0
        total_7d = 0.0
        hoje_ts = hoje.date().isoformat()
        sete_dias_atras = (hoje - timedelta(days=7)).date().isoformat()

        def _acumular(payload):
            nonlocal total_30d, total_hoje, total_7d
            for bucket in payload.get("data", []):
                data_bucket = datetime.fromtimestamp(bucket.get("start_time", 0), tz=timezone.utc).date().isoformat()
                custo_bucket = sum(
                    float(item.get("amount", {}).get("value", 0) or 0) for item in bucket.get("results", [])
                )
                total_30d += custo_bucket
                if data_bucket == hoje_ts:
                    total_hoje += custo_bucket
                if data_bucket >= sete_dias_atras:
                    total_7d += custo_bucket

        data = r.json()
        _acumular(data)
        # Mesma paginacao que a Anthropic precisou -- sem isso, so pega os
        # primeiros ~7 dias e o resto do periodo fica de fora do total.
        pagina_atual = data
        paginas_seguidas = 0
        while pagina_atual.get("has_more") and paginas_seguidas < 10:
            p2 = dict(params)
            p2["page"] = pagina_atual["next_page"]
            async with httpx.AsyncClient(timeout=15) as client:
                r2 = await client.get(
                    "https://api.openai.com/v1/organization/costs",
                    headers={"Authorization": f"Bearer {key}"},
                    params=p2,
                )
            if r2.status_code != 200:
                break
            pagina_atual = r2.json()
            _acumular(pagina_atual)
            paginas_seguidas += 1

        return {
            "status": "online",
            "tipo_coleta": "auto",
            "hoje_usd": round(total_hoje, 4),
            "ultimos_7d_usd": round(total_7d, 4),
            "ultimos_30d_usd": round(total_30d, 4),
            "projecao_mensal_usd": _projetar(total_7d, 7),
            "detalhe": None,
        }
    except Exception as exc:
        logger.exception("Erro OpenAI costs API: %s", exc)
        return {**_vazio(status="erro"), "detalhe": {"excecao": str(exc)[:300]}}


# ---------------------------------------------------------------------------
# GITHUB — REST API de billing (funciona pra Enterprise/org paga; conta
# pessoal free normalmente retorna 0 ou 404 -- tratamos como R$0 esperado)
# https://docs.github.com/en/rest/billing
# ---------------------------------------------------------------------------
async def fetch_github() -> dict:
    token = os.getenv("GITHUB_TOKEN", "")
    user = os.getenv("GITHUB_USERNAME", "Michaeldoss")
    if not token:
        return _vazio()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"https://api.github.com/users/{user}/settings/billing/actions",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                },
            )
        if r.status_code in (403, 404):
            # 404 = conta free sem billing de Actions habilitado.
            # 403 = fine-grained token sem o escopo de conta "Plan" marcado
            # (permissao separada de permissao de repositorio). Nos dois
            # casos, pra conta pessoal free, o custo real e R$0 mesmo.
            return {
                "status": "online", "tipo_coleta": "auto",
                "hoje_usd": 0.0, "ultimos_7d_usd": 0.0, "ultimos_30d_usd": 0.0,
                "projecao_mensal_usd": 0.0,
                "detalhe": {"nota": "Conta free, sem cobranca de Actions/billing detectada"},
            }
        if r.status_code != 200:
            return _vazio(status="erro")
        data = r.json()
        total_minutos_usd = float(data.get("total_minutes_used", 0) or 0) * 0.008  # aprox Linux
        return {
            "status": "online", "tipo_coleta": "auto",
            "hoje_usd": None, "ultimos_7d_usd": None,
            "ultimos_30d_usd": round(total_minutos_usd, 2),
            "projecao_mensal_usd": round(total_minutos_usd, 2),
            "detalhe": data,
        }
    except Exception as exc:
        logger.exception("Erro GitHub billing API: %s", exc)
        return _vazio(status="erro")


# ---------------------------------------------------------------------------
# SUPABASE — nao existe endpoint publico que devolva "$ da fatura atual".
# get_organization (Management API) so devolve o nome do plano. Custo real
# = base do plano (conhecida) + overage (so aparece no painel). Por isso
# tratamos a BASE como semi-auto (sabida) e o restante como manual.
# ---------------------------------------------------------------------------
async def fetch_supabase() -> dict:
    base_usd = float(os.getenv("SUPABASE_BASE_PLAN_USD", "25.00"))
    overage_manual_usd = float(os.getenv("SUPABASE_OVERAGE_MANUAL_USD", "0"))
    total = base_usd + overage_manual_usd
    return {
        "status": "online",
        "tipo_coleta": "manual",
        "hoje_usd": None,
        "ultimos_7d_usd": None,
        "ultimos_30d_usd": round(total, 2),
        "projecao_mensal_usd": round(total, 2),
        "detalhe": {
            "base_plano_usd": base_usd,
            "overage_manual_usd": overage_manual_usd,
            "nota": "Supabase nao tem API publica de fatura em $. Base do plano Pro (US$25) e fixa; "
                    "atualize SUPABASE_OVERAGE_MANUAL_USD todo mes olhando supabase.com/dashboard/org/_/billing",
        },
    }


# ---------------------------------------------------------------------------
# RENDER — API publica so cobre servicos/deploys, nao fatura em $.
# Valor manual, atualizado 1x/mes olhando o painel de billing.
# ---------------------------------------------------------------------------
async def fetch_render() -> dict:
    # Padrao baseado no "Projected total for August" visto no painel do
    # Render em 10/08/2026. Sobrescreva via RENDER_MANUAL_PROJECTED_USD
    # quando o valor do mes mudar -- Render nao tem API publica de fatura.
    manual_usd = os.getenv("RENDER_MANUAL_PROJECTED_USD", "49.10")
    valor = float(manual_usd)
    return {
        "status": "online",
        "tipo_coleta": "manual",
        "hoje_usd": None,
        "ultimos_7d_usd": None,
        "ultimos_30d_usd": None,
        "projecao_mensal_usd": round(valor, 2),
        "detalhe": {
            "nota": "Render nao tem API publica de fatura em $. Atualize RENDER_MANUAL_PROJECTED_USD "
                    "todo mes olhando dashboard.render.com > Billing > Projected total.",
        },
    }


# ---------------------------------------------------------------------------
# VPS ROLLIN HOST — fixo, sem API (nem existe API de billing pra VPS simples)
# N8N — roda dentro da mesma VPS, custo adicional = 0.
# ---------------------------------------------------------------------------
async def fetch_vps_rollin() -> dict:
    valor_brl = float(os.getenv("VPS_ROLLIN_BRL", "69.90"))
    valor_usd = round(valor_brl / USD_BRL, 2)
    return {
        "status": "online",
        "tipo_coleta": "manual",
        "hoje_usd": None,
        "ultimos_7d_usd": None,
        "ultimos_30d_usd": valor_usd,
        "projecao_mensal_usd": valor_usd,
        "detalhe": {"custo_brl_fixo": valor_brl, "nota": "Plano fixo Rollin Host Lite 10, sem uso variavel"},
    }


async def fetch_n8n() -> dict:
    return {
        "status": "online",
        "tipo_coleta": "manual",
        "hoje_usd": None,
        "ultimos_7d_usd": None,
        "ultimos_30d_usd": 0.0,
        "projecao_mensal_usd": 0.0,
        "detalhe": {"nota": "Roda dentro da VPS Rollin (Docker Compose) -- custo ja contado la, nao soma aqui"},
    }


PROVIDERS = {
    "anthropic": ("Anthropic (conta inteira)", fetch_anthropic),
    "vercel": ("Vercel", fetch_vercel),
    "render": ("Render", fetch_render),
    "supabase": ("Supabase", fetch_supabase),
    "twilio": ("Twilio", fetch_twilio),
    "openai": ("OpenAI", fetch_openai),
    "vps_rollin": ("VPS Rollin Host", fetch_vps_rollin),
    "n8n": ("n8n (na VPS)", fetch_n8n),
    "github": ("GitHub", fetch_github),
}
