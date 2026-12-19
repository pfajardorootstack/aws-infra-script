"""
Reporte de costos de una cuenta de AWS (subcomando: main.py costos).

Solo usa llamadas de LECTURA (Cost Explorer, Budgets, Savings Plans/RI utilization).
Cada llamada a Cost Explorer cuesta USD 0.01; una ejecucion hace ~6 llamadas.
"""

import datetime
import html
import random
from collections import defaultdict

import savings

from common import (BASE_CSS, cost_and_usage_pages as _cost_and_usage_pages, errors_card, fmt_money, fmt_pct,
                    get_caller_identity, safe_call, svg_bar_chart, svg_line_chart)


# --------------------------------------------------------------------------
# Recoleccion de datos
# --------------------------------------------------------------------------

def month_range(months_back):
    """Devuelve (start, end) como strings YYYY-MM-DD cubriendo 'months_back' meses completos + el mes actual."""
    today = datetime.date.today()
    first_of_this_month = today.replace(day=1)
    # retrocede months_back meses desde el primero del mes actual
    y, m = first_of_this_month.year, first_of_this_month.month
    for _ in range(months_back):
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    start = datetime.date(y, m, 1)
    return start.isoformat(), today.isoformat()


def get_monthly_trend(ce, start, end):
    """Costo total por mes (UnblendedCost)."""
    results = _cost_and_usage_pages(
        ce,
        TimePeriod={"Start": start, "End": end},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
    )
    totals = defaultdict(float)
    for r in results:
        totals[r["TimePeriod"]["Start"]] += float(r["Total"]["UnblendedCost"]["Amount"])
    return [{"period": p, "amount": a} for p, a in sorted(totals.items())]


def get_cost_by_service(ce, start, end, top_n=10):
    """Costo acumulado por servicio en el rango completo."""
    results = _cost_and_usage_pages(
        ce,
        TimePeriod={"Start": start, "End": end},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
    )
    totals = defaultdict(float)
    for r in results:
        for g in r["Groups"]:
            service = g["Keys"][0]
            totals[service] += float(g["Metrics"]["UnblendedCost"]["Amount"])
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    top = [{"service": s, "amount": a} for s, a in ranked[:top_n] if a > 0.005]
    other = sum(a for _, a in ranked[top_n:])
    if other > 0.005:
        top.append({"service": "Otros", "amount": other})
    return top


def get_cost_by_account(ce, start, end, top_n=15):
    """Costo por cuenta vinculada (si la cuenta es management account de una Organization)."""
    results = _cost_and_usage_pages(
        ce,
        TimePeriod={"Start": start, "End": end},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "LINKED_ACCOUNT"}],
    )
    totals = defaultdict(float)
    for r in results:
        for g in r["Groups"]:
            acct = g["Keys"][0]
            totals[acct] += float(g["Metrics"]["UnblendedCost"]["Amount"])
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    return [{"account": a, "amount": v} for a, v in ranked[:top_n] if v > 0.005]


def get_forecast(ce):
    """Pronostico de costo para los proximos 30 dias."""
    today = datetime.date.today()
    end = today + datetime.timedelta(days=30)
    resp = ce.get_cost_forecast(
        TimePeriod={"Start": today.isoformat(), "End": end.isoformat()},
        Metric="UNBLENDED_COST",
        Granularity="MONTHLY",
    )
    return float(resp["Total"]["Amount"])


def get_ri_utilization(ce, start, end):
    resp = ce.get_reservation_utilization(
        TimePeriod={"Start": start, "End": end}, Granularity="MONTHLY"
    )
    total = resp.get("Total", {})
    return {
        "utilization_pct": total.get("UtilizationPercentage"),
        "unused_hours": total.get("UnusedHours"),
        "net_savings": total.get("NetRISavings"),
    }


def get_sp_utilization(ce, start, end):
    resp = ce.get_savings_plans_utilization(
        TimePeriod={"Start": start, "End": end}, Granularity="MONTHLY"
    )
    total = resp.get("Total", {}).get("Utilization", {})
    savings = resp.get("Total", {}).get("Savings", {})
    return {
        "utilization_pct": total.get("UtilizationPercentage"),
        "unused_commitment": total.get("UnusedCommitment"),
        "net_savings": savings.get("NetSavings"),
    }


def get_budgets(session, account_id):
    if not account_id:
        return []
    paginator = session.client("budgets").get_paginator("describe_budgets")
    out = []
    for page in paginator.paginate(AccountId=account_id):
        for b in page.get("Budgets", []):
            limit = b.get("BudgetLimit", {})
            actual = b.get("CalculatedSpend", {}).get("ActualSpend", {})
            out.append({
                "name": b.get("BudgetName"),
                "limit": float(limit.get("Amount", 0) or 0),
                "unit": limit.get("Unit", "USD"),
                "actual": float(actual.get("Amount", 0) or 0),
            })
    return out


