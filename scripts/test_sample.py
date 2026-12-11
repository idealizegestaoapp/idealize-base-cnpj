#!/usr/bin/env python3
"""Teste local: gera zips de amostra no layout da Receita e roda o build.py."""

import gzip
import json
import os
import shutil
import subprocess
import sys
import zipfile

AQUI = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.join(AQUI, "..", "_teste")


def linha(campos):
    return ";".join(f'"{c}"' for c in campos)


def gravar_zip(nome, membro, linhas, extra=b""):
    caminho = os.path.join(TMP, "zips", nome)
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(membro, ("\n".join(linhas) + "\n").encode("latin-1") + extra)


def est(basico, ordem, dv, fantasia, situacao, inicio, cnae_p, cnae_s, uf, mun, ddd, tel, email, bairro="CENTRO"):
    return linha([basico, ordem, dv, "1", fantasia, situacao, "20200101", "00", "", "", inicio,
                  cnae_p, cnae_s, "RUA", "A", "10", "", bairro, "46430000", uf, mun,
                  ddd, tel, "", "", "", "", email, "", ""])


def main():
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(os.path.join(TMP, "zips"))

    estabs = [
        # clínica médica nova em Guanambi/BA, sócio-administrador Maria
        est("11111111", "0001", "11", "CLÍNICA SAÚDE VIDA", "02", "20261020", "8630503", "8630501,8640202", "BA", "3591", "77", "991234567", ""),
        # MEI empresário individual (sem sócio): nome vem da razão social
        est("22222222", "0001", "22", "", "02", "20250510", "8630503", "", "BA", "3849", "71", "33221100", "joao@exemplo.com.br"),
        # inativa: deve sair
        est("33333333", "0001", "33", "FECHADA", "08", "20190101", "8630503", "", "BA", "3591", "77", "988887777", ""),
        # sem telefone e sem e-mail: deve sair
        est("44444444", "0001", "44", "SEM CONTATO", "02", "20240101", "8630503", "", "BA", "3591", "", "", ""),
        # endereço com quebra de linha dentro do campo (acontece nos dados reais)
        est("66666666", "0001", "66", "PADARIA\nDO ZE", "02", "20240101", "1091102", "", "BA", "3591", "77", "999998888", ""),
        # loja em SP com médico só como secundário
        est("55555555", "0001", "55", "LOJA X", "02", "20230101", "4781400", "8630503", "SP", "7107", "11", "912345678", "loja@x.com"),
    ]
    for i in range(10):
        extra = (b'"77777777";"0001";"77";"1";"BAR \x93DO\x94 Z\x81";"02";"20200101";"00";"";"";"20240101";'
                 b'"5611204";"";"RUA";"A";"1";"";"CENTRO";"46430000";"BA";"3591";"77";"999990000";"";"";"";"";"";"";""\n') if i == 8 else b""
        gravar_zip(f"Estabelecimentos{i}.zip", f"K.ESTABELE{i}", estabs if i == 0 else [], extra)

    emps = [
        linha(["11111111", "CLINICA SAUDE VIDA LTDA", "2062", "49", "10000,00", "01", ""]),
        linha(["22222222", "JOAO PEREIRA 12345678901", "2135", "50", "5000,00", "01", ""]),
        linha(["55555555", "LOJA X COMERCIO LTDA", "2062", "49", "200000,00", "03", ""]),
        linha(["99999999", "NAO USADA LTDA", "2062", "49", "1,00", "05", ""]),
    ]
    for i in range(10):
        gravar_zip(f"Empresas{i}.zip", f"K.EMPRECSV{i}", emps if i == 0 else [])

    socios = [
        linha(["11111111", "2", "PEDRO ALVES", "***123456**", "22", "20200101", "", "", "", "00", "4"]),
        linha(["11111111", "2", "MARIA SOUZA", "***654321**", "49", "20200101", "", "", "", "00", "4"]),
        linha(["55555555", "1", "HOLDING SA", "00000000000100", "22", "20200101", "", "", "", "00", "0"]),
    ]
    for i in range(10):
        gravar_zip(f"Socios{i}.zip", f"K.SOCIOCSV{i}", socios if i == 0 else [])

    gravar_zip("Simples.zip", "F.SIMPLES", [
        linha(["22222222", "S", "20250510", "00000000", "S", "20250510", "00000000"]),
        linha(["11111111", "S", "20200101", "20230101", "N", "00000000", "00000000"]),
    ])
    gravar_zip("Municipios.zip", "F.MUNICCSV", [linha(["3591", "GUANAMBI"]), linha(["3849", "SALVADOR"]), linha(["7107", "SAO PAULO"])])
    gravar_zip("Cnaes.zip", "F.CNAECSV", [linha(["8630503", "Atividade médica ambulatorial restrita a consultas"]),
                                         linha(["4781400", "Comércio varejista de artigos do vestuário e acessórios"])])

    out = os.path.join(TMP, "out")
    subprocess.run([sys.executable, os.path.join(AQUI, "build.py"), "--local-dir", os.path.join(TMP, "zips"),
                    "--work", os.path.join(TMP, "work"), "--out", out, "--competencia", "teste",
                    "--memoria", "1GB"], check=True)

    man = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))
    print("\nestabelecimentos:", man["estabelecimentos"])
    for uf, cn in man["fatias"].items():
        for c, info in cn.items():
            print(f"fatia {uf}/{c}: principal={info['principal']} total={info['total']} -> {info['arquivos']}")
            for arq in info["arquivos"]:
                with gzip.open(os.path.join(out, arq), "rt", encoding="utf-8") as f:
                    for l in f:
                        print("   ", l.strip())

    medicos_ba = man["fatias"]["BA"]["8630503"]
    assert medicos_ba["total"] == 2, "BA/8630503 deveria ter 2 (inativa e sem contato fora)"
    assert man["fatias"]["SP"]["8630503"]["principal"] == 0, "SP só tem o CNAE como secundário"
    registros = []
    for arq in medicos_ba["arquivos"]:
        with gzip.open(os.path.join(out, arq), "rt", encoding="utf-8") as f:
            registros += [json.loads(l) for l in f]
    por_cnpj = {r["c"]: r for r in registros}
    assert por_cnpj["11111111000111"]["so"] == "Maria", "sócio-administrador tem prioridade"
    assert por_cnpj["11111111000111"]["f"] == "CLÍNICA SAÚDE VIDA", "acentos (latin-1) preservados"
    assert por_cnpj["11111111000111"]["s"] == 0, "Simples excluído não conta"
    assert por_cnpj["22222222000122"]["so"] == "Joao", "empresário individual: nome da razão social"
    assert por_cnpj["22222222000122"]["mei"] == 1
    assert por_cnpj["22222222000122"]["m"] == "SALVADOR"
    print("\nTODOS OS TESTES PASSARAM")


if __name__ == "__main__":
    main()
