"""
Dashboard Central de Custos — consolida agentes de IA (Bruno, Liz, ...)
e infraestrutura (Vercel, Render, Supabase, Anthropic, Twilio, OpenAI,
VPS, n8n, GitHub). Guarda historico diario em custos_infra (Supabase),
ja separado por org_slug para quando existir mais de uma empresa.
"""

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import httpx
import asyncio
import logging
import os
from datetime import date

from providers import PROVIDERS, USD_BRL

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Dashboard de Custos — Doss Group")

ORG_SLUG = os.getenv("ORG_SLUG", "doss")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

# ---------------------------------------------------------------------------
# CADASTRO DE AGENTES — adicionar uma linha aqui para cada novo agente.
# Cada agente precisa ter o endpoint GET /api/usage-data exposto, no mesmo
# formato que o Bruno ja expoe.
# ---------------------------------------------------------------------------
AGENTES = {
    "bruno": {
        "nome": "Bruno (Doss Group)",
        "url": "https://bruno-ia.onrender.com/api/usage-data",
    },
    "liz": {
        "nome": "Liz (So Revendo)",
        "url": "https://liz-sorevendo.onrender.com/api/usage-data",
    },
    # Adicionar novos agentes aqui:
    # "novo_agente": {
    #     "nome": "Nome do Cliente",
    #     "url": "https://novo-agente.onrender.com/api/usage-data",
    # },
}


async def _buscar_dados_agente(chave: str, info: dict) -> dict:
    """Busca dados de um agente especifico. Falha graciosamente se o agente estiver offline."""
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(info["url"])
            if r.status_code == 200:
                data = r.json()
                data["_status"] = "online"
                data["_nome"] = info["nome"]
                return {chave: data}
            else:
                return {chave: {"_status": "erro", "_nome": info["nome"], "_codigo": r.status_code}}
    except Exception as e:
        logger.warning(f"Agente '{chave}' offline ou inacessivel: {e}")
        return {chave: {"_status": "offline", "_nome": info["nome"], "_erro": str(e)}}


async def _persistir_infra(fornecedor: str, resultado: dict) -> None:
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        return
    if resultado.get("status") != "online":
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                f"{SUPABASE_URL}/rest/v1/custos_infra",
                headers={
                    "apikey": SUPABASE_SERVICE_ROLE_KEY,
                    "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                    "Content-Type": "application/json",
                    "Prefer": "resolution=merge-duplicates",
                },
                json={
                    "org_slug": ORG_SLUG,
                    "fornecedor": fornecedor,
                    "tipo_coleta": resultado.get("tipo_coleta", "auto"),
                    "data_referencia": date.today().isoformat(),
                    "custo_hoje_usd": resultado.get("hoje_usd"),
                    "custo_7d_usd": resultado.get("ultimos_7d_usd"),
                    "custo_30d_usd": resultado.get("ultimos_30d_usd"),
                    "projecao_mensal_usd": resultado.get("projecao_mensal_usd"),
                    "detalhe": resultado.get("detalhe"),
                },
            )
    except Exception as exc:
        logger.warning("Falha ao persistir custo de %s: %s", fornecedor, exc)


@app.get("/api/infra")
async def infra():
    """Busca custo de todos os fornecedores de infra em paralelo, salva
    snapshot do dia no Supabase, e retorna consolidado em USD e BRL."""
    chaves = list(PROVIDERS.keys())
    resultados = await asyncio.gather(*[PROVIDERS[k][1]() for k in chaves])

    dados = {}
    total_projecao_usd = 0.0
    for chave, (nome, _fn), resultado in zip(chaves, PROVIDERS.values(), resultados):
        resultado["_nome"] = nome
        dados[chave] = resultado
        if resultado.get("projecao_mensal_usd"):
            total_projecao_usd += resultado["projecao_mensal_usd"]
        asyncio.create_task(_persistir_infra(chave, resultado))

    return {
        "org_slug": ORG_SLUG,
        "fornecedores": dados,
        "totais": {
            "projecao_mensal_usd": round(total_projecao_usd, 2),
            "projecao_mensal_brl": round(total_projecao_usd * USD_BRL, 2),
            "usd_brl_usado": USD_BRL,
        },
    }


