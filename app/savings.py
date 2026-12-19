"""
Oportunidades de ahorro (seccion del reporte de costos).

Fuentes, todas de solo lectura:
  - Cost Explorer: recomendacion de compra de Savings Plans (Compute SP) y de Reserved
    Instances para servicios sin Savings Plans (RDS, ElastiCache, OpenSearch, Redshift).
  - Compute Optimizer: rightsizing de instancias EC2, volumenes EBS y funciones Lambda.
    Es regional y requiere estar activado en la cuenta (opt-in gratuito).

Costo: cada recomendacion de Cost Explorer es una llamada de USD 0.01. Compute Optimizer no tiene costo.
"""

import html

from common import ClientError, fmt_money, safe_call

# Parametros de compra evaluados (los mas comunes; sin pago inicial, 1 año, ultimos 30 dias de uso)
TERM = "ONE_YEAR"
PAYMENT = "NO_UPFRONT"
LOOKBACK = "THIRTY_DAYS"

# Servicio (como lo nombra Cost Explorer) -> servicio para get_reservation_purchase_recommendation.
# EC2/Fargate/Lambda se cubren con Compute Savings Plans.
RI_SERVICES = {
    "Amazon Relational Database Service": "Amazon Relational Database Service",
    "Amazon ElastiCache": "Amazon ElastiCache",
    "Amazon OpenSearch Service": "Amazon OpenSearch Service",
    "Amazon Redshift": "Amazon Redshift",
}

FINDINGS_ES = {
    "Overprovisioned": "Sobredimensionada",
    "Underprovisioned": "Subdimensionada",
    "NotOptimized": "No optimizado",
}


def _item(category, resource, current, recommended, savings, source, detail=""):
    return {"category": category, "resource": resource, "current": current, "recommended": recommended,
            "monthly_savings": round(float(savings or 0), 2), "source": source, "detail": detail}


# --------------------------------------------------------------------------
# Cost Explorer: compras recomendadas
# --------------------------------------------------------------------------

def sp_purchase(ce):
    resp = ce.get_savings_plans_purchase_recommendation(
        SavingsPlansType="COMPUTE_SP", TermInYears=TERM, PaymentOption=PAYMENT, LookbackPeriodInDays=LOOKBACK,
    )
    summary = resp.get("SavingsPlansPurchaseRecommendation", {}).get("SavingsPlansPurchaseRecommendationSummary")
    if not summary or float(summary.get("EstimatedMonthlySavingsAmount") or 0) <= 0:
        return []
    hourly = float(summary.get("HourlyCommitmentToPurchase") or 0)
    pct = float(summary.get("EstimatedSavingsPercentage") or 0)
    on_demand = float(summary.get("CurrentOnDemandSpend") or 0)
    return [_item("Compra Savings Plan", "Compute Savings Plan (EC2, Fargate, Lambda)",
                  f"On-Demand: {fmt_money(on_demand)} (ultimos 30 dias)",
                  f"Comprometer {fmt_money(hourly)}/hora · 1 año · sin pago inicial",
                  summary.get("EstimatedMonthlySavingsAmount"), "Cost Explorer",
                  f"{pct:.1f}% de ahorro sobre el uso cubierto")]


def ri_purchase(ce, service):
    items, kwargs = [], {"Service": service, "TermInYears": TERM, "PaymentOption": PAYMENT,
                         "LookbackPeriodInDays": LOOKBACK}
    while True:
        resp = ce.get_reservation_purchase_recommendation(**kwargs)
        for rec in resp.get("Recommendations", []):
            for d in rec.get("RecommendationDetails", []):
                savings = float(d.get("EstimatedMonthlySavingsAmount") or 0)
                if savings <= 0:
                    continue
                # InstanceDetails trae una sola clave segun el servicio (RDSInstanceDetails, ...)
                inst = next(iter(d.get("InstanceDetails", {}).values()), {})
                desc = " · ".join(str(v) for k, v in inst.items()
                                  if k in ("InstanceType", "NodeType", "InstanceClass", "InstanceSize",
                                           "DatabaseEngine", "ProductDescription", "DeploymentOption", "Region"))
                n = d.get("RecommendedNumberOfInstancesToPurchase", "?")
                breakeven = d.get("EstimatedBreakEvenInMonths")
                items.append(_item("Compra Reserved Instance", f"{service}: {desc}", "On-Demand",
                                   f"Reservar {n} instancia(s) · 1 año · sin pago inicial", savings, "Cost Explorer",
                                   f"recupera la inversion en {float(breakeven):.1f} meses" if float(breakeven or 0) > 0 else ""))
        token = resp.get("NextPageToken")
        if not token:
            return items
        kwargs["NextPageToken"] = token


