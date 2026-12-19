"""Utilidades compartidas: sesion AWS, manejo de errores, graficos SVG, estilos y escritura de reportes."""

import csv
import datetime
import html
import json
from pathlib import Path

try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError, ProfileNotFound
except ImportError:  # el error se reporta en make_session
    boto3 = None

REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports"


class CliError(Exception):
    """Error que se muestra al usuario sin traceback."""


# --------------------------------------------------------------------------
# Sesion y llamadas a AWS
# --------------------------------------------------------------------------

def make_session(profile=None, region=None):
    if boto3 is None:
        raise CliError("Falta boto3. Instala dependencias con: pip install -r requirements.txt")
    try:
        return boto3.Session(profile_name=profile, region_name=region) if profile else boto3.Session(region_name=region)
    except ProfileNotFound as e:
        raise CliError(f"Perfil de AWS no encontrado: {e}")


def get_caller_identity(session):
    """Valida credenciales. Lanza CliError con un mensaje claro si no son validas."""
    try:
        ident = session.client("sts").get_caller_identity()
    except NoCredentialsError:
        raise CliError("No se encontraron credenciales de AWS. Usa --profile o configura AWS_PROFILE / variables de entorno.")
    except ClientError as e:
        err = e.response["Error"]
        raise CliError(f"Credenciales de AWS invalidas: {err['Code']} - {err.get('Message')}")
    except BotoCoreError as e:
        raise CliError(f"No se pudo conectar con AWS: {e}")
    return {"account_id": ident.get("Account"), "arn": ident.get("Arn")}


def cost_and_usage_pages(ce, **kwargs):
    """Llama get_cost_and_usage siguiendo NextPageToken; devuelve todos los ResultsByTime."""
    results = []
    while True:
        resp = ce.get_cost_and_usage(**kwargs)
        results.extend(resp["ResultsByTime"])
        token = resp.get("NextPageToken")
        if not token:
            return results
        kwargs["NextPageToken"] = token


_NO_DATA_CODES = {"DataUnavailableException", "NotFoundException"}


def safe_call(errors, label, fn, default):
    """Ejecuta fn(); si falla, registra el error en 'errors' y devuelve 'default'."""
    try:
        return fn()
    except ClientError as e:
        err = e.response["Error"]
        if err["Code"] not in _NO_DATA_CODES:
            errors.append(f"{label}: {err['Code']} - {err.get('Message')}")
        return default
    except BotoCoreError as e:
        errors.append(f"{label}: {e}")
        return default


# --------------------------------------------------------------------------
# Formato, graficos y estilos
# --------------------------------------------------------------------------

PALETTE = ["#1F8C6B", "#16614D", "#9C4A0F", "#C97A3A", "#2F6F8F",
           "#6B8C9C", "#8C6B3F", "#4F6B3F", "#7A3F6B", "#3F5A7A"]


def svg_line_chart(points, width=720, height=260, pad=42):
    if not points:
        return "<p>Sin datos.</p>"
    values = [p["amount"] for p in points]
    vmax = max(values) * 1.15 if max(values) > 0 else 1
    vmin = 0
    n = len(points)
    step_x = (width - 2 * pad) / max(n - 1, 1)

    def x_at(i):
        return pad + i * step_x

    def y_at(v):
        return height - pad - (v - vmin) / (vmax - vmin) * (height - 2 * pad)

    coords = [(x_at(i), y_at(p["amount"])) for i, p in enumerate(points)]
    path = "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    area = path + f" L {coords[-1][0]:.1f},{height - pad} L {coords[0][0]:.1f},{height - pad} Z"

    gridlines = ""
    for frac in (0, 0.25, 0.5, 0.75, 1.0):
        gy = height - pad - frac * (height - 2 * pad)
        label = vmin + frac * (vmax - vmin)
        gridlines += (f'<line x1="{pad}" y1="{gy:.1f}" x2="{width - pad}" y2="{gy:.1f}" '
                      f'stroke="#E3E3E3" stroke-width="1"/>'
                      f'<text x="{pad - 8}" y="{gy + 4:.1f}" font-size="11" fill="#666" '
                      f'text-anchor="end">${label:,.0f}</text>')

    labels = ""
    label_every = max(1, n // 8)
    for i, p in enumerate(points):
        if i % label_every == 0 or i == n - 1:
            labels += (f'<text x="{x_at(i):.1f}" y="{height - pad + 18}" font-size="10" '
                       f'fill="#666" text-anchor="middle">{p["period"][:7]}</text>')

    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="#1F8C6B"/>'
        f'<title>{pt["period"]}: ${pt["amount"]:,.2f}</title>'
        for (x, y), pt in zip(coords, points)
    )

    return f'''<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">
      {gridlines}
      <path d="{area}" fill="#1F8C6B" fill-opacity="0.12" stroke="none"/>
      <path d="{path}" fill="none" stroke="#1F8C6B" stroke-width="2.4"/>
      {dots}
      {labels}
    </svg>'''