@app.get("/")
def health_check():
    return {"status": "online", "system": "Dashboard Central de Custos"}


@app.get("/api/consolidado")
async def consolidado():
    """Busca dados de todos os agentes em paralelo e retorna consolidado."""
    resultados = await asyncio.gather(*[
        _buscar_dados_agente(chave, info) for chave, info in AGENTES.items()
    ])

    dados_agentes = {}
    for r in resultados:
        dados_agentes.update(r)

    # Totais consolidados (soma de todos os agentes online)
    total_hoje = 0.0
    total_7d = 0.0
    total_30d = 0.0
    total_projecao = 0.0

    for chave, dados in dados_agentes.items():
        if dados.get("_status") != "online":
            continue
        total_hoje += dados.get("hoje", {}).get("custo_usd", 0) or 0
        total_7d += dados.get("ultimos_7_dias", {}).get("custo_usd", 0) or 0
        total_30d += dados.get("ultimos_30_dias", {}).get("custo_usd", 0) or 0
        total_projecao += dados.get("projecao_mensal_usd", 0) or 0

    return {
        "agentes": dados_agentes,
        "totais": {
            "hoje_usd": round(total_hoje, 4),
            "ultimos_7_dias_usd": round(total_7d, 4),
            "ultimos_30_dias_usd": round(total_30d, 4),
            "projecao_mensal_usd": round(total_projecao, 2),
        },
    }


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    return HTMLResponse(content=DASHBOARD_HTML)


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dashboard Central de Custos</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
  @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Syne:wght@400;600;700;800&display=swap');

  :root {
    --bg: #0a0a0f;
    --surface: #111118;
    --surface2: #1a1a26;
    --border: #2a2a3a;
    --accent: #00e5ff;
    --green: #00ff87;
    --yellow: #ffd60a;
    --red: #ff4757;
    --text: #e8e8f0;
    --muted: #6b6b80;
    --font-display: 'Syne', sans-serif;
    --font-mono: 'JetBrains Mono', monospace;
  }

  * { margin: 0; padding: 0; box-sizing: border-box; }

  body {
    background: var(--bg);
    color: var(--text);
    font-family: var(--font-mono);
    min-height: 100vh;
  }

  .container {
    max-width: 1400px;
    margin: 0 auto;
    padding: 24px;
  }

  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 32px;
    padding-bottom: 24px;
    border-bottom: 1px solid var(--border);
  }

  .header h1 {
    font-family: var(--font-display);
    font-size: 22px;
    font-weight: 800;
  }
  .header h1 span { color: var(--accent); }

  .badge-live {
    padding: 4px 12px;
    border-radius: 100px;
    font-size: 11px;
    font-weight: 600;
    background: rgba(0,255,135,0.1);
    border: 1px solid rgba(0,255,135,0.3);
    color: var(--green);
  }

  .last-update { font-size: 11px; color: var(--muted); margin-left: 12px; }

  .totais-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 12px;
    margin-bottom: 32px;
  }

  .kpi-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 20px;
    position: relative;
  }
  .kpi-card::before {
    content: '';
    position: absolute;
    top: 0; left: 0; right: 0;
    height: 2px;
    background: var(--accent);
  }
  .kpi-label { font-size: 10px; text-transform: uppercase; letter-spacing: 1px; color: var(--muted); margin-bottom: 8px; }
  .kpi-value { font-family: var(--font-display); font-size: 32px; font-weight: 800; color: var(--accent); }

  .agentes-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
    gap: 16px;
  }

  .section-title {
    font-family: var(--font-display);
    font-size: 14px;
    text-transform: uppercase;
    letter-spacing: 1px;
    color: var(--muted);
    margin: 32px 0 14px;
  }

  .infra-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 12px;
  }

  .infra-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
  }
  .infra-header {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 10px;
  }
  .infra-nome { font-weight: 700; font-size: 13px; }
  .badge-tipo {
    font-size: 9px; text-transform: uppercase; letter-spacing: 0.5px;
    padding: 2px 8px; border-radius: 100px; font-weight: 600;
  }
  .badge-auto { background: rgba(0,255,135,0.12); color: var(--green); border: 1px solid rgba(0,255,135,0.3); }
  .badge-manual { background: rgba(255,214,10,0.12); color: var(--yellow); border: 1px solid rgba(255,214,10,0.3); }
  .infra-valor { font-family: var(--font-display); font-size: 22px; font-weight: 800; }
  .infra-valor-brl { font-size: 11px; color: var(--muted); margin-top: 2px; }
  .infra-nota { font-size: 10px; color: var(--muted); margin-top: 8px; line-height: 1.4; }

  .agente-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 24px;
  }

  .agente-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 16px;
  }

  .agente-nome { font-family: var(--font-display); font-size: 16px; font-weight: 700; }

  .status-dot {
    width: 8px; height: 8px; border-radius: 50%;
    display: inline-block; margin-right: 6px;
  }
  .status-online { background: var(--green); box-shadow: 0 0 6px var(--green); }
  .status-offline { background: var(--red); }

  .agente-stats {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 10px;
  }

  .stat-mini {
    background: var(--surface2);
    border-radius: 8px;
    padding: 10px 12px;
  }
  .stat-mini-label { font-size: 9px; text-transform: uppercase; color: var(--muted); margin-bottom: 4px; }
  .stat-mini-value { font-size: 16px; font-weight: 700; color: var(--text); }

  .servicos-breakdown {
    margin-top: 14px;
    padding-top: 14px;
    border-top: 1px solid var(--border);
    font-size: 11px;
    color: var(--muted);
  }
  .servico-linha {
    display: flex;
    justify-content: space-between;
    padding: 4px 0;
  }

  .loading {
    display: flex; align-items: center; justify-content: center;
    height: 100px; color: var(--muted); gap: 8px;
  }
  .spinner {
    width: 18px; height: 18px;
    border: 2px solid var(--border);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>Dashboard Central de <span>Custos</span></h1>
    <div>
      <span class="badge-live">● Live</span>
      <span class="last-update" id="last-update">Carregando...</span>
    </div>
  </div>

  <div class="totais-grid" id="totais-grid">
    <div class="loading"><div class="spinner"></div></div>
  </div>

  <h2 class="section-title">Agentes de IA</h2>
  <div class="agentes-grid" id="agentes-grid">
    <div class="loading"><div class="spinner"></div></div>
  </div>

  <h2 class="section-title">Infraestrutura (Doss Group)</h2>
  <div class="totais-grid" id="infra-totais">
    <div class="loading"><div class="spinner"></div></div>
  </div>
  <div class="infra-grid" id="infra-grid">
    <div class="loading"><div class="spinner"></div></div>
  </div>
</div>

<script>
function fmt(v) { return '$' + (v || 0).toFixed(4); }

async function loadData() {
  try {
    const res = await fetch('/api/consolidado');
    const d = await res.json();

    document.getElementById('last-update').textContent = 'Atualizado: ' + new Date().toLocaleTimeString('pt-BR');

    document.getElementById('totais-grid').innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Hoje (todos agentes)</div>
        <div class="kpi-value">${fmt(d.totais.hoje_usd)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Últimos 7 dias</div>
        <div class="kpi-value">${fmt(d.totais.ultimos_7_dias_usd)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Últimos 30 dias</div>
        <div class="kpi-value">${fmt(d.totais.ultimos_30_dias_usd)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Projeção mensal</div>
        <div class="kpi-value">${fmt(d.totais.projecao_mensal_usd)}</div>
      </div>
    `;

    let agentesHtml = '';
    for (const [chave, ag] of Object.entries(d.agentes)) {
      const online = ag._status === 'online';
      const statusClass = online ? 'status-online' : 'status-offline';
      const statusTexto = online ? 'Online' : (ag._status === 'offline' ? 'Offline' : 'Erro');

      let servicosHtml = '';
      if (online && ag.por_servico_30d) {
        for (const [servico, info] of Object.entries(ag.por_servico_30d)) {
          servicosHtml += `<div class="servico-linha"><span>${servico}</span><span>${fmt(info.custo)} (${info.chamadas}x)</span></div>`;
        }
      }

      agentesHtml += `
        <div class="agente-card">
          <div class="agente-header">
            <div class="agente-nome"><span class="status-dot ${statusClass}"></span>${ag._nome}</div>
          </div>
          ${online ? `
            <div class="agente-stats">
              <div class="stat-mini">
                <div class="stat-mini-label">Hoje</div>
                <div class="stat-mini-value">${fmt(ag.hoje?.custo_usd)}</div>
              </div>
              <div class="stat-mini">
                <div class="stat-mini-label">7 dias</div>
                <div class="stat-mini-value">${fmt(ag.ultimos_7_dias?.custo_usd)}</div>
              </div>
              <div class="stat-mini">
                <div class="stat-mini-label">30 dias</div>
                <div class="stat-mini-value">${fmt(ag.ultimos_30_dias?.custo_usd)}</div>
              </div>
              <div class="stat-mini">
                <div class="stat-mini-label">Projeção mês</div>
                <div class="stat-mini-value">${fmt(ag.projecao_mensal_usd)}</div>
              </div>
            </div>
            <div class="servicos-breakdown">${servicosHtml || 'Sem dados de serviço ainda'}</div>
          ` : `<div style="color:var(--muted); font-size:12px; padding:20px 0;">Agente ${statusTexto.toLowerCase()} — sem dados disponíveis</div>`}
        </div>
      `;
    }
    document.getElementById('agentes-grid').innerHTML = agentesHtml;

  } catch(e) {
    console.error(e);
  }
}

loadData();
setInterval(loadData, 60000);

function fmtBRL(v) { return 'R$ ' + (v || 0).toFixed(2).replace('.', ','); }

async function loadInfra() {
  try {
    const res = await fetch('/api/infra');
    const d = await res.json();

    document.getElementById('infra-totais').innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Projeção mensal (infra, USD)</div>
        <div class="kpi-value">${fmt(d.totais.projecao_mensal_usd)}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Projeção mensal (infra, BRL)</div>
        <div class="kpi-value">${fmtBRL(d.totais.projecao_mensal_brl)}</div>
      </div>
    `;

    let html = '';
    for (const [chave, f] of Object.entries(d.fornecedores)) {
      const configurado = f.status !== 'nao_configurado';
      const badge = f.tipo_coleta === 'manual'
        ? '<span class="badge-tipo badge-manual">Manual</span>'
        : '<span class="badge-tipo badge-auto">Auto</span>';
      const valorUsd = f.projecao_mensal_usd;
      const valorBrl = valorUsd != null ? valorUsd * d.totais.usd_brl_usado : null;

      html += `
        <div class="infra-card">
          <div class="infra-header">
            <div class="infra-nome">${f._nome}</div>
            ${badge}
          </div>
          ${configurado ? `
            <div class="infra-valor">${valorUsd != null ? fmt(valorUsd).replace('.', ',').replace(/(\\d)(?=(\\d{3})+,)/g, '$1.').replace('$','$') : '—'}</div>
            <div class="infra-valor-brl">${valorBrl != null ? fmtBRL(valorBrl) + '/mês (projeção)' : 'sem dado'}</div>
            ${f.detalhe && f.detalhe.nota ? `<div class="infra-nota">${f.detalhe.nota}</div>` : ''}
          ` : `<div class="infra-nota" style="color:var(--red)">Não configurado — falta variável de ambiente. Veja README.</div>`}
        </div>
      `;
    }
    document.getElementById('infra-grid').innerHTML = html;
  } catch (e) {
    console.error(e);
  }
}
loadInfra();
setInterval(loadInfra, 300000);
</script>
</body>
</html>
"""