# --------------------------------------------------------------------------
# Compute Optimizer: rightsizing
# --------------------------------------------------------------------------

def _co_pages(fn, key, **kwargs):
    while True:
        resp = fn(**kwargs)
        yield from resp.get(key, [])
        if not resp.get("nextToken"):
            return
        kwargs["nextToken"] = resp["nextToken"]


def _best_option(options):
    """Opcion con mayor ahorro mensual estimado (o None si ninguna ahorra)."""
    def savings(o):
        return float(o.get("savingsOpportunity", {}).get("estimatedMonthlySavings", {}).get("value") or 0)
    best = max(options or [], key=savings, default=None)
    return (best, savings(best)) if best and savings(best) > 0 else (None, 0)


def co_ec2(co):
    items = []
    for r in _co_pages(co.get_ec2_instance_recommendations, "instanceRecommendations"):
        if r.get("finding") == "Optimized":
            continue
        best, s = _best_option(r.get("recommendationOptions"))
        if best:
            name = r.get("instanceName") or r["instanceArn"].split("/")[-1]
            items.append(_item("Rightsizing EC2", name, r.get("currentInstanceType"), best.get("instanceType"), s,
                               "Compute Optimizer", FINDINGS_ES.get(r.get("finding"), r.get("finding", ""))))
    return items


def co_ebs(co):
    items = []
    for r in _co_pages(co.get_ebs_volume_recommendations, "volumeRecommendations"):
        if r.get("finding") == "Optimized":
            continue
        best, s = _best_option(r.get("volumeRecommendationOptions"))
        if best:
            cur, new = r.get("currentConfiguration", {}), best.get("configuration", {})
            items.append(_item("Rightsizing EBS", r["volumeArn"].split("/")[-1],
                               f'{cur.get("volumeType")} · {cur.get("volumeSize")} GiB',
                               f'{new.get("volumeType")} · {new.get("volumeSize")} GiB', s, "Compute Optimizer",
                               FINDINGS_ES.get(r.get("finding"), r.get("finding", ""))))
    return items


def co_lambda(co):
    items = []
    for r in _co_pages(co.get_lambda_function_recommendations, "lambdaFunctionRecommendations"):
        if r.get("finding") != "NotOptimized":
            continue
        best, s = _best_option(r.get("memorySizeRecommendationOptions"))
        if best:
            name = r["functionArn"].split(":function:")[-1].split(":")[0]
            items.append(_item("Rightsizing Lambda", name, f'{r.get("currentMemorySize")} MB',
                               f'{best.get("memorySize")} MB', s, "Compute Optimizer",
                               ", ".join(r.get("findingReasonCodes", []))))
    return items


def collect(session, ce, region, billed_services, errors):
    """Devuelve {"items": [...], "notes": [...], "region": region}."""
    items, notes = [], []

    items += safe_call(errors, "Recomendacion Savings Plans", lambda: sp_purchase(ce), [])
    for name, svc in RI_SERVICES.items():
        if name in billed_services:
            items += safe_call(errors, f"Recomendacion RI {name}", lambda svc=svc: ri_purchase(ce, svc), [])

    co = session.client("compute-optimizer", region_name=region)
    for label, fn in (("EC2", co_ec2), ("EBS", co_ebs), ("Lambda", co_lambda)):
        try:
            items += safe_call(errors, f"Compute Optimizer {label}", lambda fn=fn: _raise_opt_in(fn, co), [])
        except _NotEnrolled:
            notes.append("Compute Optimizer no esta activado en esta cuenta: no hay recomendaciones de rightsizing. "
                         "Se activa gratis en la consola de Compute Optimizer (tarda ~12 horas en generar datos).")
            break

    items.sort(key=lambda i: i["monthly_savings"], reverse=True)
    return {"items": items, "notes": notes, "region": region}


