#!/usr/bin/env bash
# Envia a pasta "out" para o Cloudflare R2 e só no fim troca o latest.json,
# para o Idealize nunca ler uma competência pela metade.
set -euo pipefail

: "${BASECNPJ_R2_ACCOUNT_ID:?faltou o segredo BASECNPJ_R2_ACCOUNT_ID}"
: "${BASECNPJ_R2_ACCESS_KEY_ID:?faltou o segredo BASECNPJ_R2_ACCESS_KEY_ID}"
: "${BASECNPJ_R2_SECRET_ACCESS_KEY:?faltou o segredo BASECNPJ_R2_SECRET_ACCESS_KEY}"
: "${BASECNPJ_R2_BUCKET:?faltou o segredo BASECNPJ_R2_BUCKET}"

# Tolera segredos colados com espaço/quebra de linha, e o endpoint inteiro no lugar do Account ID.
limpa() { printf '%s' "$1" | tr -d '[:space:]'; }
ACCOUNT="$(limpa "$BASECNPJ_R2_ACCOUNT_ID" | sed -E 's#^https?://##; s#\.r2\.cloudflarestorage\.com.*$##; s#/.*$##')"
export AWS_ACCESS_KEY_ID="$(limpa "$BASECNPJ_R2_ACCESS_KEY_ID")"
export AWS_SECRET_ACCESS_KEY="$(limpa "$BASECNPJ_R2_SECRET_ACCESS_KEY")"
export AWS_DEFAULT_REGION=auto
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
ENDPOINT="https://${ACCOUNT}.r2.cloudflarestorage.com"
BUCKET="s3://$(limpa "$BASECNPJ_R2_BUCKET" | sed -E 's#^s3://##; s#/+$##')"
if ! printf '%s' "$ACCOUNT" | grep -Eq '^[0-9a-fA-F]{32}$'; then
  echo "AVISO: o Account ID não parece ter o formato esperado (32 caracteres hexadecimais). Tamanho lido: ${#ACCOUNT}."
fi
s3() { aws s3 --endpoint-url "$ENDPOINT" "$@"; }

if [ "${1:-}" = "--ler-competencia" ]; then
  s3 cp "$BUCKET/latest.json" - 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('competencia',''))"
  exit 0
fi

OUT="${1:-out}"
COMPETENCIA="$(cat "$OUT/competencia.txt")"
TESTE="${BASECNPJ_TESTE:-}"
if [ -n "$TESTE" ]; then
  PREFIXO="teste/${COMPETENCIA}"   # execução parcial (poucas UFs): não mexe na base oficial
else
  PREFIXO="v1/${COMPETENCIA}"
fi

# O R2 limita a taxa de escrita (SlowDown). Concorrência moderada, retentativa
# adaptativa e o sync repetido: cada nova passada só envia o que faltou.
aws configure set default.s3.max_concurrent_requests 16
export AWS_RETRY_MODE=adaptive
export AWS_MAX_ATTEMPTS=10

echo "Enviando fatias para $BUCKET/$PREFIXO ..."
ok=0
for tentativa in 1 2 3 4 5 6; do
  if s3 sync "$OUT/est" "$BUCKET/$PREFIXO/est" --only-show-errors \
      --content-type application/gzip; then
    ok=1; break
  fi
  echo "Passada $tentativa teve falhas de envio; aguardando e repetindo só o que faltou..."
  sleep $((tentativa * 30))
done
[ "$ok" = 1 ] || { echo "ERRO: não consegui enviar todas as fatias após 6 passadas."; exit 1; }
for f in manifest.json cnaes.json municipios.json; do
  s3 cp "$OUT/$f" "$BUCKET/$PREFIXO/$f" --only-show-errors --content-type application/json
done

if [ -n "$TESTE" ]; then
  echo "Execução de teste publicada em $PREFIXO (latest.json não foi alterado)."
  exit 0
fi

ESTAB="$(python3 -c "import json;print(json.load(open('$OUT/manifest.json'))['estabelecimentos'])")"
cat > /tmp/latest.json <<EOF
{"versao":1,"competencia":"${COMPETENCIA}","prefixo":"${PREFIXO}/","estabelecimentos":${ESTAB},"publicado_em":"$(date -u +%Y-%m-%dT%H:%M:%SZ)"}
EOF
s3 cp /tmp/latest.json "$BUCKET/latest.json" --only-show-errors --content-type application/json \
  --cache-control "no-cache"
echo "latest.json -> $PREFIXO"

# Mantém só a competência atual e a anterior.
ANTIGAS="$(s3 ls "$BUCKET/v1/" | awk '{print $2}' | sed 's#/$##' | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | head -n -2 || true)"
for c in $ANTIGAS; do
  echo "Apagando competência antiga: $c"
  s3 rm "$BUCKET/v1/$c" --recursive --only-show-errors
done
echo "Publicação concluída."
