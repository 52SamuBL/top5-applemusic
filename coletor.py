#!/usr/bin/env python3
"""Coletor de execuções do Apple Music para o Top 5 semanal de Samuel.

Programa em Python puro (biblioteca padrão), sem modelo de linguagem na coleta.

Como funciona:
- A Apple não fornece data nem contagem de execuções. O registro de faixas
  tocadas recentemente (GET /me/recent/played/tracks) devolve cada faixa uma
  única vez, da reprodução mais recente para a mais antiga.
- Este programa consulta esse registro de forma adaptativa (das 6h às 23h,
  America/Sao_Paulo): a cada 5 minutos enquanto houver mudança detectada,
  espaçando gradualmente até 15 minutos sem mudança. Cada consulta é guardada
  num banco SQLite e comparada com a anterior pela ordem completa das faixas
  (reconstrução da sequência): quem tocou no intervalo aparece acima de quem
  não tocou, na ordem inversa das últimas reproduções; quem não tocou mantém
  a ordem relativa anterior. O menor prefixo da lista nova que explica a
  mudança conta uma execução por faixa, com o instante da consulta como marca.
- Item que só foi empurrado para baixo por outras faixas que tocaram é
  resíduo antigo e não conta (regra antirresíduo de Samuel, 21/12/2026).
- Limite restante: repetição imediata da mesma faixa dentro da janela, sem
  outra faixa no meio, continua invisível; a contagem é o mínimo detectável.
- Álbuns e playlists vêm do registro /me/recent/played, coletado diariamente
  e importado do histórico de snapshots desde 8/12/2026, com a mesma detecção.

Acesso à conta: somente pelo surrogate do conector custom.applemusic
(~/workspace/custom-connectors/custom.applemusic/bin/apple_music.py, função
api_get). Nenhum token, senha ou cookie fica neste código nem no banco.

Uso:
  python3 coletor.py coletar-faixas      # uma coleta (respeita janela 6h-23h)
  python3 coletor.py coletar-faixas --forcar   # ignora a janela de horário
  python3 coletor.py importar-historico  # importa snapshots diários (idempotente)
  python3 coletor.py relatorio AAAA-MM-DD AAAA-MM-DD  # Top 5 da semana em JSON
  python3 coletor.py estado              # contagens e estado das falhas
  python3 coletor.py retomar             # desfaz a pausa após falhas seguidas
  python3 coletor.py versao              # mostra a versão do programa
"""
import importlib.util
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

__version__ = "1.1.0"

FUSO = ZoneInfo("America/Sao_Paulo")
BASE = Path(__file__).resolve().parent.parent  # pasta do objetivo
BANCO = BASE / "hidden_files" / "execucoes.db"
LOG = BASE / "hidden_files" / "coletor.log"
SNAPSHOTS = BASE / "hidden_files"
CONECTOR = Path.home() / "workspace/custom-connectors/custom.applemusic/bin/apple_music.py"
JANELA_INICIO, JANELA_FIM = 6, 23  # coleta das 6h às 23h (inclusive)
MAX_FALHAS = 3
INTERVALO_MIN_MIN = 5   # coleta adaptativa: espaçamento com mudança
INTERVALO_MAX_MIN = 15  # espaçamento máximo sem mudança
INTERVALO_PASSO_MIN = 5  # quanto espaça a cada coleta sem mudança