def collect_live_data(session, months, region=None, include_savings=True):
    """region: region para Compute Optimizer (rightsizing). include_savings: consulta oportunidades de ahorro."""
    identity = get_caller_identity(session)

    # Cost Explorer solo existe en us-east-1
    ce = session.client("ce", region_name="us-east-1")

    start, end = month_range(months)

    data = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "account_id": identity.get("account_id"),
        "caller_arn": identity.get("arn"),
        "range": {"start": start, "end": end},
        "errors": [],
    }
    errs = data["errors"]
    data["monthly_trend"] = safe_call(errs, "Costo mensual", lambda: get_monthly_trend(ce, start, end), [])
    data["by_service"] = safe_call(errs, "Costo por servicio", lambda: get_cost_by_service(ce, start, end), [])
    data["by_account"] = safe_call(errs, "Costo por cuenta", lambda: get_cost_by_account(ce, start, end), [])
    data["forecast_30d"] = safe_call(errs, "Pronostico", lambda: get_forecast(ce), None)
    data["ri_utilization"] = safe_call(errs, "Utilizacion RI", lambda: get_ri_utilization(ce, start, end), None)
    data["sp_utilization"] = safe_call(errs, "Utilizacion Savings Plans", lambda: get_sp_utilization(ce, start, end), None)
    data["budgets"] = safe_call(errs, "Budgets", lambda: get_budgets(session, identity.get("account_id")), [])

    data["savings"] = None
    if include_savings:
        billed = {r["service"] for r in data["by_service"]}
        data["savings"] = savings.collect(session, ce, region or session.region_name or "us-east-1", billed, errs)

    return data


# --------------------------------------------------------------------------
# Datos de demostracion (sin llamar a AWS)
# --------------------------------------------------------------------------

def demo_data(months=6):
    random.seed(7)
    start, end = month_range(months)
    services = ["Amazon EC2", "Amazon RDS", "Amazon ECS", "Amazon S3", "Amazon CloudWatch",
                "Amazon VPC", "AWS Key Management Service", "Amazon Route 53", "AWS Lambda", "Amazon ElastiCache"]
    base = {s: random.uniform(20, 300) for s in services}
    trend = []
    d = datetime.date.fromisoformat(start)
    today = datetime.date.today()
    while d <= today:
        total = sum(v * random.uniform(0.85, 1.15) for v in base.values())
        trend.append({"period": d.isoformat(), "amount": round(total, 2)})
        # siguiente mes
        y, m = d.year, d.month + 1
        if m == 13:
            y, m = y + 1, 1
        d = datetime.date(y, m, 1)

    by_service = sorted(
        [{"service": s, "amount": round(v * len(trend), 2)} for s, v in base.items()],
        key=lambda x: x["amount"], reverse=True,
    )

    return {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "account_id": "123456789012",
        "caller_arn": "arn:aws:iam::123456789012:user/demo-readonly",
        "range": {"start": start, "end": end},
        "errors": [],
        "monthly_trend": trend,
        "by_service": by_service,
        "by_account": [],
        "forecast_30d": round(sum(base.values()) * 1.05, 2),
        "ri_utilization": {"utilization_pct": "78.4", "unused_hours": "212.0", "net_savings": "45.10"},
        "sp_utilization": {"utilization_pct": "91.2", "unused_commitment": "12.30", "net_savings": "89.75"},
        "budgets": [{"name": "Monthly-Prod-Budget", "limit": 800.0, "unit": "USD",
                     "actual": round(sum(base.values()), 2)}],
        "savings": savings.demo(),
    }


# --------------------------------------------------------------------------
# Salida
# --------------------------------------------------------------------------

