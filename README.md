# Reportes de costos y recursos de AWS

Herramienta de línea de comandos que genera dashboards HTML sobre una cuenta de AWS:

- **`costos`**: tendencia de gasto, costo por servicio y por cuenta, pronóstico, utilización de RI/Savings Plans, budgets y **oportunidades de ahorro**.
- **`recursos`**: inventario de los recursos que existen en los servicios que se están cobrando, con alertas de posible desperdicio.

> **Solo lectura.** El programa únicamente usa llamadas `Get*`, `List*` y `Describe*`. No crea, modifica ni elimina nada en la cuenta.

---

## Instalación

Requiere Python 3.10 o superior.c

```bash
cd RootlensesScript
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

En cada sesión nueva de terminal, activa el entorno antes de usar el programa:

```bash
source .venv/bin/activate
```

## Credenciales

El programa usa las credenciales estándar de AWS. Cualquiera de estas opciones sirve:

```bash
app/main.py costos --profile rootlenses      # perfil de ~/.aws/config
export AWS_PROFILE=rootlenses                # o por variable de entorno
aws sso login --profile rootlenses           # si el perfil usa SSO, iniciar sesión primero
```

---

## Uso rápido

```bash
app/main.py --help                                     # ayuda general
app/main.py costos --profile rootlenses                # reporte de costos (últimos 6 meses)
app/main.py recursos --profile rootlenses -r us-east-1 # inventario de recursos
app/main.py costos --demo                              # probar sin llamar a AWS
```

Cada subcomando tiene su propia ayuda: `app/main.py costos --help` y `app/main.py recursos --help`.

---

## `costos`: reporte de costos

```bash
app/main.py costos [opciones]
```

| Opción | Corta | Default | Descripción |
|---|---|---|---|
| `--profile` | `-p` | credenciales por defecto | Perfil de AWS CLI |
| `--months` | `-m` | `6` | Meses completos hacia atrás (1–13) |
| `--region` | `-r` | región del perfil o `us-east-1` | Región para el rightsizing de Compute Optimizer |
| `--sin-ahorro` | | desactivado | Omite la sección de oportunidades de ahorro |
| `--output-dir` | `-o` | `reports/` | Carpeta donde se crea el reporte |
| `--demo` | | desactivado | Usa datos de ejemplo, sin llamar a AWS |

**Qué incluye el reporte**

- Costo total del periodo, último mes completo con variación contra el mes anterior, y gasto del mes en curso.
- Pronóstico de los próximos 30 días.
- Gráfico de tendencia mensual y top 10 de servicios por costo.
- Costo por cuenta vinculada (si la cuenta es la principal de una organización).
- Utilización de Reserved Instances y Savings Plans.
- Budgets y su porcentaje de uso.
- **Oportunidades de ahorro**: recomendaciones de AWS con el ahorro mensual estimado.
  - Compra de Compute Savings Plans (1 año, sin pago inicial).
  - Compra de Reserved Instances para RDS, ElastiCache, OpenSearch y Redshift (solo si esos servicios tienen costo).
  - Rightsizing de EC2, EBS y Lambda con Compute Optimizer en `--region`.

Las recomendaciones de compra y las de rightsizing se solapan: si reduces el tamaño de una instancia, el compromiso recomendado baja. Por eso el total de ahorro es una estimación y no una suma exacta.

**Ejemplos**

```bash
app/main.py costos -p rootlenses -m 12                  # un año de historial
app/main.py costos -p rootlenses -r us-west-2           # rightsizing en us-west-2
app/main.py costos -p rootlenses --sin-ahorro           # más rápido y barato
```

## `recursos`: inventario de recursos cobrados

```bash
app/main.py recursos [opciones]
```

| Opción | Corta | Default | Descripción |
|---|---|---|---|
| `--profile` | `-p` | credenciales por defecto | Perfil de AWS CLI |
| `--region` | `-r` | región del perfil o `us-east-1` | Región a inventariar |
| `--output-dir` | `-o` | `reports/` | Carpeta donde se crea el reporte |
| `--demo` | | desactivado | Usa datos de ejemplo, sin llamar a AWS |

**Cómo funciona**

1. Consulta Cost Explorer y toma todos los servicios con costo mayor a 0 en el último mes completo.
2. Lista los recursos de esos servicios en la región indicada. Route 53 y CloudFront son globales y se listan una sola vez.
3. Genera un dashboard con una tarjeta por servicio: conteo por tipo de recurso y tabla con ID, nombre, detalle, estado y región.

**Servicios con inventario**: EC2, EBS, snapshots, NAT Gateways, VPC, Elastic IPs, RDS/Aurora, S3, Lambda, ECS, EKS, ECR, ElastiCache, DynamoDB, Load Balancers, EFS, CloudWatch (alarmas y log groups), KMS, Secrets Manager, SNS, SQS, API Gateway, OpenSearch, WAF, CloudFront y Route 53.

Los servicios cobrados que no están en la lista (por ejemplo AWS Support) aparecen solo con su costo, marcados como "sin inventario".

**Posible desperdicio** (resaltado en rojo): volúmenes EBS sin adjuntar, Elastic IPs sin asociar y log groups sin política de retención.

Si un servicio tiene costo en otras regiones, la tarjeta lo indica. Para verlas, vuelve a ejecutar con otro `--region`.

---

## Salida

Cada ejecución crea una carpeta nueva con fecha y hora:

```
reports/
├── costos_20261218_173653/
│   ├── reporte.html            # dashboard, abrir en el navegador
│   ├── datos.json              # datos crudos del reporte
│   ├── tendencia_mensual.csv
│   ├── costo_por_servicio.csv
│   ├── costo_por_cuenta.csv
│   ├── budgets.csv
│   └── ahorro.csv
└── recursos_20261218_173717/
    ├── reporte.html
    ├── datos.json
    ├── servicios_cobrados.csv
    └── recursos.csv
