# Coletor de execuções do Apple Music

Programa em **Python** (somente biblioteca padrão) que conta quantas vezes cada
música, álbum e playlist foi tocado na conta do Apple Music de Samuel, para
montar o Top 5 semanal. Aprovado por Samuel em 21/12/2026.

**Versão atual: 1.1.0** (21/12/2026). Veja o histórico de versões ao final.
Confira com `python3 coletor.py versao`.

## Por que ele existe

A Apple não fornece data nem contagem de execuções. O registro de faixas
tocadas recentemente (`GET /me/recent/played/tracks`) devolve cada faixa uma
única vez, da reprodução mais recente para a mais antiga. Ferramentas de
estatística resolvem isso consultando a lista com frequência e comparando uma
consulta com a seguinte — é o que este programa faz, sem modelo de linguagem
na coleta: cada consulta é uma chamada leve de leitura, sem custo de tokens.

## Como funciona

- **Faixas**: coleta adaptativa das 6h às 23h (America/Sao_Paulo), buscando
  as 50 faixas tocadas mais recentes (a API aceita no máximo 25 por chamada;
  são duas chamadas por coleta). A rotina chama o programa a cada 5 minutos,
  mas quem decide é o programa, pelo estado no banco: coleta de verdade a
  cada **5 minutos enquanto houver mudança detectada**, espaçando
  gradualmente (5 → 10 → 15) até **15 minutos sem mudança**. Nas chamadas em
  que ainda não é hora, nada é consultado na conta.
- **Detecção por reconstrução da sequência**: a lista é ordenada da
  reprodução mais recente para a mais antiga. Quem tocou no intervalo aparece
  no topo, na ordem inversa das últimas reproduções; quem não tocou mantém a
  ordem relativa da coleta anterior e forma um sufixo da lista nova. O
  programa encontra o maior sufixo que já existia antes, na mesma ordem
  relativa, e conta **uma execução** para cada faixa do prefixo restante —
  inclusive faixa antiga que tocou e voltou à mesma posição numérica porque
  outras também tocaram, caso que a comparação simples de posições perdia.
  Faixa apenas empurrada para baixo pelas que tocaram fica no sufixo e não
  conta (regra antirresíduo).
- **Primeira coleta**: a lista é registrada só como base, sem execuções
  retroativas inventadas.
- **Álbuns e playlists**: vêm do registro `/me/recent/played`, coletado
  diariamente às 5h; o histórico de snapshots desde 8/12/2026 foi importado
  com a mesma detecção entre dias consecutivos.
- **Limite restante**: repetição imediata da mesma faixa dentro da janela,
  sem outra faixa no meio, continua invisível — a lista deduplicada da Apple
  não muda. A contagem é o **mínimo detectável**, não o total absoluto. Mais
  de 50 faixas num intervalo também fazem as mais antigas escaparem. É o
  mesmo teto de ferramentas como o Tunesimo; a janela adaptativa de 5 minutos
  durante a escuta só aperta esse limite.

## Onde fica cada parte

| Parte | Local |
|---|---|
| Código-fonte | `coletor/coletor.py` (esta pasta) |
| Banco de dados SQLite | `hidden_files/execucoes.db` |
| Registro de coletas e falhas | `hidden_files/coletor.log` |
| Snapshots diários de álbuns/playlists | `hidden_files/recent-AAAA-MM-DD-p*.json` |

O banco tem as tabelas `consultas` (instante e fonte de cada coleta), `itens`
(faixas, álbuns e playlists com nome, artista, álbum, capa, gêneros e
endereço), `posicoes` (posição de cada item em cada consulta, base da
detecção), `execucoes` (item, instante detectado e consulta) e `estado`
(controle de falhas e pausa).

## Acesso à conta e segredos

Nenhum token, senha ou cookie fica neste código nem no banco. O acesso à conta
é feito somente pelo surrogate do conector `custom.applemusic`
(`~/workspace/custom-connectors/custom.applemusic/bin/apple_music.py`, função
`api_get`), que injeta a credencial guardada no cofre no momento da chamada.

## Proteções

- Se a Apple recusar ou a coleta falhar, o programa **não insiste em
  sequência**: registra a falha e a próxima tentativa é só 15 minutos depois.
- Após **3 falhas seguidas**, a coleta pausa sozinha e Samuel é avisado no
  chat principal. A retomada é manual: `python3 coletor.py retomar`.

## Comandos

```bash
python3 coletor.py coletar-faixas        # uma coleta (respeita a janela 6h-23h)
python3 coletor.py coletar-faixas --forcar
python3 coletor.py importar-historico    # snapshots diários (idempotente)
python3 coletor.py relatorio 2026-12-14 2026-12-20   # Top 5 da semana em JSON
python3 coletor.py estado                # contagens das tabelas e das falhas
python3 coletor.py retomar               # desfaz a pausa após falhas
```

## Agendamento

- Coleta de faixas: rotina `top5-coleta-faixas-apple-music`, chamando a cada
  5 minutos; o programa decide pelo estado no banco se é hora de coletar
  (5 minutos após mudança, espaçando até 15 sem mudança), ignora os horários
  fora das 6h-23h e fica silencioso em caso de sucesso.
- Edição semanal: rotina `top5-semanal-apple-music-direto`, segundas-feiras às
  15h05, montada a partir do banco (músicas, álbuns e playlists por execuções
  contadas; estilos pela frequência de gêneros das faixas executadas,
  ponderada pelas execuções).

## Histórico de versões

Versionamento semântico (maior.menor.correção).

### 1.1.0 — 21/12/2026

- Detecção por **reconstrução da sequência** completa das 50 faixas entre
  coletas, no lugar da comparação simples de subida de posição: faixa antiga
  que tocou e voltou à mesma posição numérica porque outras também tocaram
  agora conta; faixa apenas empurrada para baixo continua não contando.
- **Coleta adaptativa**: 5 minutos enquanto houver mudança detectada,
  espaçando gradualmente até 15 minutos sem mudança (a rotina chama a cada
  5 minutos e o programa decide pelo estado no banco).
- Constante `__version__` no código e comando `versao`.

### 1.0.0 — 21/12/2026

- Primeira versão publicada: coleta a cada 15 minutos das 6h às 23h,
  detecção por entrada ou subida de posição, banco SQLite com consultas,
  itens, posições e execuções, importação do histórico diário de álbuns e
  playlists desde 8/12/2026, proteções de falha (pausa após 3 seguidas) e
  relatório semanal em JSON.
