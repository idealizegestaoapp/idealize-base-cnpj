#!/usr/bin/env python3
"""
Base CNPJ do Idealize Gestão — gerador mensal.

Baixa os dados abertos de CNPJ da Receita Federal (espelho mensal), mantém só
estabelecimentos ATIVOS com telefone ou e-mail, cruza com empresa, Simples/MEI e
o primeiro nome do sócio-administrador, e grava "fatias" pequenas por UF e CNAE
(gzip, JSON por linha) para o Idealize ler sem custo por consulta.

Saída (pasta --out):
  est/uf=XX/cnae=NNNNNNN/data_0.json.gz   um registro por linha
  manifest.json                           competência, totais e lista de fatias
  cnaes.json                              [{codigo, descricao}] para o autocompletar
  municipios.json                         [{codigo_receita, nome}]

Uso no GitHub Actions: python scripts/build.py --work /mnt/work --out out
Teste local:           python scripts/test_sample.py
"""

import argparse
import datetime as dt
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile

import duckdb
import requests

ESPELHO_PADRAO = "https://dados-abertos-rf-cnpj.casadosdados.com.br/arquivos/"

COLS_EST = {
    "cnpj_basico": "VARCHAR", "cnpj_ordem": "VARCHAR", "cnpj_dv": "VARCHAR",
    "matriz_filial": "VARCHAR", "nome_fantasia": "VARCHAR", "situacao": "VARCHAR",
    "data_situacao": "VARCHAR", "motivo": "VARCHAR", "cidade_exterior": "VARCHAR",
    "pais": "VARCHAR", "data_inicio": "VARCHAR", "cnae_principal": "VARCHAR",
    "cnae_secundaria": "VARCHAR", "tipo_logradouro": "VARCHAR", "logradouro": "VARCHAR",
    "numero": "VARCHAR", "complemento": "VARCHAR", "bairro": "VARCHAR", "cep": "VARCHAR",
    "uf": "VARCHAR", "municipio": "VARCHAR", "ddd1": "VARCHAR", "tel1": "VARCHAR",
    "ddd2": "VARCHAR", "tel2": "VARCHAR", "ddd_fax": "VARCHAR", "fax": "VARCHAR",
    "email": "VARCHAR", "situacao_especial": "VARCHAR", "data_situacao_especial": "VARCHAR",
}
COLS_EMP = {
    "cnpj_basico": "VARCHAR", "razao_social": "VARCHAR", "natureza": "VARCHAR",
    "qualif_responsavel": "VARCHAR", "capital": "VARCHAR", "porte": "VARCHAR",
    "ente_federativo": "VARCHAR",
}
COLS_SOC = {
    "cnpj_basico": "VARCHAR", "tipo": "VARCHAR", "nome": "VARCHAR", "documento": "VARCHAR",
    "qualificacao": "VARCHAR", "data_entrada": "VARCHAR", "pais": "VARCHAR",
    "representante": "VARCHAR", "nome_representante": "VARCHAR",
    "qualif_representante": "VARCHAR", "faixa_etaria": "VARCHAR",
}
COLS_SIMPLES = {
    "cnpj_basico": "VARCHAR", "opcao_simples": "VARCHAR", "data_opcao_simples": "VARCHAR",
    "data_exclusao_simples": "VARCHAR", "opcao_mei": "VARCHAR", "data_opcao_mei": "VARCHAR",
    "data_exclusao_mei": "VARCHAR",
}
COLS_TABELA = {"codigo": "VARCHAR", "descricao": "VARCHAR"}

# Prioridade da qualificação do sócio para escolher o "dono" a quem se dirigir.
# 49 Sócio-Administrador, 05 Administrador, 65 Titular PF, 16 Presidente, 10 Diretor, 22 Sócio
PRIORIDADE_SOCIO = {"49": 1, "05": 2, "65": 3, "16": 4, "10": 5, "22": 6}


def log(msg):
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------- download ---

