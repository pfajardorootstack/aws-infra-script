"""
Inventario de recursos de los servicios que se estan cobrando (subcomando: main.py recursos).

1. Consulta Cost Explorer (ultimo mes completo) y obtiene todos los servicios con costo > 0.
2. Para cada servicio con inventario soportado, lista sus recursos en la region indicada
   (los servicios globales como Route 53 y CloudFront se listan una sola vez).
3. Genera un dashboard con conteos por tipo de recurso y una tabla por servicio.

Solo usa llamadas de LECTURA (List*/Describe*/Get*). 1 llamada a Cost Explorer (USD 0.01).
"""

import datetime
import html
from collections import Counter, defaultdict

from common import (BASE_CSS, cost_and_usage_pages, errors_card, fmt_money, get_caller_identity,
                    safe_call, svg_bar_chart)


# --------------------------------------------------------------------------
# Servicios cobrados (Cost Explorer)
# --------------------------------------------------------------------------

def last_complete_month():
    """(start, end) del ultimo mes completo; end es exclusivo (primer dia del mes actual)."""
    end = datetime.date.today().replace(day=1)
    start = (end - datetime.timedelta(days=1)).replace(day=1)
    return start.isoformat(), end.isoformat()


def get_billed_services(ce, start, end, region):
    """Servicios con costo > 0: costo total y costo en la region seleccionada (+ global)."""
    results = cost_and_usage_pages(
        ce,
        TimePeriod={"Start": start, "End": end},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"},
                 {"Type": "DIMENSION", "Key": "REGION"}],
    )
    total = defaultdict(float)
    in_region = defaultdict(float)
    for r in results:
        for g in r["Groups"]:
            service, reg = g["Keys"]
            amount = float(g["Metrics"]["UnblendedCost"]["Amount"])
            total[service] += amount
            if reg in (region, "global", "NoRegion"):
                in_region[service] += amount
    billed = [{"service": s, "amount": a, "amount_region": in_region[s]}
              for s, a in total.items() if a > 0.005]
    return sorted(billed, key=lambda x: x["amount"], reverse=True)


# --------------------------------------------------------------------------
# Inventario de recursos (solo lectura)
# --------------------------------------------------------------------------

class Clients:
    """Cache de clientes boto3 por (servicio, region)."""

    def __init__(self, session):
        self.session = session
        self._cache = {}

    def __call__(self, name, region):
        key = (name, region)
        if key not in self._cache:
            self._cache[key] = self.session.client(name, region_name=region)
        return self._cache[key]


def _tag(tags, key="Name"):
    for t in tags or []:
        if t.get("Key") == key:
            return t.get("Value", "")
    return ""


def _res(rtype, rid, region, name="", detail="", state=""):
    return {"type": rtype, "id": str(rid), "name": name or "", "detail": detail or "",
            "state": state or "", "region": region}


def _pages(client, op, key, **kwargs):
    for page in client.get_paginator(op).paginate(**kwargs):
        yield from page.get(key, [])


def _gib(n_bytes):
    return f"{(n_bytes or 0) / 1024**3:,.1f} GiB"


def inv_ec2_instances(c, region):
    out = []
    for page in c("ec2", region).get_paginator("describe_instances").paginate():
        for resv in page.get("Reservations", []):
            for i in resv.get("Instances", []):
                out.append(_res("Instancia EC2", i["InstanceId"], region, _tag(i.get("Tags")),
                                i.get("InstanceType"), i.get("State", {}).get("Name")))
    return out