class _NotEnrolled(Exception):
    pass


def _raise_opt_in(fn, co):
    try:
        return fn(co)
    except ClientError as e:
        if e.response["Error"]["Code"] == "OptInRequiredException":
            raise _NotEnrolled()
        raise


# --------------------------------------------------------------------------
# Demo, render y CSV
# --------------------------------------------------------------------------

def demo():
    return {"region": "us-east-1", "notes": [], "items": [
        _item("Compra Savings Plan", "Compute Savings Plan (EC2, Fargate, Lambda)",
              "On-Demand: $412.30 (ultimos 30 dias)", "Comprometer $0.38/hora · 1 año · sin pago inicial",
              96.20, "Cost Explorer", "23.4% de ahorro sobre el uso cubierto"),
        _item("Compra Reserved Instance", "Amazon Relational Database Service: db.r6g.large · PostgreSQL · Multi-AZ · US East (N. Virginia)",
              "On-Demand", "Reservar 1 instancia(s) · 1 año · sin pago inicial", 61.32, "Cost Explorer"),
        _item("Rightsizing EC2", "api-prod-2", "m6i.large", "m6i.medium", 34.75, "Compute Optimizer", "Sobredimensionada"),
        _item("Rightsizing EBS", "vol-0ee55ff66aa77bb88", "gp2 · 500 GiB", "gp3 · 500 GiB", 10.00, "Compute Optimizer", "No optimizado"),
        _item("Rightsizing Lambda", "thumbnailer", "3008 MB", "1024 MB", 4.12, "Compute Optimizer", "MemoryOverprovisioned"),
    ]}


def total(savings):
    return sum(i["monthly_savings"] for i in (savings or {}).get("items", []))


def stat_card(savings):
    if savings is None:
        return ""
    n = len(savings["items"])
    return f'''<div class="stat">
      <div class="stat-label">Ahorro potencial / mes</div>
      <div class="stat-value">{fmt_money(total(savings))}</div>
      <div class="stat-sub">{n} oportunidad{"es" if n != 1 else ""} &middot; ver detalle abajo</div>
    </div>'''


def section(savings):
    if savings is None:
        return ""
    notes = "".join(f'<p class="muted">{html.escape(n)}</p>' for n in savings["notes"])
    if not savings["items"]:
        body = '<p class="muted">No hay recomendaciones de ahorro para esta cuenta.</p>'
    else:
        rows = "".join(
            f'<tr><td>{html.escape(i["category"])}</td><td>{html.escape(i["resource"])}</td>'
            f'<td>{html.escape(str(i["current"]))}</td><td>{html.escape(str(i["recommended"]))}</td>'
            f'<td class="num"><b>{fmt_money(i["monthly_savings"])}</b></td>'
            f'<td class="muted">{html.escape(i["detail"])}</td></tr>'
            for i in savings["items"]
        )
        body = (f'<table><thead><tr><th>Tipo</th><th>Recurso</th><th>Actual</th><th>Recomendado</th>'
                f'<th class="num">Ahorro/mes</th><th>Nota</th></tr></thead><tbody>{rows}</tbody></table>')
    return f'''<div class="card">
      <h2>Oportunidades de ahorro</h2>
      {body}
      <p class="muted">Estimaciones de AWS (ultimos 30 dias de uso). Rightsizing de Compute Optimizer en la region
        {html.escape(savings["region"])}. Las compras (Savings Plans/RI) y el rightsizing se solapan: si reduces
        instancias, el compromiso recomendado baja. Ningun cambio se aplica automaticamente.</p>
      {notes}
    </div>'''


def csv_table(savings):
    rows = [[i["category"], i["resource"], i["current"], i["recommended"], i["monthly_savings"], i["source"], i["detail"]]
            for i in (savings or {}).get("items", [])]
    return (["tipo", "recurso", "actual", "recomendado", "ahorro_mensual_usd", "fuente", "nota"], rows)