def svg_bar_chart(rows, key, width=720, bar_h=26, gap=10, pad_left=190):
    if not rows:
        return "<p>Sin datos.</p>"
    vmax = max(r["amount"] for r in rows) or 1
    height = len(rows) * (bar_h + gap) + gap
    bars = ""
    for i, r in enumerate(rows):
        y = gap + i * (bar_h + gap)
        w = (r["amount"] / vmax) * (width - pad_left - 90)
        color = PALETTE[i % len(PALETTE)]
        label = html.escape(str(r[key]))
        bars += (
            f'<text x="{pad_left - 10}" y="{y + bar_h/2 + 4}" font-size="12" fill="#222" '
            f'text-anchor="end">{label}</text>'
            f'<rect x="{pad_left}" y="{y}" width="{max(w,2):.1f}" height="{bar_h}" rx="4" fill="{color}"/>'
            f'<text x="{pad_left + max(w,2) + 8:.1f}" y="{y + bar_h/2 + 4}" font-size="12" fill="#333">'
            f'${r["amount"]:,.2f}</text>'
        )
    return f'''<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" xmlns="http://www.w3.org/2000/svg">
      {bars}
    </svg>'''


BASE_CSS = """
  :root { --accent:#1F8C6B; --accent2:#16614D; --bg:#F7F8F7; }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, Calibri, Arial, sans-serif; background:var(--bg); margin:0; padding:32px; color:#222; }
  h1 { font-size:26px; margin-bottom:4px; }
  .sub { color:#666; font-size:13px; margin-bottom:28px; }
  .grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(220px,1fr)); gap:16px; margin-bottom:24px; }
  .stat { background:#fff; border-radius:10px; padding:18px 20px; box-shadow:0 1px 3px rgba(0,0,0,0.08); }
  .stat-label { font-size:12px; color:#777; text-transform:uppercase; letter-spacing:.03em; }
  .stat-value { font-size:28px; font-weight:700; color:var(--accent2); margin-top:4px; }
  .stat-sub { font-size:12px; color:#888; margin-top:4px; }
  .card { background:#fff; border-radius:10px; padding:22px 24px; margin-bottom:20px; box-shadow:0 1px 3px rgba(0,0,0,0.08); }
  .card.warn { background:#FFF8EE; border:1px solid #F0D9A8; }
  h2 { font-size:17px; margin:0 0 14px 0; color:#222; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:8px 10px; border-bottom:1px solid #eee; }
  th { color:#777; font-weight:600; font-size:11px; text-transform:uppercase; }
  .budget-bar { display:inline-block; width:120px; height:8px; background:#eee; border-radius:4px; overflow:hidden; vertical-align:middle; margin-right:6px; }
  .budget-bar div { height:100%; }
  footer { color:#999; font-size:11px; margin-top:24px; }
  td.num, th.num { text-align:right; white-space:nowrap; }
  .muted { color:#888; font-size:12px; }
"""


def fmt_money(amount, unit="USD"):
    return f"${amount:,.2f}" if unit == "USD" else f"{amount:,.2f} {html.escape(str(unit))}"


def fmt_pct(value):
    return f"{float(value):.1f}%" if value not in (None, "") else "N/D"


def errors_card(errors):
    if not errors:
        return ""
    items = "".join(f"<li>{html.escape(e)}</li>" for e in errors)
    return f'''<div class="card warn">
      <h3>Permisos faltantes / secciones no disponibles</h3>
      <ul>{items}</ul>
    </div>'''


# --------------------------------------------------------------------------
# Salida: una carpeta por reporte
# --------------------------------------------------------------------------

def write_report_folder(output_dir, kind, html_doc, data, tables):
    """
    Crea <output_dir>/<kind>_<timestamp>/ con:
      reporte.html   dashboard autocontenido (sin dependencias externas)
      datos.json     datos crudos usados para el reporte
      <tabla>.csv    una tabla por cada entrada de 'tables' ({nombre: (encabezados, filas)})
    Devuelve la ruta de la carpeta.
    """
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    folder, n = Path(output_dir) / f"{kind}_{stamp}", 1
    while True:  # dos reportes en el mismo segundo: agrega sufijo _2, _3...
        try:
            folder.mkdir()
            break
        except FileExistsError:
            n += 1
            folder = Path(output_dir) / f"{kind}_{stamp}_{n}"
    (folder / "reporte.html").write_text(html_doc, encoding="utf-8")
    (folder / "datos.json").write_text(json.dumps(data, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    for name, (headers, rows) in tables.items():
        with open(folder / f"{name}.csv", "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(rows)
    return folder
