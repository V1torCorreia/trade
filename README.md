# trade

Usa o [TradingAgents](https://github.com/TauricResearch/TradingAgents) (v0.7.1, commit `9fa1196`)
como "empresa" de análise e liga as decisões a uma conta **Alpaca paper**.
O código não tem modo live.

```
watchlist ─► TradingAgents (analistas → debate bull/bear → trader → risco → portfolio manager)
          ─► rating: Buy / Overweight / Hold / Underweight / Sell
          ─► bridge/sizing.py (regras de risco fixas, em código)
          ─► Alpaca paper (ordens a mercado, válidas no dia)
```

## Instalação

```bash
git clone https://github.com/TauricResearch/TradingAgents.git vendor/TradingAgents
uv venv .venv --python 3.13
uv pip install --python .venv -e vendor/TradingAgents alpaca-py pytest
cp .env.example .env   # e preencher as chaves
```

## Uso

```bash
# 1. Testar a ligação à Alpaca e o sizing sem gastar LLM
.venv/Scripts/python -m bridge.run --signals NVDA=Buy,AAPL=Hold

# 2. Uma corrida barata dos agentes (1 ticker, 2 analistas), sem enviar ordens
.venv/Scripts/python -m bridge.run --tickers NVDA --analysts market,news

# 3. A watchlist completa, com envio das ordens para a conta paper
.venv/Scripts/python -m bridge.run --execute
```

Sem `--tickers` nem `--signals`, a lista do dia é **watchlist + posições abertas + picks do scout**.
As posições abertas entram sempre, para nenhuma ficar sem revisão quando sai da watchlist ou do scout.
De cada empresa entra só uma classe de ações (GOOG/GOOGL, BRK.A/BRK.B…, lista em `bridge/companies.py`):
a que tens em carteira, se houver. O scout também não sugere outra classe de uma empresa que já está na lista.

Cada corrida grava em `runs/<data>/`: `plan.json` (sinais, plano e origem de cada ticker), `scout.json`,
`reports/<TICKER>/` (relatórios dos agentes, com HTML), `transcripts/<TICKER>.txt` (todas as mensagens dos agentes)
e `executed.json` (ordens enviadas). O estado ao vivo fica em `runs/live.json`.
Uma segunda corrida com `--execute` no mesmo dia é recusada se não passares `--force`.

### Corridas interrompidas

Uma corrida dos agentes demora horas. Se o processo morrer a meio (reboot da VM, `kill`), o
`runs/<data>/progress.json` guarda o universo do dia e o sinal de cada ticker já acabado:

```bash
.venv/Scripts/python -m bridge.run --resume
```

O `--resume` acaba a corrida mais recente que ficou a meio, se começou há menos de 20 h (`--resume-max-age`).
Usa a mesma data, os mesmos tickers e o mesmo modo (com ou sem `--execute`). Só corre os agentes nos tickers
que faltam e nos que deram ERROR. Se o processo original ainda estiver vivo, não faz nada. O dashboard
marca uma corrida como **interrompida** quando o processo que a escrevia já não existe. Na VM, o
`trade-resume` faz isto sozinho 3 min depois de cada arranque.

### Scout (config.toml → `[scout]`)

Antes dos agentes, junta à watchlist os `top_n` tickers mais "em tendência" do dia:

1. **Candidatos** (Alpaca, grátis): mais ativos por negócios e por volume, maiores subidas/descidas
   e tickers citados nas notícias (Benzinga) das últimas 24 h.
2. **Filtros**: negociável e fracionável na Alpaca, ação (não ETF), preço ≥ `min_price`,
   capitalização ≥ `min_market_cap_b` (yfinance).
3. **Escolha**: uma chamada ao modelo quick com os candidatos e as manchetes, que prefere os que têm
   um catalisador concreto. Se o LLM falhar, ficam os de maior pontuação (`use_llm = false` faz sempre isso).

O resultado (candidatos, rejeitados e motivo, picks e razão) fica em `runs/<data>/scout.json`.
Se o scout falhar, a corrida segue só com a watchlist. `--no-scout` desliga-o numa corrida.
Os tickers em tendência são muitas vezes voláteis: o sizing aplica-lhes as mesmas regras de risco.

### Modelos grátis (OpenRouter)

Os modelos `:free` mudam e ficam muitas vezes limitados pelo fornecedor (erro 429 "Provider returned error").
Antes de uma corrida, confirma que os do `.env` respondem e chamam ferramentas:

```bash
.venv/Scripts/python -m bridge.probe_models          # os modelos quick/deep do .env
.venv/Scripts/python -m bridge.probe_models --free   # todos os :free com tool calling
```

Cada modelo testado gasta uma chamada do limite diário. Põe `TRADINGAGENTS_LLM_MAX_RETRIES=10` no `.env`
para as corridas aguentarem os 429 passageiros.

Um modelo `:free` também pode cair durante horas (404 "Provider returned error"), e um 404 não é repetido:
todas as ações acabam em ERROR. Para isso há reservas, tentadas pelo próprio OpenRouter no mesmo pedido:

```bash
TRADINGAGENTS_LLM_FALLBACKS=z-ai/glm-5.3:free,openrouter/free
```

O modelo de cada tier sai da lista, por isso a mesma lista serve ao quick e ao deep. O `openrouter/free`
escolhe um modelo gratuito qualquer, às vezes um pequeno (1-2B), por isso fica em último. Quando uma reserva
passa a responder, o dashboard mostra uma nota, e outra quando o modelo do `.env` volta.

Ao arrancar, a corrida confirma no catálogo do OpenRouter que os modelos do `.env` (tiers e reservas) ainda
existem. Um ID desaparecido faria o OpenRouter recusar todos os pedidos (400), por isso sai da corrida: uma
reserva desaparecida sai da lista, e um modelo de tier desaparecido dá lugar à primeira reserva válida.

### Avisos no telemóvel (ntfy)

Com `NTFY_TOPIC` no `.env` (instala a app [ntfy](https://ntfy.sh) e subscreve o mesmo tópico), a corrida avisa:

| Quando | Prioridade |
|---|---|
| Um modelo do `.env` já não existe no OpenRouter | alta |
| O OpenRouter marcou a retirada de um modelo para os próximos 14 dias | normal |
| Uma reserva respondeu no lugar de um modelo (primeira vez na corrida) | normal |
| Uma ação acabou em ERROR por erro do LLM (primeira vez na corrida) | alta |

Os avisos de catálogo trazem os `:free` mais recentes que chamam ferramentas, para escolher o substituto,
e abrem a lista de modelos grátis do OpenRouter ao tocar. Para testar o tópico:

```bash
.venv/Scripts/python -m bridge.ntfy "teste"
```

## Dashboard

```bash
.venv/Scripts/python -m bridge.dashboard     # abre http://127.0.0.1:8787
```

Deixa-o aberto num terminal e corre o `bridge.run` noutro. O dashboard mostra:

- **Corrida ao vivo**: em que ticker está, a etapa de cada agente (analistas → bull vs bear → trader → risco + PM),
  as ferramentas que chamam, as falas do debate e a decisão final, com atualização a cada 1,5 s.
- **Resumo da conta**: equity, caixa, investido, P&L não realizado e retorno face ao SPY.
- **Carteira vs SPY**: retorno acumulado dos últimos 3 meses, com tooltip e vista em tabela. O SPY (ETF do
  S&P 500) aparece também **à mesma exposição**: em cada dia só com a fração do equity que a carteira tinha
  investida, o resto em caixa (`bridge/benchmark.py`). Ficar acima dessa linha mostra que a vantagem vem das
  ações escolhidas e não de estar mais ou menos investido.
- **Sinais por dia**: grelha ticker × dia. Clicar num sinal abre o relatório completo dos agentes.
- **Posições** e **ordens** na Alpaca, e o **histórico de corridas** com os planos, as ordens enviadas e as transcrições.

Só escuta em `127.0.0.1` e só lê dados: não envia ordens.

## VM (Ubuntu)

```bash
git clone https://github.com/V1torCorreia/trade.git ~/trade && cd ~/trade
# do teu PC: scp .env vm:~/trade/.env
sudo npm i -g pm2          # se ainda não tiveres
bash deploy/install.sh     # idempotente: para atualizar, git pull && bash deploy/install.sh
pm2 startup                # uma vez, para o dashboard arrancar com a VM
```

O `deploy/install.sh` instala o venv e o TradingAgents (no commit testado), corre os testes e cria:

- **`trade-run.timer`** (systemd): seg-sex às 21:45 em Lisboa corre
  `bridge.run --execute --trading-day-only`, que sai sem fazer nada em feriados da bolsa US.
  Para começar só com simulações: `RUN_ARGS="--trading-day-only" bash deploy/install.sh`.
  Logs: `journalctl -u trade-run -f`. Próxima corrida: `systemctl list-timers trade-run.timer`.
- **`trade-dashboard`** (pm2): o dashboard em `127.0.0.1:4055`. Logs: `pm2 logs trade-dashboard`.
  Para o expor, usa o bloco de `deploy/Caddyfile.example`, **com `basic_auth`**: o dashboard
  não tem login e mostra a conta e as transcrições.

## Regras (config.toml → `[risk]`)

| Rating | Valor-alvo da posição |
|---|---|
| Buy | `max_position_pct` do equity (corta se estiver acima) |
| Overweight | pelo menos `overweight_fraction` do máximo; nunca reduz |
| Hold | mantém |
| Underweight | fica com `underweight_keep` da posição |
| Sell | fecha |
| REVIEW / ERROR | sem ordem |

Só long. As compras usam só o caixa acima de `cash_buffer_pct` (o dinheiro das vendas do dia não conta)
e nunca passam `max_invested_pct` de exposição total.

## Notas

- Corre de preferência depois do fecho (≈ 21:30 em Lisboa). Os agentes veem o dia completo
  e as ordens ficam em fila para a abertura seguinte.
- Os ratings não são determinísticos: o mesmo ticker no mesmo dia pode dar resultados diferentes.
- Antes de confiar no sistema, usa o backtest do TradingAgents:
  `.venv/Scripts/tradingagents backtest NVDA,AAPL --start 2026-06-01 --end 2026-10-01 --every 7`
- Isto é investigação, não aconselhamento financeiro.

## Testes

```bash
.venv/Scripts/python -m pytest tests
```