ESQUEMA = """
CREATE TABLE IF NOT EXISTS consultas (
    id INTEGER PRIMARY KEY,
    instante TEXT NOT NULL,
    fonte TEXT NOT NULL,
    UNIQUE (instante, fonte)
);
CREATE TABLE IF NOT EXISTS itens (
    id TEXT PRIMARY KEY,
    tipo TEXT NOT NULL CHECK (tipo IN ('faixa', 'album', 'playlist')),
    nome TEXT NOT NULL,
    artista TEXT,
    album TEXT,
    capa TEXT,
    generos TEXT,
    url TEXT
);
CREATE TABLE IF NOT EXISTS posicoes (
    consulta_id INTEGER NOT NULL REFERENCES consultas (id),
    item_id TEXT NOT NULL REFERENCES itens (id),
    posicao INTEGER NOT NULL,
    PRIMARY KEY (consulta_id, item_id)
);
CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES itens (id),
    instante TEXT NOT NULL,
    consulta_id INTEGER NOT NULL REFERENCES consultas (id)
);
CREATE TABLE IF NOT EXISTS estado (
    chave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_execucoes_instante ON execucoes (instante);
CREATE INDEX IF NOT EXISTS idx_execucoes_item ON execucoes (item_id);
"""


def agora():
    return datetime.now(FUSO)


def registrar_log(mensagem):
    linha = f"{agora().isoformat(timespec='seconds')} {mensagem}\n"
    with open(LOG, "a", encoding="utf-8") as arq:
        arq.write(linha)


def abrir_banco():
    BANCO.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(BANCO)
    con.row_factory = sqlite3.Row
    con.executescript(ESQUEMA)
    return con


def ler_estado(con, chave, padrao=None):
    linha = con.execute("SELECT valor FROM estado WHERE chave = ?", (chave,)).fetchone()
    return linha["valor"] if linha else padrao


def gravar_estado(con, chave, valor):
    con.execute(
        "INSERT INTO estado (chave, valor) VALUES (?, ?) "
        "ON CONFLICT (chave) DO UPDATE SET valor = excluded.valor",
        (chave, str(valor)),
    )


def api_get(caminho):
    """Chama a API do Apple Music pelo conector custom.applemusic (surrogate)."""
    spec = importlib.util.spec_from_file_location("apple_music", CONECTOR)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo.api_get(caminho)


def capa_url(atributos):
    arte = (atributos.get("artwork") or {}).get("url")
    if arte:
        return arte.replace("{w}x{h}", "600x600")
    return None


def normalizar(item, tipo):
    a = item.get("attributes", {})
    return {
        "id": item["id"],
        "tipo": tipo,
        "nome": a.get("name", ""),
        "artista": a.get("artistName"),
        "album": a.get("albumName"),
        "capa": capa_url(a),
        "generos": json.dumps(a.get("genreNames") or [], ensure_ascii=False),
        "url": a.get("url"),
    }


def detectar_por_sequencia(anteriores, atuais):
    """Reconstrução da sequência entre duas coletas de faixas.

    A lista da Apple é ordenada da reprodução mais recente para a mais antiga.
    Quem tocou no intervalo aparece no topo, na ordem inversa das últimas
    reproduções; quem não tocou mantém a ordem relativa da coleta anterior e
    forma um sufixo da lista nova. Faixa nova na lista necessariamente tocou.

    Devolve o conjunto de ids do menor prefixo da lista atual que explica a
    mudança: o maior sufixo que já existia antes, na mesma ordem relativa.
    Faixa apenas empurrada para baixo pelas que tocaram fica no sufixo e não
    conta (regra antirresíduo). É o mínimo detectável: reprodução que não
    altera a ordem (ex.: repetir a faixa do topo) continua invisível.
    """
    posicao_anterior = {item_id: i for i, item_id in enumerate(anteriores)}
    for corte in range(len(atuais) + 1):
        sufixo = atuais[corte:]
        if any(item_id not in posicao_anterior for item_id in sufixo):
            continue
        ordens = [posicao_anterior[item_id] for item_id in sufixo]
        if ordens == sorted(ordens):
            return set(atuais[:corte])
    return set(atuais)


