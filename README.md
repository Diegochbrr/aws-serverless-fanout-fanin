# Pipeline Distribuido Serverless en AWS — Patrones Fan-Out y Fan-In

Solución **100% Serverless** en AWS para el procesamiento distribuido y paralelo de imágenes de productos e-commerce aplicando los patrones arquitectónicos **Fan-Out** y **Fan-In**, con infraestructura como código en **AWS SAM** y empaquetado compatible con Windows **sin requerir Docker**.

---

## Arquitectura de la Solución

```mermaid
flowchart LR
    S3In[("S3 Bucket\nuploads/{id}.jpg")] -->|Object Created| EB["Amazon EventBridge\nFiltro uploads/ y size > 0"]
    EB --> SFN["AWS Step Functions\nEstado Parallel (Fan-Out)"]
    SFN --> L1["Lambda Thumbnail\n200x200 px"]
    SFN --> L2["Lambda Web\n1280px Progresivo"]
    SFN --> L3["Lambda Mobile\n640px Ligero"]
    SFN --> L4["Lambda Metadata\nWidth, Height, EXIF"]
    L1 & L2 & L3 & L4 --> L5["Lambda Consolidator\n(Barrera Fan-In)"]
    L5 --> S3Out[("S3 Bucket\nreports/{id}.json")]
    SFN -.->|Catch de Errores| DLQ[("Amazon SQS\nDead Letter Queue")]
    DLQ --> L6["Lambda Reprocessor\nRedrive Bajo Demanda"]
    L6 -.-> SFN
```

### Características Principales
- **Patrón Fan-Out**: Al subir una imagen en `uploads/`, Amazon EventBridge activa AWS Step Functions, que distribuye el trabajo en paralelo hacia 4 funciones AWS Lambda independientes (`thumbnail`, `web`, `mobile`, `metadata`).
- **Patrón Fan-In**: El estado `Parallel` actúa como barrera de sincronización distribuida y entrega los resultados a `ConsolidatorFunction`, generando el reporte consolidado `reports/{imageId}.json`.
- **Manejo de Errores y Dead Letter Queue (+Punto Extra)**:
  - Reintentos con *Exponential Backoff + Full Jitter* para fallos transitorios de red/servicio.
  - *Fail-Fast* (`MaxAttempts: 0`) para imágenes corruptas (`InvalidImageError`), enviando el evento y su causa a **Amazon SQS (`ProcessingDLQ`)**.
  - Función `ReprocessorFunction` para reprocesar mensajes de la DLQ o imágenes puntuales de manera idempotente.
- **Observabilidad en CloudWatch**: Logs estructurados en JSON listos para *CloudWatch Logs Insights*, trazado completo de Step Functions y alarma automática sobre mensajes visibles en la DLQ.
- **Dashboard Web 100% Serverless**: Interfaz SPA servida desde **Amazon API Gateway (HTTP API) + AWS Lambda** para cargar imágenes mediante URLs pre-firmadas de S3, monitorear el grafo paralelo y tiempos en milisegundos de Step Functions, visualizar los artefactos y el JSON consolidado, probar el reprocesamiento de la DLQ y consultar logs de CloudWatch en tiempo real.
- **Empaquetado Linux sin Docker**: El script [`scripts/build_layer.py`](scripts/build_layer.py) descarga directamente las ruedas precompiladas de `Pillow` para Amazon Linux 2023 (`manylinux2014_x86_64`, `cp313`) en una Lambda Layer, permitiendo ejecutar `sam build` y `sam deploy` en Windows sin contenedores Docker.

---

## Estructura del Repositorio

