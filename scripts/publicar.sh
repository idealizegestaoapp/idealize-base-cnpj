#!/usr/bin/env bash
# Envia a pasta "out" para o Cloudflare R2 e só no fim troca o latest.json,
# para o Idealize nunca ler uma competência pela metade.
set -euo pipefail

: "${BASECNPJ_R2_ACCOUNT_ID:?faltou o segredo BASECNPJ_R2_ACCOUNT_ID}"
: "${BASECNPJ_R2_ACCESS_KEY_ID:?faltou o segredo BASECNPJ_R2_ACCESS_KEY_ID}"
: "${BASECNPJ_R2_SECRET_ACCESS_KEY:?faltou o segredo BASECNPJ_R2_SECRET_ACCESS_KEY}"
: "${BASECNPJ_R2_BUCKET:?faltou o segredo BASECNPJ_R2_BUCKET}"

export AWS_ACCESS_KEY_ID="$BASECNPJ_R2_ACCESS_KEY_ID"
export AWS_SECRET_ACCESS_KEY="$BASECNPJ_R2_SECRET_ACCESS_KEY"
export AWS_DEFAULT_REGION=auto
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
ENDPOINT="https://${BASECNPJ_R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
BUCKET="s3://${BASECNPJ_R2_BUCKET}"
S3="aws s3 --endpoint-url $ENDPOINT"

OUT="${1:-out}"
COMPETENCIA="$(cat "$OUT/competencia.txt")"
TESTE="${BASECNPJ_TESTE:-}"
if [ -n "$TESTE" ]; then
  PREFIXO="teste/${COMPETENCIA}"   # execução parcial (poucas UFs): não mexe na base oficial
else
  PREFIXO="v1/${COMPETENCIA}"
fi

aws configure set default.s3.max_concurrent_requests 64

echo "Enviando fatias para $BUCKET/$PREFIXO ..."
$S3 sync "$OUT/est" "$BUCKET/$PREFIXO/est" --only-show-errors \
  --content-type application/gzip
for f in manifest.json cnaes.json municipios.json; do
  $S3 cp "$OUT/$f" "$BUCKET/$PREFIXO/$f" --only-show-errors --content-type application/json
done

if [ -n "$TESTE" ]; then
  echo "Execução de teste publicada em $PREFIXO (latest.json não foi alterado)."
  exit 0
fi

ESTAB="$(python3 -c "import json;print(json.load(open('$OUT/manifest.json'))['estabelecimentos'])")"
cat > /tmp/latest.json <<EOF
{"versao":1,"competencia":"${COMPETENCIA}","prefixo":"${PREFIXO}/","estabelecimentos":${ESTAB},"publicado_em":"$(date -u +%Y-%m-%dT%H:%M:%SZ)"}
EOF
$S3 cp /tmp/latest.json "$BUCKET/latest.json" --only-show-errors --content-type application/json \
  --cache-control "no-cache"
echo "latest.json -> $PREFIXO"

# Mantém só a competência atual e a anterior.
ANTIGAS="$($S3 ls "$BUCKET/v1/" | awk '{print $2}' | sed 's#/$##' | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | head -n -2 || true)"
for c in $ANTIGAS; do
  echo "Apagando competência antiga: $c"
  $S3 rm "$BUCKET/v1/$c" --recursive --only-show-errors
done
echo "Publicação concluída."