def competencia_mais_recente(base_url):
    html = requests.get(base_url, timeout=60).text
    pastas = sorted(set(re.findall(r'href="(\d{4}-\d{2}-\d{2})/"', html)))
    if not pastas:
        raise RuntimeError(f"Nenhuma competência encontrada em {base_url}")
    return pastas[-1]


def baixar(url, destino, tentativas=5):
    for i in range(1, tentativas + 1):
        try:
            with requests.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                tmp = destino + ".part"
                with open(tmp, "wb") as f:
                    for bloco in r.iter_content(chunk_size=8 * 1024 * 1024):
                        f.write(bloco)
                os.replace(tmp, destino)
            return destino
        except Exception as e:  # noqa: BLE001
            log(f"  falha ao baixar {url} ({e}); tentativa {i}/{tentativas}")
            time.sleep(20 * i)
    raise RuntimeError(f"Não foi possível baixar {url}")


def obter_zip(nome, args):
    """Retorna o caminho local do zip (baixa se necessário)."""
    destino = os.path.join(args.work, nome)
    if os.path.exists(destino):
        return destino
    if args.local_dir:
        return os.path.join(args.local_dir, nome)
    url = f"{args.base_url.rstrip('/')}/{args.competencia}/{nome}"
    log(f"baixando {nome}")
    return baixar(url, destino)


def extrair_unico(zip_path, work):
    """Extrai o único CSV do zip já convertido para UTF-8 e devolve o caminho.

    A Receita declara latin-1, mas alguns arquivos trazem bytes de Windows-1252
    ou inválidos; a conversão aqui troca o que não existir por "?" em vez de parar.
    """
    with zipfile.ZipFile(zip_path) as z:
        membro = z.namelist()[0]
        destino = os.path.join(work, os.path.basename(membro) + ".utf8.csv")
        with z.open(membro) as bruto, open(destino, "w", encoding="utf-8", newline="") as saida:
            texto = io.TextIOWrapper(bruto, encoding="cp1252", errors="replace", newline="")
            while True:
                bloco = texto.read(16 * 1024 * 1024)
                if not bloco:
                    break
                saida.write(bloco.replace("\ufffd", "?"))
    return destino


def ler_csv_sql(caminho, colunas):
    cols = ", ".join(f"'{k}': '{v}'" for k, v in colunas.items())
    caminho = caminho.replace("'", "''")
    return (
        f"read_csv('{caminho}', delim=';', quote='\"', escape='\"', header=false, "
        f"encoding='utf-8', columns={{{cols}}}, ignore_errors=true, "
        f"strict_mode=false, auto_detect=false, parallel=true)"
    )


def processar_zip(con, nome_zip, args, colunas, sql_insert):
    """Baixa, extrai, roda o INSERT (com {src} = leitura do CSV) e apaga os temporários."""
    zp = obter_zip(nome_zip, args)
    csv_path = extrair_unico(zp, args.work)
    try:
        if os.path.getsize(csv_path) < 10:  # arquivo vazio
            return
        con.execute(sql_insert.format(src=ler_csv_sql(csv_path, colunas)))
    finally:
        os.remove(csv_path)
        if not args.manter_zips and not args.local_dir and os.path.exists(zp):
            os.remove(zp)


# -------------------------------------------------------------------- etapas ---

