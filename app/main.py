#!/usr/bin/env python3
"""
CLI de reportes de AWS (solo lectura). Punto de entrada unico.

  app/main.py costos    -> reporte de costos (tendencia, servicios, pronostico, RI/SP, budgets)
  app/main.py recursos  -> inventario de recursos de los servicios que se estan cobrando

Cada ejecucion crea una carpeta en reports/ con todo el reporte. Ver: app/main.py --help
"""

from pathlib import Path
from typing import Annotated, Optional

import typer
from rich.console import Console

import costs
import resources
from common import REPORTS_DIR, CliError, make_session, write_report_folder

console = Console(stderr=True, soft_wrap=True)

app = typer.Typer(
    name="main.py",
    no_args_is_help=True,
    rich_markup_mode="rich",
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=f"""
Reportes de AWS en HTML, [bold]solo lectura[/bold]: no crea, modifica ni elimina recursos.

[bold]Uso[/bold]

  [cyan]app/main.py costos[/cyan]   [dim]\\[opciones][/dim]   Reporte de costos de la cuenta
  [cyan]app/main.py recursos[/cyan] [dim]\\[opciones][/dim]   Inventario de recursos de los servicios cobrados

[bold]Ejemplos[/bold]

  app/main.py costos --profile rootlenses
  app/main.py costos --profile rootlenses --months 12
  app/main.py costos --profile rootlenses --sin-ahorro
  app/main.py recursos --profile rootlenses --region us-east-1
  app/main.py costos --demo                 [dim]# datos de ejemplo, sin llamar a AWS[/dim]
  app/main.py recursos --help               [dim]# opciones de cada subcomando[/dim]

[bold]Salida[/bold]

  Cada ejecucion crea una carpeta [green]reports/<tipo>_<AAAAMMDD_HHMMSS>/[/green] con:
    reporte.html   dashboard autocontenido (abrir en el navegador)
    datos.json     datos crudos del reporte
    *.csv          tablas del reporte, listas para Excel/Sheets

[bold]Requisitos[/bold]

  - Activar el entorno: [cyan]source .venv/bin/activate[/cyan] (o pip install -r requirements.txt)
  - Credenciales AWS: --profile, AWS_PROFILE o variables de entorno.
  - Permisos: ReadOnlyAccess/ViewOnlyAccess + ce:Get*, budgets:ViewBudget, compute-optimizer:Get*.
  - Costo: cada llamada a Cost Explorer cuesta USD 0.01 (costos ~8-11, recursos ~1).

Carpeta de reportes por defecto: {REPORTS_DIR}
""",
)

# Opciones compartidas
Profile = Annotated[Optional[str], typer.Option("--profile", "-p", help="Perfil de AWS CLI. Sin el, usa AWS_PROFILE o las credenciales por defecto.", show_default=False)]
OutputDir = Annotated[Path, typer.Option("--output-dir", "-o", help="Carpeta donde se crea la carpeta del reporte.", file_okay=False)]
Demo = Annotated[bool, typer.Option("--demo", help="Usa datos de ejemplo, sin llamar a AWS (para probar el reporte).")]


def _finish(kind, html_doc, data, tables, output_dir):
    folder = write_report_folder(output_dir, kind, html_doc, data, tables)
    console.print(f"[green]Reporte generado:[/green] {folder}")
    for f in sorted(folder.iterdir()):
        console.print(f"  - {f.name}")
    if data.get("errors"):
        console.print("[yellow]Avisos:[/yellow]")
        for e in data["errors"]:
            console.print(f"  - {e}", markup=False, highlight=False)


@app.command("costos")
def cmd_costos(
    profile: Profile = None,
    months: Annotated[int, typer.Option("--months", "-m", min=1, max=13, help="Meses completos hacia atras a incluir (Cost Explorer guarda ~13).")] = 6,
    region: Annotated[Optional[str], typer.Option("--region", "-r", help="Region para el rightsizing de Compute Optimizer. Default: la del perfil, o us-east-1.", show_default=False)] = None,
    sin_ahorro: Annotated[bool, typer.Option("--sin-ahorro", help="Omite la seccion de oportunidades de ahorro (ahorra ~2-5 llamadas a Cost Explorer).")] = False,
    output_dir: OutputDir = REPORTS_DIR,
    demo: Demo = False,
):
    """
    Reporte de [bold]costos[/bold]: tendencia mensual, costo por servicio y por cuenta,
    pronostico a 30 dias, utilizacion de RI/Savings Plans, budgets y [bold]oportunidades de ahorro[/bold].

    Oportunidades de ahorro (estimaciones de AWS, no se aplica ningun cambio):
      - Compra de Compute Savings Plans y de Reserved Instances (RDS, ElastiCache, OpenSearch, Redshift).
      - Rightsizing de EC2, EBS y Lambda con Compute Optimizer en --region (requiere tenerlo activado).

    Crea [green]reports/costos_<timestamp>/[/green] con reporte.html, datos.json,
    tendencia_mensual.csv, costo_por_servicio.csv, costo_por_cuenta.csv, budgets.csv y ahorro.csv.

    [bold]Ejemplo:[/bold] app/main.py costos --profile rootlenses --months 12 --region us-east-1
    """
    if demo:
        data = costs.demo_data(months)
        if sin_ahorro:
            data["savings"] = None
    else:
        session = make_session(profile, region)
        with console.status("Consultando Cost Explorer..."):
            data = costs.collect_live_data(session, months, region, include_savings=not sin_ahorro)
    if data.get("savings"):
        console.print(f"[green]Ahorro potencial:[/green] ${costs.savings.total(data['savings']):,.2f}/mes "
                      f"en {len(data['savings']['items'])} oportunidades")
    _finish("costos_demo" if demo else "costos", costs.render_html(data), data, costs.csv_tables(data), output_dir)


@app.command("recursos")
def cmd_recursos(
    profile: Profile = None,
    region: Annotated[Optional[str], typer.Option("--region", "-r", help="Region a inventariar. Default: la del perfil, o us-east-1.", show_default=False)] = None,
    output_dir: OutputDir = REPORTS_DIR,
    demo: Demo = False,
):
    """
    Inventario de [bold]recursos[/bold] de los servicios que se estan cobrando.

    1. Toma de Cost Explorer todos los servicios con costo > 0 en el ultimo mes completo.
    2. Lista los recursos de esos servicios en --region (Route 53 y CloudFront son globales).
    3. Marca posible desperdicio: volumenes sin adjuntar, IPs sin asociar, logs sin retencion.

    Crea [green]reports/recursos_<timestamp>/[/green] con reporte.html, datos.json,
    servicios_cobrados.csv y recursos.csv.

    [bold]Ejemplo:[/bold] app/main.py recursos --profile rootlenses --region us-east-1
    """
    if demo:
        data = resources.demo_data(region or "us-east-1")
    else:
        session = make_session(profile, region)
        with console.status("Consultando servicios cobrados...") as status:
            data = resources.collect_live_data(session, region,
                                               progress=lambda name: status.update(f"Inventariando {name}..."))
    _finish("recursos_demo" if demo else "recursos", resources.render_html(data), data, resources.csv_tables(data), output_dir)


def main():
    try:
        app()
    except CliError as e:
        console.print(f"[red]Error:[/red] {e}", highlight=False)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