def gravar_consulta(con, instante_iso, fonte, itens):
    """Grava uma consulta e detecta execuções contra a consulta anterior da
    mesma fonte. A primeira consulta da fonte é só base, sem execuções.
    Devolve o número de execuções detectadas, ou None se a consulta já existia."""
    cur = con.execute(
        "INSERT OR IGNORE INTO consultas (instante, fonte) VALUES (?, ?)",
        (instante_iso, fonte),
    )
    if cur.rowcount == 0:
        return None
    consulta_id = cur.lastrowid

    anterior = con.execute(
        "SELECT id FROM consultas WHERE fonte = ? AND id != ? AND instante < ? "
        "ORDER BY instante DESC LIMIT 1",
        (fonte, consulta_id, instante_iso),
    ).fetchone()
    posicoes_anteriores = {}
    if anterior:
        posicoes_anteriores = {
            linha["item_id"]: linha["posicao"]
            for linha in con.execute(
                "SELECT item_id, posicao FROM posicoes WHERE consulta_id = ?",
                (anterior["id"],),
            )
        }

    tocadas = None
    if anterior and fonte == "faixas":
        anteriores_ordenados = [
            item_id for item_id, _ in sorted(
                posicoes_anteriores.items(), key=lambda par: par[1])
        ]
        tocadas = detectar_por_sequencia(
            anteriores_ordenados, [item["id"] for item in itens])
    detectadas = 0
    for indice, item in enumerate(itens):
        # Posição na lista original da Apple, quando conhecida (no histórico
        # diário as estações são filtradas, mas a posição original é mantida
        # para a entrada/saída de uma estação não simular subida de posição).
        posicao = item.pop("_posicao", indice)
        con.execute(
            "INSERT INTO itens (id, tipo, nome, artista, album, capa, generos, url) "
            "VALUES (:id, :tipo, :nome, :artista, :album, :capa, :generos, :url) "
            "ON CONFLICT (id) DO UPDATE SET nome = excluded.nome, "
            "artista = COALESCE(excluded.artista, itens.artista), "
            "album = COALESCE(excluded.album, itens.album), "
            "capa = COALESCE(excluded.capa, itens.capa), "
            "generos = excluded.generos, url = COALESCE(excluded.url, itens.url)",
            item,
        )
        con.execute(
            "INSERT OR REPLACE INTO posicoes (consulta_id, item_id, posicao) "
            "VALUES (?, ?, ?)",
            (consulta_id, item["id"], posicao),
        )
        if anterior:
            if tocadas is not None:
                contou = item["id"] in tocadas
            else:  # álbuns/playlists: detecção antiga, por subida de posição
                pos_ant = posicoes_anteriores.get(item["id"])
                contou = pos_ant is None or posicao < pos_ant
            if contou:
                con.execute(
                    "INSERT INTO execucoes (item_id, instante, consulta_id) "
                    "VALUES (?, ?, ?)",
                    (item["id"], instante_iso, consulta_id),
                )
                detectadas += 1
    con.commit()
    return detectadas


def buscar_faixas(quantidade=50):
    """As faixas tocadas mais recentes. A API aceita no máximo 25 por chamada
    (limit=50 devolve HTTP 400, verificado em 21/12/2026)."""
    faixas = []
    while len(faixas) < quantidade:
        dados = api_get(f"/me/recent/played/tracks?limit=25&offset={len(faixas)}")
        lote = dados.get("data", [])
        if not lote:
            break
        faixas.extend(lote)
    return [normalizar(item, "faixa") for item in faixas[:quantidade]]