def montar_base(con, args):
    ufs_filtro = ""
    if args.ufs:
        lista = ",".join(f"'{u.strip().upper()}'" for u in args.ufs.split(","))
        ufs_filtro = f"AND uf IN ({lista})"

    con.execute("""
        CREATE TABLE est (
          cnpj_basico VARCHAR, cnpj VARCHAR, matriz BOOLEAN, nome_fantasia VARCHAR,
          data_inicio VARCHAR, cnae_principal VARCHAR, cnae_secundaria VARCHAR,
          bairro VARCHAR, cep VARCHAR, uf VARCHAR, municipio VARCHAR,
          telefones VARCHAR[], email VARCHAR
        )""")

    for i in range(10):
        log(f"Estabelecimentos{i}.zip")
        processar_zip(con, f"Estabelecimentos{i}.zip", args, COLS_EST, f"""
            INSERT INTO est
            SELECT cnpj_basico,
                   cnpj_basico || cnpj_ordem || cnpj_dv,
                   matriz_filial = '1',
                   NULLIF(trim(nome_fantasia), ''),
                   data_inicio,
                   cnae_principal,
                   NULLIF(trim(cnae_secundaria), ''),
                   NULLIF(trim(bairro), ''),
                   cep, uf, municipio,
                   list_filter([
                     CASE WHEN length(regexp_replace(coalesce(tel1,''), '\\D', '', 'g')) >= 8
                          THEN regexp_replace(coalesce(ddd1,''), '\\D', '', 'g') || regexp_replace(tel1, '\\D', '', 'g') END,
                     CASE WHEN length(regexp_replace(coalesce(tel2,''), '\\D', '', 'g')) >= 8
                          THEN regexp_replace(coalesce(ddd2,''), '\\D', '', 'g') || regexp_replace(tel2, '\\D', '', 'g') END
                   ], lambda x: x IS NOT NULL),
                   CASE WHEN email LIKE '%@%.%' THEN lower(trim(email)) END
            FROM {{src}}
            WHERE situacao = '02'
              AND (length(coalesce(tel1,'')) >= 8 OR length(coalesce(tel2,'')) >= 8 OR email LIKE '%@%.%')
              {ufs_filtro}
        """)
        log(f"  estabelecimentos acumulados: {con.execute('select count(*) from est').fetchone()[0]:,}")

    con.execute("CREATE TABLE raizes AS SELECT DISTINCT cnpj_basico FROM est")

    con.execute("""CREATE TABLE emp (cnpj_basico VARCHAR, razao_social VARCHAR, natureza VARCHAR,
                   capital DOUBLE, porte VARCHAR)""")
    for i in range(10):
        log(f"Empresas{i}.zip")
        processar_zip(con, f"Empresas{i}.zip", args, COLS_EMP, """
            INSERT INTO emp
            SELECT e.cnpj_basico, trim(e.razao_social), e.natureza,
                   TRY_CAST(replace(e.capital, ',', '.') AS DOUBLE), e.porte
            FROM {src} e SEMI JOIN raizes r USING (cnpj_basico)
        """)

    con.execute("CREATE TABLE soc (cnpj_basico VARCHAR, nome VARCHAR, prioridade INTEGER)")
    casos = " ".join(f"WHEN '{k}' THEN {v}" for k, v in PRIORIDADE_SOCIO.items())
    lista_q = ",".join(f"'{k}'" for k in PRIORIDADE_SOCIO)
    for i in range(10):
        log(f"Socios{i}.zip")
        processar_zip(con, f"Socios{i}.zip", args, COLS_SOC, f"""
            INSERT INTO soc
            SELECT s.cnpj_basico, trim(s.nome), CASE s.qualificacao {casos} END
            FROM {{src}} s SEMI JOIN raizes r USING (cnpj_basico)
            WHERE s.tipo = '2' AND s.qualificacao IN ({lista_q})
        """)

    log("Simples.zip")
    con.execute("CREATE TABLE simp (cnpj_basico VARCHAR, simples BOOLEAN, mei BOOLEAN)")
    processar_zip(con, "Simples.zip", args, COLS_SIMPLES, """
        INSERT INTO simp
        SELECT s.cnpj_basico,
               s.opcao_simples = 'S' AND coalesce(trim(s.data_exclusao_simples), '') IN ('', '00000000'),
               s.opcao_mei = 'S' AND coalesce(trim(s.data_exclusao_mei), '') IN ('', '00000000')
        FROM {src} s SEMI JOIN raizes r USING (cnpj_basico)
    """)

    log("Municipios.zip / Cnaes.zip")
    con.execute("CREATE TABLE mun (codigo VARCHAR, nome VARCHAR)")
    processar_zip(con, "Municipios.zip", args, COLS_TABELA,
                  "INSERT INTO mun SELECT codigo, trim(descricao) FROM {src}")
    con.execute("CREATE TABLE cnae (codigo VARCHAR, descricao VARCHAR)")
    processar_zip(con, "Cnaes.zip", args, COLS_TABELA,
                  "INSERT INTO cnae SELECT lpad(codigo, 7, '0'), trim(descricao) FROM {src}")