def inv_ec2_other(c, region):
    ec2 = c("ec2", region)
    out = []
    for v in _pages(ec2, "describe_volumes", "Volumes"):
        attached = "adjunto" if v.get("Attachments") else "SIN ADJUNTAR"
        out.append(_res("Volumen EBS", v["VolumeId"], region, _tag(v.get("Tags")),
                        f'{v.get("VolumeType")} · {v.get("Size")} GiB · {attached}', v.get("State")))
    for s in _pages(ec2, "describe_snapshots", "Snapshots", OwnerIds=["self"]):
        out.append(_res("Snapshot EBS", s["SnapshotId"], region, _tag(s.get("Tags")),
                        f'{s.get("VolumeSize")} GiB · {str(s.get("StartTime", ""))[:10]}', s.get("State")))
    for n in _pages(ec2, "describe_nat_gateways", "NatGateways"):
        if n.get("State") != "deleted":
            out.append(_res("NAT Gateway", n["NatGatewayId"], region, _tag(n.get("Tags")),
                            n.get("VpcId"), n.get("State")))
    return out


def inv_vpc(c, region):
    ec2 = c("ec2", region)
    out = []
    for v in _pages(ec2, "describe_vpcs", "Vpcs"):
        out.append(_res("VPC", v["VpcId"], region, _tag(v.get("Tags")),
                        v.get("CidrBlock") + (" · default" if v.get("IsDefault") else ""), v.get("State")))
    for e in _pages(ec2, "describe_vpc_endpoints", "VpcEndpoints"):
        out.append(_res("VPC Endpoint", e["VpcEndpointId"], region, _tag(e.get("Tags")),
                        f'{e.get("VpcEndpointType")} · {e.get("ServiceName")}', e.get("State")))
    # Las IPv4 publicas (Elastic IPs) se facturan bajo VPC
    for a in ec2.describe_addresses().get("Addresses", []):
        assoc = a.get("InstanceId") or a.get("NetworkInterfaceId") or "SIN ASOCIAR"
        out.append(_res("Elastic IP", a.get("PublicIp"), region, _tag(a.get("Tags")), assoc))
    return out


def inv_rds(c, region):
    rds = c("rds", region)
    out = []
    for d in _pages(rds, "describe_db_instances", "DBInstances"):
        multi = " · Multi-AZ" if d.get("MultiAZ") else ""
        out.append(_res("Instancia RDS", d["DBInstanceIdentifier"], region, "",
                        f'{d.get("DBInstanceClass")} · {d.get("Engine")} · {d.get("AllocatedStorage")} GiB{multi}',
                        d.get("DBInstanceStatus")))
    for cl in _pages(rds, "describe_db_clusters", "DBClusters"):
        out.append(_res("Cluster RDS/Aurora", cl["DBClusterIdentifier"], region, "",
                        f'{cl.get("Engine")} {cl.get("EngineVersion", "")}', cl.get("Status")))
    return out


def inv_s3(c, region):
    out = []
    for b in _pages(c("s3", region), "list_buckets", "Buckets", BucketRegion=region):
        out.append(_res("Bucket S3", b["Name"], b.get("BucketRegion", region), "",
                        f'creado {str(b.get("CreationDate", ""))[:10]}'))
    return out


def inv_lambda(c, region):
    return [_res("Funcion Lambda", f["FunctionName"], region, "",
                 f'{f.get("Runtime", "container")} · {f.get("MemorySize")} MB',
                 f'modificada {str(f.get("LastModified", ""))[:10]}')
            for f in _pages(c("lambda", region), "list_functions", "Functions")]


def inv_ecs(c, region):
    ecs = c("ecs", region)
    arns = list(_pages(ecs, "list_clusters", "clusterArns"))
    out = []
    for i in range(0, len(arns), 100):
        for cl in ecs.describe_clusters(clusters=arns[i:i + 100]).get("clusters", []):
            out.append(_res("Cluster ECS", cl["clusterName"], region, "",
                            f'{cl.get("activeServicesCount", 0)} servicios · {cl.get("runningTasksCount", 0)} tareas',
                            cl.get("status")))
    return out


def inv_eks(c, region):
    eks = c("eks", region)
    out = []
    for name in _pages(eks, "list_clusters", "clusters"):
        cl = eks.describe_cluster(name=name)["cluster"]
        out.append(_res("Cluster EKS", name, region, "", f'Kubernetes {cl.get("version")}', cl.get("status")))
    return out


