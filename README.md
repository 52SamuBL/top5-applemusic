# Coletor de execuções do Apple Music

Programa em **Python** (somente biblioteca padrão) que conta quantas vezes cada
música, álbum e playlist foi tocado na conta do Apple Music de Samuel, para
montar o Top 5 semanal. Aprovado por Samuel em 21/12/2026.

## Por que ele existe

A Apple não fornece data nem contagem de execuções. O registro de faixas
tocadas recentemente (`GET /me/recent/played/tracks`) devolve cada faixa uma
única vez, da reprodução mais recente para a mais antiga. Ferramentas de
estatística resolvem isso consultando a lista com frequência e comparando uma
consulta com a seguinte — é o que este programa faz, sem modelo de linguagem
na coleta: cada consulta é uma chamada leve de leitura, sem custo de tokens.

## Como funciona

- **Faixas**: consulta a cada 15 minutos, das 6h às 23h
  (America/Sao_Paulo), buscando as 50 faixas tocadas mais recentes
  (a API aceita no máximo 25 por chamada; são duas chamadas por coleta).
- **Detecção**: comparando com a consulta anterior, faixa que entrou na lista
  ou subiu de posição foi tocada no intervalo e conta **uma execução**, com o
  instante da consulta como marca. Item que só desce de posição é resíduo
  antigo sendo empurrado por escutas novas e não conta (regra antirresíduo).
- **Primeira coleta**: a lista é registrada só como base, sem execuções
  retroativas inventadas.
- **Álbuns e playlists**: vêm do registro `/me/recent/played`, coletado
  diariamente às 5h; o histórico de snapshots desde 8/12/2026 foi importado
  com a mesma detecção entre dias consecutivos.
- **Limites honestos**: a mesma faixa tocada duas vezes dentro de 15 minutos
  conta uma execução; mais de 50 faixas num intervalo escapam as mais antigas.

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
  sequência**: registra a falha e espera a próxima janela de 15 minutos.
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

- Coleta de faixas: rotina `top5-coleta-faixas-apple-music`, a cada 15 minutos
  (o programa ignora os horários fora das 6h-23h), silenciosa em caso de
  sucesso.
- Edição semanal: rotina `top5-semanal-apple-music-direto`, segundas-feiras às
  15h05, montada a partir do banco (músicas, álbuns e playlists por execuções
  contadas; estilos pela frequência de gêneros das faixas executadas,
  ponderada pelas execuções).