def coletar_faixas(forcar=False):
    momento = agora()
    if not forcar and not (JANELA_INICIO <= momento.hour <= JANELA_FIM):
        print(f"fora da janela de coleta ({JANELA_INICIO}h-{JANELA_FIM}h); nada feito")
        return 0
    con = abrir_banco()
    if ler_estado(con, "pausado") == "1":
        print("coleta pausada após falhas seguidas; aguardando retomada manual")
        return 0
    if not forcar:
        # Coleta adaptativa: a rotina chama a cada 5 minutos, mas o programa
        # só coleta quando chega o instante gravado (5 min após mudança,
        # espaçando até 15 min sem mudança).
        proxima = ler_estado(con, "proxima_coleta")
        if proxima and momento < datetime.fromisoformat(proxima):
            print(f"coleta adaptativa: próxima coleta às {proxima[11:16]}; nada feito")
            return 0
    try:
        faixas = buscar_faixas(50)
    except Exception as erro:  # recusa da Apple, rede, token vencido etc.
        falhas = int(ler_estado(con, "falhas_consecutivas", "0")) + 1
        gravar_estado(con, "falhas_consecutivas", falhas)
        # Sem insistir em sequência: próxima tentativa só no espaçamento máximo.
        gravar_estado(con, "proxima_coleta",
                      (momento + timedelta(minutes=INTERVALO_MAX_MIN))
                      .isoformat(timespec="seconds"))
        registrar_log(f"FALHA {falhas}/{MAX_FALHAS} na coleta de faixas: {erro}")
        if falhas >= MAX_FALHAS:
            gravar_estado(con, "pausado", "1")
            con.commit()
            registrar_log("coleta PAUSADA após falhas seguidas")
            print(f"PAUSADO: {falhas} falhas seguidas na coleta do Apple Music "
                  f"(último erro: {erro}). Coleta pausada até retomada manual.")
            return 3
        con.commit()
        print(f"falha na coleta ({falhas}/{MAX_FALHAS}), sem insistir: {erro}")
        return 1
    instante = momento.isoformat(timespec="seconds")
    detectadas = gravar_consulta(con, instante, "faixas", faixas)
    gravar_estado(con, "falhas_consecutivas", "0")
    if detectadas:
        intervalo = INTERVALO_MIN_MIN
    else:
        anterior_min = int(ler_estado(con, "intervalo_min", str(INTERVALO_MIN_MIN)))
        intervalo = min(INTERVALO_MAX_MIN, anterior_min + INTERVALO_PASSO_MIN)
    gravar_estado(con, "intervalo_min", intervalo)
    gravar_estado(con, "proxima_coleta",
                  (momento + timedelta(minutes=intervalo)).isoformat(timespec="seconds"))
    con.commit()
    if detectadas is None:
        print("consulta já registrada neste instante; nada feito")
    else:
        registrar_log(f"coleta de faixas ok (v{__version__}): {len(faixas)} faixas, "
                      f"{detectadas} execuções detectadas; "
                      f"próxima em {intervalo} min")
        print(f"coleta ok: {len(faixas)} faixas, {detectadas} execuções detectadas; "
              f"próxima coleta em {intervalo} min")
    return 0


def importar_historico():
    """Importa os snapshots diários recent-AAAA-MM-DD-p*.json (álbuns e
    playlists; estações ficam fora) com detecção entre dias consecutivos."""
    dias = {}
    for arquivo in sorted(SNAPSHOTS.glob("recent-*-p*.json")):
        nome = arquivo.name  # recent-2026-12-08-p0.json
        partes = nome.removesuffix(".json").split("-")
        if len(partes) != 5:
            continue
        data = "-".join(partes[1:4])
        pagina = partes[4]
        dias.setdefault(data, {})[pagina] = arquivo
    con = abrir_banco()
    total_exec = 0
    for data in sorted(dias):
        itens = []
        vistos = set()
        posicao_original = 0
        for pagina in sorted(dias[data]):
            dados = json.loads(dias[data][pagina].read_text(encoding="utf-8"))
            for item in dados.get("data", []):
                tipo = {"albums": "album", "playlists": "playlist"}.get(item.get("type"))
                if tipo is not None and item["id"] not in vistos:
                    vistos.add(item["id"])
                    normalizado = normalizar(item, tipo)
                    normalizado["_posicao"] = posicao_original
                    itens.append(normalizado)
                posicao_original += 1
        instante = f"{data}T05:00:00-03:00"
        detectadas = gravar_consulta(con, instante, "historico-diario", itens)
        if detectadas is None:
            print(f"{data}: já importado")
        else:
            total_exec += detectadas
            print(f"{data}: {len(itens)} álbuns/playlists, {detectadas} execuções detectadas")
    registrar_log(f"importação de histórico concluída: {total_exec} execuções novas")
    return 0


