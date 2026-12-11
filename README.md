# idealize-base-cnpj

Base própria de CNPJs do **Idealize Gestão**, gerada todo mês a partir dos dados abertos da Receita Federal e publicada no Cloudflare R2. O Idealize lê só as "fatias" de que precisa (UF + CNAE), sem custo por consulta.

## Como funciona

1. O GitHub Actions (`.github/workflows/base-cnpj.yml`) roda nos dias **18 e 26** de cada mês. Se a competência mais recente já estiver publicada, ele termina sem refazer nada.
2. `scripts/build.py` baixa os arquivos do espelho mensal (Casa dos Dados, cópia dos dados abertos da Receita) e mantém só estabelecimentos **ativos com telefone ou e-mail**, cruzando com empresa, Simples/MEI e o **primeiro nome** do sócio-administrador.
3. `scripts/publicar.sh` envia tudo para o R2 e, por último, atualiza o `latest.json`. Mantém a competência atual e a anterior.

Para rodar na hora: aba **Actions → Base CNPJ mensal → Run workflow**. Para um teste rápido, preencha "ufs" (ex.: `BA`); a saída vai para `teste/` e não altera a base oficial.

## Estrutura no bucket

```
latest.json                                   {"competencia","prefixo","estabelecimentos","publicado_em"}
v1/<competencia>/manifest.json                totais e lista de arquivos de cada fatia
v1/<competencia>/cnaes.json                   [{codigo, descricao}]
v1/<competencia>/municipios.json              [{codigo_receita, nome}]
v1/<competencia>/est/uf=BA/cnae=8630503/data_0.json.gz
```

Cada fatia é gzip com **um JSON por linha**. Um estabelecimento aparece na fatia do seu CNAE principal (`p: 1`) e na de cada CNAE secundário (`p: 0`).

| campo | conteúdo |
|---|---|
| `c` | CNPJ (14 dígitos) |
| `p` | 1 = CNAE da fatia é o principal; 0 = secundário |
| `mz` | 1 = matriz |
| `f` / `r` | nome fantasia / razão social |
| `so` | primeiro nome do sócio-administrador ou titular (pode ser nulo) |
| `cp` / `cs` | CNAE principal / lista de secundários |
| `d` | data de abertura `AAAAMMDD` |
| `mc` / `m` / `b` / `cep` | código do município (Receita) / município / bairro / CEP |
| `t` | telefones (DDD + número) |
| `e` | e-mail |
| `po` | porte: 00 não informado, 01 ME, 03 EPP, 05 demais |
| `n` / `k` | natureza jurídica / capital social |
| `s` / `mei` | 1 = optante do Simples / 1 = MEI |

## Segredos (Settings → Secrets → Actions)

`BASECNPJ_R2_ACCOUNT_ID`, `BASECNPJ_R2_ACCESS_KEY_ID`, `BASECNPJ_R2_SECRET_ACCESS_KEY`, `BASECNPJ_R2_BUCKET`

## Teste local

```
pip install duckdb==2.0.1 requests
python scripts/test_sample.py
```