def gerar_saida(con, args):
    out = args.out
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)

    # Primeiro nome em formato "Nome": sócio de maior prioridade; para empresário
    # individual/MEI (sem sócios), a primeira palavra da razão social.
    con.execute("""
        CREATE TABLE socio_principal AS
        SELECT cnpj_basico, arg_min(nome, prioridade) AS nome FROM soc GROUP BY cnpj_basico
    """)
    con.execute(r"""
        CREATE TABLE final AS
        SELECT est.*,
               emp.razao_social, emp.natureza, emp.capital, emp.porte,
               coalesce(simp.simples, false) AS simples,
               coalesce(simp.mei, false) AS mei,
               mun.nome AS municipio_nome,
               nullif(split_part(coalesce(sp.nome,
                   CASE WHEN emp.natureza = '2135' THEN emp.razao_social END), ' ', 1), '') AS primeiro_nome_bruto
        FROM est
        LEFT JOIN emp USING (cnpj_basico)
        LEFT JOIN simp USING (cnpj_basico)
        LEFT JOIN socio_principal sp USING (cnpj_basico)
        LEFT JOIN mun ON mun.codigo = est.municipio
    """)

    # Uma linha por (estabelecimento, CNAE): principal (p=1) e secundárias (p=0).
    log("gerando fatias por UF e CNAE")
    con.execute(r"""
        COPY (
          WITH base AS (
            SELECT *,
              CASE WHEN regexp_matches(primeiro_nome_bruto, '^[A-Za-zÀ-ÿ]{2,}$')
                   THEN upper(substr(primeiro_nome_bruto,1,1)) || lower(substr(primeiro_nome_bruto,2)) END AS socio
            FROM final
          ),
          cnaes AS (
            SELECT cnpj, cnae_principal AS cnae, 1 AS p FROM base
            UNION ALL
            SELECT DISTINCT cnpj, trim(c) AS cnae, 0 AS p
            FROM (SELECT cnpj, cnae_principal, unnest(string_split(cnae_secundaria, ',')) AS c FROM base
                  WHERE cnae_secundaria IS NOT NULL)
            WHERE trim(c) <> '' AND trim(c) <> cnae_principal
          )
          SELECT b.uf, c.cnae,
                 b.cnpj AS c, c.p AS p, b.matriz::INT AS mz,
                 b.nome_fantasia AS f, b.razao_social AS r, b.socio AS so,
                 b.cnae_principal AS cp,
                 CASE WHEN b.cnae_secundaria IS NULL THEN [] ELSE string_split(b.cnae_secundaria, ',') END AS cs,
                 b.data_inicio AS d, b.municipio AS mc, b.municipio_nome AS m, b.bairro AS b, b.cep AS cep,
                 b.telefones AS t, b.email AS e,
                 b.porte AS po, b.natureza AS n, b.capital AS k,
                 b.simples::INT AS s, b.mei::INT AS mei
          FROM cnaes c JOIN base b USING (cnpj)
          WHERE b.uf IS NOT NULL AND b.uf <> 'EX' AND c.cnae IS NOT NULL
        ) TO '{out}/est' (FORMAT json, PARTITION_BY (uf, cnae), COMPRESSION gzip, OVERWRITE_OR_IGNORE)
    """.replace("{out}", out))

    log("gerando manifest")
    contagens = con.execute(r"""
        WITH x AS (
          SELECT uf, cnae_principal AS cnae, 1 AS p FROM final
          UNION ALL
          SELECT uf, trim(c), 0 FROM (SELECT uf, cnae_principal, unnest(string_split(cnae_secundaria, ',')) c
                                      FROM final WHERE cnae_secundaria IS NOT NULL)
          WHERE trim(c) <> '' AND trim(c) <> cnae_principal
        )
        SELECT uf, cnae, sum(p)::BIGINT, count(*)::BIGINT FROM x
        WHERE uf IS NOT NULL AND uf <> 'EX' GROUP BY uf, cnae
    """).fetchall()

    fatias = {}
    for uf, cnae, n_principal, n_total in contagens:
        pasta = os.path.join(out, "est", f"uf={uf}", f"cnae={cnae}")
        arquivos = sorted(os.path.relpath(p, out) for p in glob.glob(os.path.join(pasta, "*.json.gz")))
        if arquivos:
            fatias.setdefault(uf, {})[cnae] = {"principal": n_principal, "total": n_total, "arquivos": arquivos}

    total = con.execute("SELECT count(*) FROM final").fetchone()[0]
    manifest = {
        "versao": 1,
        "competencia": args.competencia,
        "gerado_em": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "estabelecimentos": total,
        "campos": {
            "c": "CNPJ (14 dígitos)", "p": "1 = CNAE da fatia é o principal; 0 = secundário",
            "mz": "1 = matriz", "f": "nome fantasia", "r": "razão social",
            "so": "primeiro nome do sócio-administrador/titular (pode ser nulo)",
            "cp": "CNAE principal", "cs": "CNAEs secundários", "d": "data de abertura AAAAMMDD",
            "mc": "código do município (Receita)", "m": "município", "b": "bairro", "cep": "CEP",
            "t": "telefones (DDD+número)", "e": "e-mail",
            "po": "porte: 00 não informado, 01 ME, 03 EPP, 05 demais", "n": "natureza jurídica",
            "k": "capital social", "s": "1 = Simples Nacional", "mei": "1 = MEI",
        },
        "fatias": fatias,
    }
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, separators=(",", ":"))

    with open(os.path.join(out, "cnaes.json"), "w", encoding="utf-8") as f:
        json.dump([{"codigo": c, "descricao": d} for c, d in
                   con.execute("SELECT codigo, descricao FROM cnae ORDER BY codigo").fetchall()],
                  f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out, "municipios.json"), "w", encoding="utf-8") as f:
        json.dump([{"codigo_receita": c, "nome": n} for c, n in
                   con.execute("SELECT codigo, nome FROM mun ORDER BY nome").fetchall()],
                  f, ensure_ascii=False, separators=(",", ":"))
    log(f"pronto: {total:,} estabelecimentos, {sum(len(v) for v in fatias.values()):,} fatias")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("BASECNPJ_FONTE", ESPELHO_PADRAO))
    ap.add_argument("--competencia", default="latest", help="pasta da competência (ex.: 2026-11-16) ou 'latest'")
    ap.add_argument("--work", default="work")
    ap.add_argument("--out", default="out")
    ap.add_argument("--ufs", default="", help="opcional: limitar a algumas UFs (ex.: BA,SE)")
    ap.add_argument("--local-dir", default="", help="usar zips já baixados nesta pasta (testes)")
    ap.add_argument("--manter-zips", action="store_true")
    ap.add_argument("--memoria", default=os.environ.get("BASECNPJ_MEMORIA", "5GB"))
    args = ap.parse_args()

    os.makedirs(args.work, exist_ok=True)
    if args.competencia == "latest" and not args.local_dir:
        args.competencia = competencia_mais_recente(args.base_url)
    log(f"competência: {args.competencia}")

    db = os.path.join(args.work, "base.duckdb")
    if os.path.exists(db):
        os.remove(db)
    con = duckdb.connect(db)
    con.execute(f"SET memory_limit='{args.memoria}'")
    con.execute(f"SET temp_directory='{os.path.join(args.work, 'tmp')}'")
    con.execute("SET preserve_insertion_order=false")

    montar_base(con, args)
    gerar_saida(con, args)
    con.close()

    with open(os.path.join(args.out, "competencia.txt"), "w") as f:
        f.write(args.competencia)


if __name__ == "__main__":
    sys.exit(main())