def inv_ecr(c, region):
    return [_res("Repositorio ECR", r["repositoryName"], region, "",
                 f'creado {str(r.get("createdAt", ""))[:10]}')
            for r in _pages(c("ecr", region), "describe_repositories", "repositories")]


def inv_elasticache(c, region):
    return [_res("Cluster ElastiCache", cc["CacheClusterId"], region, "",
                 f'{cc.get("CacheNodeType")} · {cc.get("Engine")} · {cc.get("NumCacheNodes")} nodos',
                 cc.get("CacheClusterStatus"))
            for cc in _pages(c("elasticache", region), "describe_cache_clusters", "CacheClusters")]


def inv_dynamodb(c, region):
    ddb = c("dynamodb", region)
    out = []
    for name in _pages(ddb, "list_tables", "TableNames"):
        t = ddb.describe_table(TableName=name)["Table"]
        mode = t.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")
        out.append(_res("Tabla DynamoDB", name, region, "",
                        f'{mode} · {t.get("ItemCount", 0):,} items · {_gib(t.get("TableSizeBytes"))}',
                        t.get("TableStatus")))
    return out


def inv_elb(c, region):
    out = []
    for lb in _pages(c("elbv2", region), "describe_load_balancers", "LoadBalancers"):
        out.append(_res(f'Load Balancer ({lb.get("Type", "").upper()})', lb["LoadBalancerName"], region, "",
                        lb.get("Scheme"), lb.get("State", {}).get("Code")))
    for lb in _pages(c("elb", region), "describe_load_balancers", "LoadBalancerDescriptions"):
        out.append(_res("Load Balancer (Classic)", lb["LoadBalancerName"], region, "",
                        f'{len(lb.get("Instances", []))} instancias', lb.get("Scheme")))
    return out


def inv_efs(c, region):
    return [_res("File System EFS", f["FileSystemId"], region, f.get("Name", ""),
                 _gib(f.get("SizeInBytes", {}).get("Value")), f.get("LifeCycleState"))
            for f in _pages(c("efs", region), "describe_file_systems", "FileSystems")]


def inv_cloudwatch(c, region):
    out = []
    for a in _pages(c("cloudwatch", region), "describe_alarms", "MetricAlarms"):
        out.append(_res("Alarma CloudWatch", a["AlarmName"], region, "",
                        a.get("MetricName", ""), a.get("StateValue")))
    for g in _pages(c("logs", region), "describe_log_groups", "logGroups"):
        retention = f'{g["retentionInDays"]} dias' if g.get("retentionInDays") else "SIN RETENCION"
        out.append(_res("Log Group", g["logGroupName"], region, "",
                        f'{_gib(g.get("storedBytes"))} · {retention}'))
    return out


def inv_kms(c, region):
    kms = c("kms", region)
    aliases = defaultdict(list)
    for a in _pages(kms, "list_aliases", "Aliases"):
        if a.get("TargetKeyId"):
            aliases[a["TargetKeyId"]].append(a["AliasName"])
    out = []
    for k in _pages(kms, "list_keys", "Keys"):
        meta = kms.describe_key(KeyId=k["KeyId"])["KeyMetadata"]
        if meta.get("KeyManager") != "CUSTOMER":
            continue  # las llaves administradas por AWS no tienen costo mensual
        out.append(_res("Llave KMS", k["KeyId"], region, ", ".join(aliases[k["KeyId"]]),
                        meta.get("Description", "")[:80], meta.get("KeyState")))
    return out


def inv_secrets(c, region):
    return [_res("Secreto", s["Name"], region, "",
                 f'ultimo acceso {str(s.get("LastAccessedDate", "nunca"))[:10]}')
            for s in _pages(c("secretsmanager", region), "list_secrets", "SecretList")]