def relatorio(inicio, fim):
    """Top 5 por tipo e 3 estilos da semana [inicio, fim] (datas inclusive)."""
    con = abrir_banco()
    ini = f"{inicio}T00:00:00-03:00"
    fim_exclusivo = (datetime.fromisoformat(fim) + timedelta(days=1)).date().isoformat()
    fim_iso = f"{fim_exclusivo}T00:00:00-03:00"
    resultado = {"semana": {"inicio": inicio, "fim": fim}}
    for tipo, chave in (("faixa", "musicas"), ("album", "albuns"), ("playlist", "playlists")):
        linhas = con.execute(
            "SELECT i.id, i.nome, i.artista, i.album, i.capa, i.url, "
            "COUNT(*) AS execucoes, MAX(e.instante) AS ultima "
            "FROM execucoes e JOIN itens i ON i.id = e.item_id "
            "WHERE i.tipo = ? AND e.instante >= ? AND e.instante < ? "
            "GROUP BY i.id ORDER BY execucoes DESC, ultima DESC LIMIT 5",
            (tipo, ini, fim_iso),
        ).fetchall()
        resultado[chave] = [dict(linha) for linha in linhas]
    # Estilos: gêneros das faixas executadas, ponderados pelas execuções.
    contagem = {}
    ultima = {}
    for linha in con.execute(
        "SELECT i.generos, e.instante FROM execucoes e JOIN itens i ON i.id = e.item_id "
        "WHERE i.tipo = 'faixa' AND e.instante >= ? AND e.instante < ?",
        (ini, fim_iso),
    ):
        for genero in json.loads(linha["generos"] or "[]"):
            if genero == "Música":
                continue
            contagem[genero] = contagem.get(genero, 0) + 1
            ultima[genero] = max(ultima.get(genero, ""), linha["instante"])
    estilos = sorted(contagem, key=lambda g: (contagem[g], ultima[g]), reverse=True)[:3]
    resultado["estilos"] = [{"name": g, "count": contagem[g]} for g in estilos]
    print(json.dumps(resultado, ensure_ascii=False, indent=2))
    return 0


def estado():
    con = abrir_banco()
    for tabela in ("consultas", "itens", "posicoes", "execucoes"):
        total = con.execute(f"SELECT COUNT(*) AS n FROM {tabela}").fetchone()["n"]
        print(f"{tabela}: {total}")
    for linha in con.execute(
        "SELECT tipo, COUNT(*) AS n FROM itens GROUP BY tipo ORDER BY tipo"
    ):
        print(f"  itens/{linha['tipo']}: {linha['n']}")
    print(f"falhas_consecutivas: {ler_estado(con, 'falhas_consecutivas', '0')}")
    print(f"pausado: {ler_estado(con, 'pausado', '0')}")
    print(f"intervalo_min: {ler_estado(con, 'intervalo_min', '-')}")
    print(f"proxima_coleta: {ler_estado(con, 'proxima_coleta', '-')}")
    return 0


def retomar():
    con = abrir_banco()
    gravar_estado(con, "pausado", "0")
    gravar_estado(con, "falhas_consecutivas", "0")
    gravar_estado(con, "intervalo_min", INTERVALO_MIN_MIN)
    con.execute("DELETE FROM estado WHERE chave = 'proxima_coleta'")
    con.commit()
    registrar_log("coleta retomada manualmente")
    print("coleta retomada")
    return 0


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    comando = argv[1]
    if comando == "coletar-faixas":
        return coletar_faixas(forcar="--forcar" in argv)
    if comando == "importar-historico":
        return importar_historico()
    if comando == "relatorio" and len(argv) == 4:
        return relatorio(argv[2], argv[3])
    if comando == "estado":
        return estado()
    if comando == "retomar":
        return retomar()
    if comando in ("versao", "--version", "-V"):
        print(f"coletor de execuções do Apple Music {__version__}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
