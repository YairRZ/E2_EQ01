#!/usr/bin/env bash
# FASE 6 — App de resultados y portal del proveedor (input + Glue + Athena + app).
# 0) Si cambian los ORIGENES, actualiza el CORS del bucket del lago (stack base) para que el portal suba archivos.
# 1) Empaqueta src/resultados y src/api (portal) y los sube al lago.
# 2) Despliega el stack cn-eq01-app: crawler de Glue sobre raw/resultados/, Lambda que consulta Athena,
#    API HTTP con JWT de Cognito, cliente web de Cognito (SRP) y grupo "analistas".
# 3) Corre el crawler una vez y espera a que termine (crea la tabla crawler_resultados).
# 4) Opcional: da de alta (o agrega al grupo) un usuario analista.
# 5) Imprime las variables que necesita la app de React en Amplify.
# Requiere los stacks cn-eq01-base, cn-eq01-ingesta y cn-eq01-curado.
# Uso:
#   bash scripts/fase6_desplegar.sh                                   # localhost como único origen CORS
#   ORIGENES="https://main.d123.amplifyapp.com,http://localhost:5173" bash scripts/fase6_desplegar.sh
#   ANALISTA=correo@ejemplo.com bash scripts/fase6_desplegar.sh      # además crea o agrega al analista
#   CORS_BUCKET=no bash scripts/fase6_desplegar.sh                    # no toca el stack base
set -euo pipefail
cd "$(dirname "$0")/.."
REGION="${AWS_REGION:-us-east-2}"
BASE="cn-eq01-base"
INGESTA="cn-eq01-ingesta"
STACK="cn-eq01-app"
ORIGENES="${ORIGENES:-http://localhost:5173}"

if [[ "$REGION" != "us-east-2" ]]; then
  echo "Esta solución solo se despliega en us-east-2. Región actual: $REGION"
  exit 1
fi
salida() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}
BUCKET=$(salida "$BASE" BucketLago)
echo "1/5 Bucket del lago: $BUCKET"

if [[ "${CORS_BUCKET:-si}" == "si" ]]; then
  echo "   CORS del bucket (stack $BASE) para: $ORIGENES"
  aws cloudformation deploy --region "$REGION" --stack-name "$BASE" \
    --template-file infra/fase1-base.yaml --no-fail-on-empty-changeset \
    --parameter-overrides "OrigenesWeb=$ORIGENES" \
    --tags proyecto=cn-eq01 entrega=E2_EQ01
fi

subir() {  # $1 carpeta en src/, $2 nombre -> imprime el hash del zip subido
  local zip_=/tmp/cn-eq01-$2.zip h
  rm -f "$zip_"
  (cd "src/$1" && zip -q -X "$zip_" app.py)
  h=$(python3 -c 'import hashlib,pathlib,sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest()[:12])' "$zip_")
  aws s3 cp "$zip_" "s3://$BUCKET/despliegue/fase6/$2-$h.zip" --region "$REGION" --sse AES256 --only-show-errors
  echo "$h"
}
H=$(subir resultados resultados); HP=$(subir api portal)
echo "2/5 Lambdas subidas (resultados $H, portal $HP). Desplegando $STACK con CORS para: $ORIGENES"

aws cloudformation deploy --region "$REGION" --stack-name "$STACK" \
  --template-file infra/fase6-app.yaml --capabilities CAPABILITY_NAMED_IAM \
  --no-fail-on-empty-changeset \
  --parameter-overrides Proyecto=cn-eq01 "HashResultados=$H" "HashPortal=$HP" "OrigenesWeb=$ORIGENES" \
  --tags proyecto=cn-eq01 entrega=E2_EQ01

CRAWLER=$(salida "$STACK" Crawler)
echo "3/5 Corriendo el crawler $CRAWLER (1-3 min) ..."
aws glue start-crawler --region "$REGION" --name "$CRAWLER" 2>/dev/null || echo "   (ya estaba corriendo)"
sleep 20
while [[ "$(aws glue get-crawler --region "$REGION" --name "$CRAWLER" --query Crawler.State --output text)" != "READY" ]]; do
  sleep 10
done
aws glue get-crawler --region "$REGION" --name "$CRAWLER" \
  --query "Crawler.LastCrawl.[Status,ErrorMessage]" --output text

POOL=$(salida "$STACK" UserPoolId)
if [[ -n "${ANALISTA:-}" ]]; then
  echo "4/5 Usuario analista: $ANALISTA"
  if ! aws cognito-idp admin-get-user --region "$REGION" --user-pool-id "$POOL" --username "$ANALISTA" >/dev/null 2>&1; then
    read -r -s -p "   Contraseña para $ANALISTA (12+ caracteres, mayúscula, número y símbolo): " PASS; echo
    aws cognito-idp admin-create-user --region "$REGION" --user-pool-id "$POOL" --username "$ANALISTA" \
      --user-attributes Name=email,Value="$ANALISTA" Name=email_verified,Value=true \
      --message-action SUPPRESS >/dev/null
    aws cognito-idp admin-set-user-password --region "$REGION" --user-pool-id "$POOL" \
      --username "$ANALISTA" --password "$PASS" --permanent
    unset PASS
  fi
  aws cognito-idp admin-add-user-to-group --region "$REGION" --user-pool-id "$POOL" \
    --username "$ANALISTA" --group-name analistas
  echo "   $ANALISTA está en el grupo analistas."
else
  echo "4/5 Sin ANALISTA: no se crea usuario (los usuarios existentes deben estar en el grupo analistas)."
fi

echo "5/5 Variables de entorno para la app en Amplify (y en .env.local para probar local):"
echo "VITE_AWS_REGION=$REGION"
echo "VITE_COGNITO_USER_POOL_ID=$POOL"
echo "VITE_COGNITO_CLIENT_ID=$(salida "$STACK" ClienteWebId)"
echo "VITE_API_RESULTADOS=$(salida "$STACK" ApiResultadosUrl)"