def inv_sns(c, region):
    return [_res("Topico SNS", t["TopicArn"].split(":")[-1], region)
            for t in _pages(c("sns", region), "list_topics", "Topics")]


def inv_sqs(c, region):
    return [_res("Cola SQS", url.rsplit("/", 1)[-1], region)
            for url in _pages(c("sqs", region), "list_queues", "QueueUrls")]


def inv_apigateway(c, region):
    out = [_res("API REST", a["id"], region, a.get("name"), a.get("endpointConfiguration", {}).get("types", [""])[0])
           for a in _pages(c("apigateway", region), "get_rest_apis", "items")]
    out += [_res(f'API {a.get("ProtocolType")}', a["ApiId"], region, a.get("Name"))
            for a in _pages(c("apigatewayv2", region), "get_apis", "Items")]
    return out


def inv_opensearch(c, region):
    return [_res("Dominio OpenSearch", d["DomainName"], region, "", d.get("EngineType", ""))
            for d in c("opensearch", region).list_domain_names().get("DomainNames", [])]


def inv_waf(c, region):
    waf = c("wafv2", region)
    out, kwargs = [], {"Scope": "REGIONAL", "Limit": 100}
    while True:
        resp = waf.list_web_acls(**kwargs)
        out += [_res("Web ACL (WAF)", a["Name"], region, "", a.get("Description", ""))
                for a in resp.get("WebACLs", [])]
        if not resp.get("NextMarker"):
            return out
        kwargs["NextMarker"] = resp["NextMarker"]


def inv_cloudfront(c, region):
    out = []
    for page in c("cloudfront", "us-east-1").get_paginator("list_distributions").paginate():
        for d in page.get("DistributionList", {}).get("Items", []):
            aliases = ", ".join(d.get("Aliases", {}).get("Items", []))
            out.append(_res("Distribucion CloudFront", d["Id"], "global", aliases,
                            d.get("DomainName"), "habilitada" if d.get("Enabled") else "deshabilitada"))
    return out


def inv_route53(c, region):
    return [_res("Hosted Zone", z["Id"].split("/")[-1], "global", z["Name"],
                 f'{z.get("ResourceRecordSetCount", 0)} registros',
                 "privada" if z.get("Config", {}).get("PrivateZone") else "publica")
            for z in _pages(c("route53", "us-east-1"), "list_hosted_zones", "HostedZones")]


# Nombre del servicio tal como lo reporta Cost Explorer (dimension SERVICE) -> inventarios.
INVENTORY = {
    "Amazon Elastic Compute Cloud - Compute": [inv_ec2_instances],
    "EC2 - Other": [inv_ec2_other],
    "Amazon Virtual Private Cloud": [inv_vpc],
    "Amazon Relational Database Service": [inv_rds],
    "Amazon Simple Storage Service": [inv_s3],
    "AWS Lambda": [inv_lambda],
    "Amazon Elastic Container Service": [inv_ecs],
    "Amazon Elastic Container Service for Kubernetes": [inv_eks],
    "Amazon EC2 Container Registry (ECR)": [inv_ecr],
    "Amazon ElastiCache": [inv_elasticache],
    "Amazon DynamoDB": [inv_dynamodb],
    "Amazon Elastic Load Balancing": [inv_elb],
    "Amazon Elastic File System": [inv_efs],
    "AmazonCloudWatch": [inv_cloudwatch],
    "AWS Key Management Service": [inv_kms],
    "AWS Secrets Manager": [inv_secrets],
    "Amazon Simple Notification Service": [inv_sns],
    "Amazon Simple Queue Service": [inv_sqs],
    "Amazon API Gateway": [inv_apigateway],
    "Amazon OpenSearch Service": [inv_opensearch],
    "AWS WAF": [inv_waf],
    "Amazon CloudFront": [inv_cloudfront],
    "Amazon Route 53": [inv_route53],
}

# Lineas de factura que no son servicios con recursos.
NOT_A_SERVICE = {"Tax"}