```

- `reporte.html` es autocontenido: se puede compartir o adjuntar sin otros archivos.
- Los CSV abren directo en Excel o Google Sheets.
- Con `--demo`, las carpetas se llaman `costos_demo_…` y `recursos_demo_…`.

Para abrir el último reporte en macOS:

```bash
open "$(ls -td reports/costos_*/ | head -1)reporte.html"
```

---

## Permisos de IAM

La forma más simple es asignar la política administrada `ReadOnlyAccess` (o `ViewOnlyAccess`) y agregar esta política para costos y ahorro:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "ce:GetCostForecast",
        "ce:GetReservationUtilization",
        "ce:GetSavingsPlansUtilization",
        "ce:GetSavingsPlansPurchaseRecommendation",
        "ce:GetReservationPurchaseRecommendation",
        "budgets:ViewBudget",
        "compute-optimizer:GetEC2InstanceRecommendations",
        "compute-optimizer:GetEBSVolumeRecommendations",
        "compute-optimizer:GetLambdaFunctionRecommendations"
      ],
      "Resource": "*"
    }
  ]
}
```

Si falta algún permiso, el reporte se genera igual. La sección afectada aparece en el recuadro **"Permisos faltantes / secciones no disponibles"** y en la terminal como aviso.

**Compute Optimizer** debe estar activado en la cuenta para las recomendaciones de rightsizing. Es gratis y se activa desde la consola de Compute Optimizer. Tarda unas 12 horas en generar recomendaciones. Mientras no esté activado, el reporte muestra una nota.

## Costo de uso

Cada llamada a la API de Cost Explorer cuesta **USD 0.01**. Las demás llamadas no tienen costo.

| Comando | Llamadas a Cost Explorer | Costo aproximado |
|---|---|---|
| `costos` | 8–11 | USD 0.08–0.11 |
| `costos --sin-ahorro` | ~6 | USD 0.06 |
| `recursos` | 1 | USD 0.01 |
| `--demo` | 0 | gratis |

Las cuentas grandes pueden necesitar más llamadas por paginación.

---

## Problemas comunes

| Mensaje | Causa y solución |
|---|---|
| `ModuleNotFoundError: No module named 'typer'` | El entorno no está activado: `source .venv/bin/activate` |
| `No se encontraron credenciales de AWS` | Pasa `--profile`, exporta `AWS_PROFILE` o ejecuta `aws sso login` |
| `Perfil de AWS no encontrado` | El nombre no existe en `~/.aws/config`. Revisa con `aws configure list-profiles` |
| `Credenciales de AWS invalidas: ExpiredToken` | La sesión expiró. Vuelve a iniciar sesión (`aws sso login`) |
| `AccessDeniedException` en "Permisos faltantes" | Al usuario o rol le falta ese permiso. Ver [Permisos de IAM](#permisos-de-iam) |
| `Compute Optimizer no esta activado` | Actívalo en la consola. Ver [Permisos de IAM](#permisos-de-iam) |
| Un servicio tiene costo pero 0 recursos | El costo viene de otra región o de uso sin recurso persistente (por ejemplo, transferencia de datos) |

---

## Estructura del código

```
app/
├── main.py        # CLI (único ejecutable): subcomandos costos y recursos
├── costs.py       # recolección y render del reporte de costos
├── savings.py     # oportunidades de ahorro (Cost Explorer + Compute Optimizer)
├── resources.py   # inventario de recursos por servicio
└── common.py      # sesión AWS, manejo de errores, gráficos SVG, estilos, escritura de reportes
```

**Agregar un servicio al inventario**: escribe una función `inv_<servicio>(c, region)` en `resources.py` que devuelva una lista de `_res(...)`, y regístrala en el diccionario `INVENTORY` con el nombre del servicio tal como aparece en Cost Explorer.