```text
├── frontend/
│   ├── index.html                  # Interfaz SPA de demostración y observabilidad en tiempo real
│   ├── styles.css                  # Estilos visuales modernos responsivos
│   └── app.js                      # Cliente HTTP hacia S3 pre-signed URLs y API Gateway
├── layers/
│   ├── common/python/shared/       # Logger JSON estructurado, excepciones y utilidades S3/Pillow
│   └── pillow/                     # Capa AWS Lambda para Pillow (generada sin Docker)
├── scripts/
│   ├── build_layer.py              # Descarga binarios Linux x86_64 de Pillow sin Docker
│   ├── deploy.ps1                  # Validación, build y despliegue automatizado con AWS SAM
│   └── demo_pipeline.py            # Pruebas CLI opcionales en AWS
├── src/
│   ├── api/app.py                  # API Serverless para el Frontend (S3, Step Functions, Logs y DLQ)
│   ├── thumbnail/app.py            # Proceso paralelo 1: Miniatura (200x200 máx.)
│   ├── web/app.py                  # Proceso paralelo 2: Versión Web (1280px, JPEG progresivo)
│   ├── mobile/app.py               # Proceso paralelo 3: Versión Mobile (640px)
│   ├── metadata/app.py             # Proceso paralelo 4: Extracción técnica de metadatos
│   ├── consolidator/app.py         # Proceso Fan-In: Consolidación y escritura de reporte JSON
│   └── reprocessor/app.py          # Reprocesador de mensajes en SQS DLQ o imágenes puntuales
├── statemachine/
│   └── image_pipeline.asl.json     # Definición Amazon States Language (Step Functions)
├── tests/
│   ├── conftest.py                 # Configuración de rutas para pytest
│   └── test_pipeline.py            # Pruebas unitarias e integrales Fan-Out / Fan-In / DLQ
├── requirements-dev.txt            # Dependencias locales para pruebas y scripts
├── samconfig.toml                  # Configuración predeterminada de despliegue SAM
└── template.yaml                   # Infraestructura como Código (AWS SAM / CloudFormation)
```

---

## Requisitos Previos

- **Python 3.13** instalado (`py -3.13 --version`).
- **AWS CLI v2** configurado con credenciales de tu cuenta AWS (`aws configure`).
- **AWS SAM CLI** instalado (`sam --version`).
- *(No se requiere Docker).*

---

## Ejecución de Pruebas Locales

```powershell
# 1. Crear entorno virtual local e instalar dependencias de prueba
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# 2. Ejecutar suite completa de pruebas unitarias e integrales
.\.venv\Scripts\pytest.exe -v
```

---

## Construcción y Despliegue en AWS (Sin Docker)

### Opción recomendada (1 comando en PowerShell)

```powershell
# Solo validar y construir artefactos localmente:
.\scripts\deploy.ps1

# Validar, construir y desplegar en tu cuenta AWS:
.\scripts\deploy.ps1 -Deploy -Region us-east-1
```

### Opción paso a paso manual

```powershell
py -3.13 scripts/build_layer.py
sam validate --region us-east-1
sam build
sam deploy --resolve-s3 --capabilities CAPABILITY_IAM
```

---

## Pruebas End-to-End en AWS (Para Demostración)

Una vez desplegado el stack `serverless-image-pipeline`:

```powershell
# 1. Flujo completo exitoso (S3 -> EventBridge -> Fan-Out 4 Lambdas -> Fan-In JSON)
.\.venv\Scripts\python.exe scripts/demo_pipeline.py --action happy-path --image-id 12345

# 2. Simular fallo con imagen corrupta y verificar envío a SQS Dead Letter Queue
.\.venv\Scripts\python.exe scripts/demo_pipeline.py --action error-dlq --image-id 99999

# 3. Corregir imagen y reprocesar desde la SQS Dead Letter Queue
.\.venv\Scripts\python.exe scripts/demo_pipeline.py --action reprocess-dlq --image-id 99999
```

---

## Limpieza de Recursos (Evitar Costos)

Al finalizar la calificación, vacía el bucket S3 y elimina el stack completo:

```powershell
$BUCKET = aws cloudformation describe-stacks --stack-name serverless-image-pipeline --query "Stacks[0].Outputs[?OutputKey=='ImagesBucketName'].OutputValue" --output text
aws s3 rm "s3://$BUCKET" --recursive
sam delete --stack-name serverless-image-pipeline --no-prompts
```