def collect_live_data(session, region, progress=None):
    """progress: callback opcional progress(nombre_servicio) para mostrar avance."""
    region = region or session.region_name or "us-east-1"

    identity = get_caller_identity(session)
    start, end = last_complete_month()
    data = {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "account_id": identity.get("account_id"),
        "region": region,
        "range": {"start": start, "end": end},
        "errors": [],
        "services": [],
        "not_inventoried": [],
    }
    errs = data["errors"]

    ce = session.client("ce", region_name="us-east-1")
    billed = safe_call(errs, "Servicios cobrados", lambda: get_billed_services(ce, start, end, region), None)
    if billed is None:
        return data  # sin Cost Explorer no hay lista de servicios que inventariar

    clients = Clients(session)
    for svc in billed:
        name = svc["service"]
        if name in NOT_A_SERVICE:
            continue
        if name not in INVENTORY:
            data["not_inventoried"].append(svc)
            continue
        if progress:
            progress(name)
        resources = []
        for fn in INVENTORY[name]:
            resources += safe_call(errs, name, lambda fn=fn: fn(clients, region), [])
        data["services"].append({**svc, "resources": resources})
    return data


# --------------------------------------------------------------------------
# Datos de demostracion
# --------------------------------------------------------------------------

def demo_data(region="us-east-1"):
    start, end = last_complete_month()
    def R(rtype, rid, region=region, **k):
        return _res(rtype, rid, region, **k)

    def svc(name, amount, amount_region, resources):
        return {"service": name, "amount": amount, "amount_region": amount_region, "resources": resources}

    return {
        "generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "account_id": "123456789012",
        "region": region,
        "range": {"start": start, "end": end},
        "errors": ["AWS Key Management Service: AccessDeniedException - User is not authorized to perform: kms:ListKeys"],
        "services": [
            svc("Amazon Elastic Compute Cloud - Compute", 412.30, 398.10, [
                R("Instancia EC2", "i-0a1b2c3d4e5f60001", name="api-prod-1", detail="m6i.large", state="running"),
                R("Instancia EC2", "i-0a1b2c3d4e5f60002", name="api-prod-2", detail="m6i.large", state="running"),
                R("Instancia EC2", "i-0a1b2c3d4e5f60003", name="bastion", detail="t3.micro", state="stopped"),
            ]),
            svc("Amazon Relational Database Service", 286.75, 286.75, [
                R("Instancia RDS", "rootlenses-prod", detail="db.r6g.large · postgres · 200 GiB · Multi-AZ", state="available"),
                R("Instancia RDS", "rootlenses-staging", detail="db.t4g.medium · postgres · 50 GiB", state="available"),
            ]),
            svc("EC2 - Other", 96.40, 96.40, [
                R("Volumen EBS", "vol-0aa11bb22cc33dd44", name="api-prod-1", detail="gp3 · 100 GiB · adjunto", state="in-use"),
                R("Volumen EBS", "vol-0ee55ff66aa77bb88", detail="gp2 · 500 GiB · SIN ADJUNTAR", state="available"),
                R("Snapshot EBS", "snap-0123456789abcdef0", detail="100 GiB · 2026-03-02", state="completed"),
                R("NAT Gateway", "nat-0fedcba9876543210", name="main-nat", detail="vpc-0abc1234", state="available"),
            ]),
            svc("Amazon Simple Storage Service", 54.12, 50.02, [
                R("Bucket S3", "rootlenses-assets-prod", detail="creado 2024-06-11"),
                R("Bucket S3", "rootlenses-backups", detail="creado 2024-06-11"),
            ]),
            svc("Amazon Virtual Private Cloud", 38.90, 38.90, [
                R("VPC", "vpc-0abc1234", name="main", detail="10.0.0.0/16", state="available"),
                R("Elastic IP", "3.88.12.45", detail="i-0a1b2c3d4e5f60001"),
                R("Elastic IP", "52.4.77.120", detail="SIN ASOCIAR"),
            ]),
            svc("AmazonCloudWatch", 21.33, 21.33, [
                R("Alarma CloudWatch", "api-5xx-high", detail="HTTPCode_Target_5XX_Count", state="OK"),
                R("Log Group", "/ecs/api-prod", detail="12.4 GiB · SIN RETENCION"),
                R("Log Group", "/aws/lambda/thumbnailer", detail="0.3 GiB · 30 dias"),
            ]),
            svc("AWS Key Management Service", 4.00, 4.00, []),
            svc("Amazon Route 53", 1.50, 1.50, [
                R("Hosted Zone", "Z0123456789ABCDEFGHIJ", region="global", name="rootlenses.com.", detail="24 registros", state="publica"),
            ]),
        ],
        "not_inventoried": [
            {"service": "AWS Support (Business)", "amount": 100.00, "amount_region": 100.00},
            {"service": "Amazon Simple Email Service", "amount": 2.10, "amount_region": 2.10},
        ],
    }