def render_html(data):
    trend = data["monthly_trend"]
    total_period = sum(p["amount"] for p in trend)

    # El mes de la fecha de fin del rango esta incompleto (va del dia 1 a hoy):
    # se separa para no compararlo contra meses completos.
    current_month = data["range"]["end"][:7]
    complete = [p for p in trend if p["period"][:7] != current_month]
    partial = [p for p in trend if p["period"][:7] == current_month]
    mtd = partial[0]["amount"] if partial else None

    last_month = complete[-1]["amount"] if complete else 0
    last_month_label = complete[-1]["period"][:7] if complete else "N/D"
    prev_month = complete[-2]["amount"] if len(complete) > 1 else None
    delta_pct = None
    if prev_month and prev_month > 0:
        delta_pct = (last_month - prev_month) / prev_month * 100

    forecast = data.get("forecast_30d")

    errors_html = errors_card(data.get("errors"))

    budgets_rows = ""
    for b in data.get("budgets", []):
        pct = (b["actual"] / b["limit"] * 100) if b["limit"] else 0
        bar_color = "#C94A3A" if pct > 100 else ("#C97A3A" if pct > 85 else "#1F8C6B")
        budgets_rows += f'''<tr>
          <td>{html.escape(b["name"])}</td>
          <td>{fmt_money(b["actual"], b["unit"])}</td>
          <td>{fmt_money(b["limit"], b["unit"])}</td>
          <td><div class="budget-bar"><div style="width:{min(pct,100):.1f}%;background:{bar_color}"></div></div>
              {pct:.0f}%</td>
        </tr>'''
    budgets_section = ""
    if budgets_rows:
        budgets_section = f'''<div class="card">
          <h2>Budgets</h2>
          <table><thead><tr><th>Budget</th><th>Gasto actual</th><th>Limite</th><th>% usado</th></tr></thead>
          <tbody>{budgets_rows}</tbody></table>
        </div>'''

    accounts_section = ""
    if data.get("by_account"):
        accounts_section = f'''<div class="card">
          <h2>Costo por cuenta vinculada</h2>
          {svg_bar_chart(data["by_account"], "account")}
        </div>'''

    ri_sp_cards = ""
    ri = data.get("ri_utilization")
    sp = data.get("sp_utilization")
    if ri:
        ri_sp_cards += f'''<div class="stat">
          <div class="stat-label">Utilizacion Reserved Instances</div>
          <div class="stat-value">{fmt_pct(ri.get("utilization_pct"))}</div>
          <div class="stat-sub">Ahorro neto: ${float(ri.get("net_savings") or 0):,.2f}</div>
        </div>'''
    if sp:
        sp_sub = f'Comprometido sin usar: ${float(sp.get("unused_commitment") or 0):,.2f}'
        sp_sub2 = f'Ahorro neto: ${float(sp.get("net_savings") or 0):,.2f}'
        ri_sp_cards += f'''<div class="stat">
          <div class="stat-label">Utilizacion Savings Plans</div>
          <div class="stat-value">{fmt_pct(sp.get("utilization_pct"))}</div>
          <div class="stat-sub">{sp_sub} &middot; {sp_sub2}</div>
        </div>'''

    delta_html = ""
    if delta_pct is not None:
        arrow = "▲" if delta_pct >= 0 else "▼"
        color = "#C94A3A" if delta_pct >= 0 else "#1F8C6B"
        delta_html = f'<span style="color:{color};font-size:14px;margin-left:8px">{arrow} {abs(delta_pct):.1f}% vs mes anterior</span>'

    return f'''<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Reporte de costos AWS — {html.escape(str(data.get("account_id") or ""))}</title>
<style>
{BASE_CSS}
</style>
</head>
<body>
  <h1>Reporte de costos — cuenta AWS {html.escape(str(data.get("account_id") or "N/D"))}</h1>
  <div class="sub">Periodo: {data["range"]["start"]} a {data["range"]["end"]} &middot; Generado: {data["generated_at"]}</div>

  {errors_html}

  <div class="grid">
    <div class="stat">
      <div class="stat-label">Costo total del periodo</div>
      <div class="stat-value">${total_period:,.2f}</div>
    </div>
    <div class="stat">
      <div class="stat-label">Ultimo mes completo ({last_month_label})</div>
      <div class="stat-value">${last_month:,.2f}{delta_html}</div>
      <div class="stat-sub">Mes en curso (a la fecha): {"$" + format(mtd, ",.2f") if mtd is not None else "N/D"}</div>
    </div>
    <div class="stat">
      <div class="stat-label">Pronostico proximos 30 dias</div>
      <div class="stat-value">{"$" + format(forecast, ",.2f") if forecast is not None else "N/D"}</div>
    </div>
    {ri_sp_cards}
    {savings.stat_card(data.get("savings"))}
  </div>

  <div class="card">
    <h2>Tendencia mensual de costo</h2>
    {svg_line_chart(data["monthly_trend"])}
  </div>

  <div class="card">
    <h2>Costo por servicio (top 10)</h2>
    {svg_bar_chart(data["by_service"], "service")}
  </div>

  {savings.section(data.get("savings"))}

  {accounts_section}
  {budgets_section}

  <footer>Generado con app/main.py costos &middot; Datos de AWS Cost Explorer (lectura unicamente, sin cambios en la infraestructura).</footer>
</body>
</html>'''


def csv_tables(data):
    return {
        "tendencia_mensual": (["mes", "costo_usd"], [[p["period"][:7], round(p["amount"], 2)] for p in data["monthly_trend"]]),
        "costo_por_servicio": (["servicio", "costo_usd"], [[r["service"], round(r["amount"], 2)] for r in data["by_service"]]),
        "costo_por_cuenta": (["cuenta", "costo_usd"], [[r["account"], round(r["amount"], 2)] for r in data["by_account"]]),
        "budgets": (["budget", "gasto_actual", "limite", "unidad"],
                    [[b["name"], b["actual"], b["limit"], b["unit"]] for b in data.get("budgets", [])]),
        "ahorro": savings.csv_table(data.get("savings")),
    }