# --------------------------------------------------------------------------
# Render HTML
# --------------------------------------------------------------------------

EXTRA_CSS = """
  .chips { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }
  .chip { background:#EEF5F2; color:#16614D; border-radius:999px; padding:4px 12px; font-size:12px; font-weight:600; }
  .card-head { display:flex; justify-content:space-between; align-items:baseline; gap:12px; }
  .card-head .cost { font-size:15px; font-weight:700; color:#16614D; white-space:nowrap; }
  .flag { color:#C94A3A; font-weight:600; }
  details summary { cursor:pointer; color:#16614D; font-size:13px; margin-bottom:8px; }
  td code { font-size:12px; }
"""

# Detalles que suelen indicar costo sin uso.
FLAGS = ("SIN ADJUNTAR", "SIN ASOCIAR", "SIN RETENCION")


def _cell(text):
    t = html.escape(str(text))
    for f in FLAGS:
        t = t.replace(f, f'<span class="flag">{f}</span>')
    return t


def render_service_card(svc, region):
    res = svc["resources"]
    counts = Counter(r["type"] for r in res)
    chips = "".join(f'<span class="chip">{html.escape(t)}: {n}</span>' for t, n in counts.most_common())
    if not res:
        body = f'<p class="muted">No se encontraron recursos en {html.escape(region)}. ' \
               f'El costo puede venir de otra region o de uso sin recurso persistente.</p>'
    else:
        rows = "".join(
            f'<tr><td>{_cell(r["type"])}</td><td><code>{_cell(r["id"])}</code></td><td>{_cell(r["name"])}</td>'
            f'<td>{_cell(r["detail"])}</td><td>{_cell(r["state"])}</td><td>{_cell(r["region"])}</td></tr>'
            for r in sorted(res, key=lambda r: (r["type"], r["id"]))
        )
        table = (f'<table><thead><tr><th>Tipo</th><th>ID</th><th>Nombre</th><th>Detalle</th>'
                 f'<th>Estado</th><th>Region</th></tr></thead><tbody>{rows}</tbody></table>')
        body = f'<details{" open" if len(res) <= 25 else ""}><summary>{len(res)} recursos</summary>{table}</details>'
    other = svc["amount"] - svc["amount_region"]
    other_note = f' <span class="muted">({fmt_money(other)} en otras regiones)</span>' if other > 0.005 else ""
    return f'''<div class="card">
      <div class="card-head"><h2>{html.escape(svc["service"])}</h2>
        <span class="cost">{fmt_money(svc["amount"])}{other_note}</span></div>
      <div class="chips">{chips}</div>
      {body}
    </div>'''


def render_html(data):
    services = data["services"]
    region = data["region"]
    billed_total = sum(s["amount"] for s in services) + sum(s["amount"] for s in data["not_inventoried"])
    n_resources = sum(len(s["resources"]) for s in services)
    n_flags = sum(1 for s in services for r in s["resources"] if any(f in r["detail"] for f in FLAGS))

    errors_html = errors_card(data.get("errors"))

    all_rows = sorted(
        [(s["service"], s["amount"], len(s["resources"]), True) for s in services]
        + [(s["service"], s["amount"], None, False) for s in data["not_inventoried"]],
        key=lambda x: x[1], reverse=True,
    )
    summary_rows = "".join(
        f'<tr><td>{html.escape(name)}</td><td class="num">{fmt_money(amount)}</td>'
        f'<td class="num">{n if inv else "<span class=muted>sin inventario</span>"}</td></tr>'
        for name, amount, n, inv in all_rows
    )
    chart_rows = [{"service": s["service"], "amount": s["amount"]} for s in services[:10]]

    not_inv_note = ""
    if data["not_inventoried"]:
        names = ", ".join(html.escape(s["service"]) for s in data["not_inventoried"])
        not_inv_note = f'<p class="muted">Sin inventario automatico (solo costo): {names}.</p>'

    cards = "".join(render_service_card(s, region) for s in services)

    return f'''<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<title>Recursos AWS facturados — {html.escape(str(data.get("account_id") or ""))}</title>
<style>
{BASE_CSS}
{EXTRA_CSS}
</style>
</head>
<body>
  <h1>Recursos de servicios facturados — cuenta AWS {html.escape(str(data.get("account_id") or "N/D"))}</h1>
  <div class="sub">Costos: {data["range"]["start"]} a {data["range"]["end"]} (ultimo mes completo) &middot;
    Inventario en region <b>{html.escape(region)}</b> + servicios globales &middot; Generado: {data["generated_at"]}</div>

  {errors_html}

  <div class="grid">
    <div class="stat"><div class="stat-label">Costo del mes (servicios con costo)</div>
      <div class="stat-value">{fmt_money(billed_total)}</div></div>
    <div class="stat"><div class="stat-label">Servicios cobrados</div>
      <div class="stat-value">{len(services) + len(data["not_inventoried"])}</div>
      <div class="stat-sub">{len(services)} con inventario &middot; {len(data["not_inventoried"])} solo costo</div></div>
    <div class="stat"><div class="stat-label">Recursos encontrados</div>
      <div class="stat-value">{n_resources}</div></div>
    <div class="stat"><div class="stat-label">Posible desperdicio</div>
      <div class="stat-value">{n_flags}</div>
      <div class="stat-sub">Volumenes sin adjuntar, IPs sin asociar, logs sin retencion</div></div>
  </div>

  <div class="card">
    <h2>Costo por servicio inventariado (top 10)</h2>
    {svg_bar_chart(chart_rows, "service")}
  </div>

  <div class="card">
    <h2>Servicios cobrados</h2>
    <table><thead><tr><th>Servicio</th><th class="num">Costo mes</th><th class="num">Recursos</th></tr></thead>
    <tbody>{summary_rows}</tbody></table>
    {not_inv_note}
  </div>

  {cards}

  <footer>Generado con app/main.py recursos &middot; Costos de AWS Cost Explorer, inventario con llamadas de solo lectura.</footer>
</body>
</html>'''


def csv_tables(data):
    services = (["servicio", "costo_usd", "costo_region_usd", "recursos", "inventario"],
                [[s["service"], round(s["amount"], 2), round(s["amount_region"], 2), len(s["resources"]), "si"]
                 for s in data["services"]]
                + [[s["service"], round(s["amount"], 2), round(s["amount_region"], 2), "", "no"]
                   for s in data["not_inventoried"]])
    resources = (["servicio", "tipo", "id", "nombre", "detalle", "estado", "region"],
                 [[s["service"], r["type"], r["id"], r["name"], r["detail"], r["state"], r["region"]]
                  for s in data["services"] for r in s["resources"]])
    return {"servicios_cobrados": services, "recursos": resources}
