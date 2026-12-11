# Predictions Bot

The third bot. It learns from its own Alpaca data **and** from the other two bots, [CPTB](https://github.com/XS-T/CPTB) and [PCBP](https://github.com/XS-T/PCBP), then paper trades on its own Alpaca account. It's built on CPTB, so the dashboard, safety rails, reality checks and learning loops described further down all work the same way; this section covers what's new.

## How it learns from CPTB and PCBP

Every hour, for each coin, it adds the other two bots' opinions to its own inputs:

| From | What it reads | Inputs it gets |
|---|---|---|
| **CPTB** | Its database (every prediction it has made, when, and how it turned out) and its current champion model. Read-only. | CPTB's latest probability that a trade wins, how old that call is, and how often its recent graded predictions were right |
| **PCBP** | Its per-coin model files. Read-only. Run on 1-minute candles this bot downloads from Alpaca, reproducing PCBP's predictions exactly (tested against PCBP's own code). | PCBP's latest predicted return, the average and direction of its last hour of predictions, and how often its direction was right over the past day |

It also gets whether the two agree. From those plus its own technical inputs, the model learns when each bot is worth listening to, for example trusting PCBP more on days its short-term calls have been landing.

**No looking into the future.**
- **CPTB:** its opinion at any moment is the latest prediction it had actually *made* by then. A prediction CPTB recorded late (say, catching up after a restart) only counts from when it was recorded.
- **Asking CPTB's model directly** happens only for live decisions it hasn't made a call on (a coin it doesn't follow, or while it's stopped), never for history.
- **Live recording:** every hour, what both bots said is saved, and later training uses those saved values instead of rebuilding them.

**Does it actually help? It measures that every training run.**
- **The check:** the same quick model is trained twice on the same rows, with and without the other bots' inputs, and both are scored on recent data neither has seen.
- **Auto mode (default):** if the advisors measurably don't help, that model version leaves them out. They keep being recorded and are tested again next run.
- **Other modes:** `always` and `off` are in Settings.
- **The Advisors tab** charts this for every model version.

**What to expect early on.** PCBP's view can be rebuilt for the last 90 days of 1-minute candles, and CPTB's only exists for as long as CPTB has been predicting. So the advisor part of the training data starts small and grows every hour all three bots run. PCBP's rebuilt history uses its *current* weights; for a 13-number linear model that has learned from months of data, this barely flatters it, and the hourly live recordings replace it over time.

**Its own account.** Give it a separate Alpaca paper account. Bots that share an account see, and may sell, each other's coins.

**Hourly candles, 1-day horizon by default.** It decides every hour, using CPTB's latest 4-hour view and PCBP's last hour of 1-minute calls. The horizon is configurable, and the horizon check below still applies.

### The master model: learning from its teachers

CPTB and PCBP keep running, each self-learning on its own Alpaca account. CPTB uses a neural network plus trees; PCBP uses an online neural network. This bot is the **master**: it learns from everything they do.
- **Their opinions** at every candle, plus their track records, so it learns when to trust each one.
- **CPTB's real closed trades** as training examples. Each one gets the market as this bot saw it when CPTB bought, labelled by what the trade really earned after CPTB's own fills and fees. They count 2× (paper) or 4× (live) a candle.
  - PCBP's trades last minutes, not the master's horizon, so they appear on the results table but aren't used as lessons.
- **An exam every training run:** on unseen data, graded on this bot's own definition of a win. It compares the master on its own, the master with the teachers' inputs, and each teacher alone, each teacher only on the hours it had an opinion.
- **Graduation:** after the master on its own beats both teachers by 0.005 AUC or more in 3 runs in a row. The teachers keep teaching either way.

The **Teachers** tab shows the exam per model version, the graduation streak, and all three bots' real trades over the last 30 days. Settings → **Learn from CPTB's real trades** turns the trade lessons off.

### One dashboard and one stack for all three bots: this bot is the hub

**The dashboard** at `https://BOT_DOMAIN/` controls the Predictions Bot, CPTB and PCBP:
- **Overview:** every bot's equity, positions, model and state, plus a live check of whether each bot's trading and learning is working (data fresh, model trained and beating a coin flip, predictions being made and graded, broker reachable, kill switch clear…).
- **Bot pages:** the Predictions Bot and CPTB get the full set of tabs (trades, predictions, learning, settings, checks, logs). PCBP's page has its models and accuracy history, positions, trade gate, journal and controls.
- **Controls:** start/pause, kill switch, close positions, settings, retrain and go live for each bot, plus **Pause all** and **Kill all**.
- **Users:** admins (full control) and viewers (read-only), each with 2FA. Going live needs the person's password and a 2FA code.
- **Alerts:** Discord, email and browser notifications. **Audit log:** every sign-in and change. **Backups:** daily, of all three bots.

**How it reaches the other bots:** CPTB and PCBP run headless on a private `bots` Docker network, with no Traefik, no published ports and no login. The hub's server calls their APIs with a shared key per bot and names the hub user acting, so each bot's own log says who did what. It also reads both bots' data volumes read-only to learn from them.

**Your existing data:** `migrate` copies CPTB's and PCBP's existing volumes into the stack once, checks the copy, and leaves the originals untouched. It never overwrites, and it refuses to copy from a bot that's still running.

Full steps, the runbook and restoring backups: [deploy/README.md](deploy/README.md).

**Other details:**
- **Running locally (`run.bat`):** set `CPTB_DATA_DIR` and `PCBP_DATA_DIR` in `.env` to the two bots' `data` folders, and `CPTB_URL`/`CPTB_TOKEN` and `PCBP_URL`/`PCBP_TOKEN` to control them.
- **PCBP's candle size and horizon** aren't stored in its files. If you changed `bar_interval` or `horizon_bars` in PCBP's `config.yaml`, set `PCBP_BAR_INTERVAL` / `PCBP_HORIZON_BARS` to match (defaults `1Min` / `5`).
- **If either bot isn't reachable,** this bot keeps working without it; the dashboard shows it as not answering and sends a "bot down" alert.
- **Tests:** `pip install -r requirements-dev.txt && pytest` (trading, learning and the hub: logins, 2FA, roles, audit, alerts, backups, connectors). They run on every push.

---

# Everything else (shared with CPTB)

A self-learning crypto trading bot for **Alpaca**, with a password-protected dashboard that controls everything.

The bot starts on Alpaca's **paper-trading account**. That's a real Alpaca account with fake money: orders go through the same API as live and fill against real-time market quotes. When you're ready, the bot switches to your live account. The code path is the same; only the keys and host change.

## Alpaca is the source of truth

The bot doesn't invent any numbers about your money. Everything comes from Alpaca through your API keys:

| What | Where it comes from |
|---|---|
| Capital, cash, buying power | `GET /v2/account`: whatever your Alpaca paper (or live) account holds |
| Equity curve | `GET /v2/account/portfolio/history` (24/7 continuous) |
| Positions and unrealized P&L | `GET /v2/positions`, re-synced every 30s. If you sell something yourself on Alpaca, the bot notices and follows. |
| Fills and prices | The order's `filled_qty` / `filled_avg_price` |
| Fee rate the model learns with | Your account's `crypto_tier`, mapped to Alpaca's published fee schedule (taker, since the bot uses market orders) |
| Fees actually charged | Buy fees: coins received vs coins filled. Sell fees: `CFEE` account activities, which Alpaca posts at end of day. |
| Slippage the model learns with | Median half bid/ask spread measured from Alpaca's live quotes |
| Daily loss check | Alpaca `equity` vs `last_equity` (previous close) |
| Which coins it can trade | `GET /v2/assets?asset_class=crypto`. Coins Alpaca doesn't list as tradable are removed or rejected. |
| Order history | `GET /v2/orders`, including orders you placed yourself |

Fee rate and slippage can't be typed in by hand. The only things you set are strategy choices: which coins, how confident it must be, position size as a fraction of your Alpaca equity, stops, and so on.

> **Read this first.** Most trading bots lose money, mainly to fees. Alpaca's base crypto fee is 0.25% per side (taker), so every round trip costs about 0.5% plus spread before the bot makes a cent. The bot only counts a "win" when a move beats your account's actual fee and spread. It **refuses to trade live** until its current model shows an after-fee edge on data it never trained on.
>
> Paper trade for weeks, not days, and only go live with money you can lose.

## Setup: Alpaca keys (5 minutes, free)

1. Sign up at https://alpaca.markets. A paper account is created automatically.
2. In the dashboard, make sure the account menu (top left) says **Paper**. Set the paper balance there if you want something other than $100k; the bot uses whatever the account holds. Then on the home page, under **API Keys**, click **Generate**. Copy both the key and the secret; the secret is shown once.
3. Put them in `.env`:
   ```
   ALPACA_PAPER_KEY=PK...
   ALPACA_PAPER_SECRET=...
   ```
   Paper keys also power the market data, so that's all you need to start.

## Check that Alpaca trading works (do this first)

Settings → **Run paper trade test**. On your Alpaca **paper** account it:

1. checks the account is active with crypto enabled;
2. reads BTC/USD's trading rules (minimum order, quantity step);
3. gets a live quote;
4. buys about $15 of BTC;
5. confirms the Alpaca position grew;
6. sells exactly what it bought;
7. confirms both orders appear in Alpaca's order history.

Every step shows pass or fail with Alpaca's own numbers. The test trade is not recorded as a bot trade, so it never affects what the bot learns. If any step fails, the message is Alpaca's own error.

## Spending limits

Settings → **Spending limits** caps what the bot may spend, on top of Alpaca's own buying power. 0 means no limit.

| Limit | Default | What it caps |
|---|---|---|
| Total invested at once | $2,000 | All bot positions together, at cost |
| Per coin | $500 | Each coin, with per-coin overrides (e.g. BTC $1,000, DOGE $100) |
| Per trade | $500 | Any single buy |
| Per day | $2,000 | Total bought in any rolling 24 hours (selling doesn't reset it) |

A buy that would go over a limit is trimmed to fit. If less than $10 of room is left, it's skipped and logged on the Checks tab. The Overview's **Spending** tile shows what's invested and what's been bought today.

## Coin picker: choosing the best coins from data

Settings → **Scan all Alpaca coins** scores every coin Alpaca lists as tradable (stablecoins skipped) on about a year of its data:

- days of history;
- the live bid/ask spread;
- dollars traded per day on Alpaca;
- how much of a typical move fees and spread eat;
- how random entries would have done;
- most important, **the net result of the current model's own picks on that coin**, graded as real trades **on data it never trained on**. Coins it trained on use that training's held-out exam; coins it never saw are scored on their last 180 days.

A coin is **recommended** when it has 300+ days of history, a round-trip spread under 1%, at least 10 signals to judge, and the model's picks made money after costs. Coins are ranked by that edge, then by skill. A model trained before this version has no per-coin exam, so its coins show "retrain for a fair test" instead of a flattering in-sample score.

**Use these** switches to the top N; **Add** and **Remove** change one coin. Changing coins retrains the model. Settings → **Auto-pick coins weekly** does it automatically (off by default).

## Reality checks: hallucination control (Checks tab)

The bot has no language model. Here, "hallucinating" means acting confidently on something real data doesn't back up. Before every prediction it checks:

- **Data freshness:** the newest Alpaca candle is under 2h old, and at most 3 of the last 48 hours are missing.
- **Sane candles:** no move far beyond the coin's typical size, and the close sits inside the candle's own high/low.
- **Live agreement:** the live Alpaca quote is within 3% of the last candle.
- **Familiar market:** fewer than 3 features sit outside anything seen in training (each model stores its training ranges).
- **Model agreement:** the neural network and the trees are within 25 points of each other.

Any failure means the bot **abstains**: the prediction is recorded with the reason and graded later, so you can see whether abstaining was right. It's never traded on, and never used to calibrate confidence. Live quotes that are wildly off are ignored rather than triggering a stop, and orders are skipped when the price has run away from the prediction.

**Automatic correction:** if recent signals made money far less often than the bot said (at least 30 signals, actual more than 10 points below stated, z < −2), it recalibrates, raises the entry threshold, retrains, and pauses live entries until a retrained model passes the edge check. If many predictions are out of range, it retrains on the newest data.

**Your corrections:**
- **Flag** a prediction or **Exclude** a trade so it's never learned from.
- **Mark bad data:** pick a coin and a time range. It's re-downloaded from Alpaca, excluded from training and grading, and predictions that relied on it are excluded from learning.
- **Pause** a coin.
- **Retrain with corrections** applies everything.

All the check thresholds are in Settings.

## How predictions are graded (and what the model learns to predict)

A prediction isn't graded on "did the price go up". It's graded as **the trade the bot would really have taken**, simulated hour by hour on Alpaca's hourly candles:

1. **Entry:** the open of the next hour after the candle closes, plus the measured spread or slippage. Alpaca's fee is taken in coin.
2. **Stop loss:** `stop_atr_mult` × ATR below entry. It trails up behind the highest high so far if the trailing stop is on.
3. **Take profit:** `tp_atr_mult` × ATR above entry.
4. **Hour by hour:**
   - If the stop is hit, it sells there. If the price gaps below the stop, it sells at that hour's open, as a real market order would.
   - If the target is hit, it sells there.
   - If both happen in the same hour, it assumes the stop came first. That's conservative.
   - If neither happens, it sells at the close of the last hour in the horizon.
5. **Exit:** the sell price minus slippage, with the fee charged again.

**Win** means that trade made money after all of the above. The model trains on exactly the same simulation (with a small `min_edge` safety margin on top), so what it learns to predict is what gets graded and what it trades.

The Predictions tab shows each prediction's net result, how it exited (stop, target or horizon) and the raw price move for comparison. Predictions graded by the old, simpler rule are regraded once automatically.

## Prediction horizon: how far out

Settings → **Prediction horizon** sets how far ahead it predicts, which is also the longest it holds a trade. The options run from 1 hour to 7 days, and must be a whole number of candles.

**The default is 1 day (24h), decided every hour:**
- A round trip costs about 0.6% at Alpaca's base fee plus spread.
- Over 4 hours, a typical crypto move is only about 1%, so costs eat roughly half of it.
- Over a day, a typical move is several percent, so costs are a small slice, while predictions still get graded and learned from every day.
- Much longer horizons mean slower feedback and more risk per trade.

**The horizon check** (Settings) works it out from *your* Alpaca data. For each horizon it shows the typical move, the share eaten by costs, and how a trade at a random time would have done under the same rules. It marks the recommended one: the shortest horizon where costs are at most a quarter of a typical move. **Use** switches to it and retrains.

## Training data on first start

- **Price history:** the bot downloads **every hourly bar Alpaca has** for each coin (Settings → History, where 0 = everything; that's the default). Upgrading from an older version fetches the earlier history backwards once.
- **Recency:** newer data still counts more (the recency half-life setting).
- **The bot's own trades:** its closed trades go into training as examples too, with the features it saw when it bought, labelled by what really happened after Alpaca's fills and fees. Paper trades count 3×, live trades 6×.
- **Grading the model:** it's always judged only on market data it has never seen.

## It sees every candle size

Each prediction sees the same market on **1m, 5m, 15m, 1h, 4h and 1d** candles at once, alongside the bot's own candle features. The bot keeps trading its own size.
- **What's measured:** for each size, momentum over 1, 4 and 16 candles, volatility, RSI, distance from the 20-candle average, position in the 20-candle range, and unusual volume. That's 48 inputs, named like `1d_r16` (the last 16 days' move) or `1m_vol16` (the last 16 minutes' volatility).
- **No peeking:** at a decision made when a candle closes, every size contributes only candles that had fully closed by then. A size with a data gap contributes nothing rather than old numbers. Tests check both.
- **1-minute history:** all of it is downloaded from Alpaca (Settings → **1-minute history**, 0 = everything), and 5m and 15m are built from it. The first download runs in the background, shown in the status strip, and resumes after a restart; once it's complete the bot retrains once so the model sees every size. Expect roughly 150–250 MB per coin.
- **Hourly, 4h and daily** come from the hourly store.
- **Existing models keep working:** they use the inputs they were trained on, and a new model only replaces the current one if it scores better on unseen data.

## How the bot learns from its Alpaca trades

**No trading until the predictions prove accurate.** While the checks below are failing, the bot buys nothing, on paper or live. It keeps predicting, grading and learning from price history, and stops, targets and exits still run on anything it already holds. Switching to live is also refused until they pass.
- **Where to see it:** the status strip says "trading locked until predictions prove accurate", and the Checks tab and the hub's overview show what it's waiting for.
- **When it changes:** the log and alerts record each lock and unlock.
- **Setting:** **No trading until predictions prove accurate** (on by default).

**Predictions first, then trade data.** Closed trades only start teaching once the bot's graded predictions have proven good. That applies to trades as training examples, to the losing-setups filter, and on the Predictions Bot to CPTB's trades too. Three things must all be true:
- **Enough predictions graded:** 300 by default.
- **Real skill on unseen data:** the live model's AUC is 0.55 or more.
- **Honest confidence:** on recent predictions, what it said matches what happened within 10 points, and the trade signals aren't overconfident.

With the trading lockout on (the default), trades only start once the gate opens; with it off, the bot paper trades meanwhile and keeps every trade, so they all teach the moment the gate opens. The Learning tab shows what it's still waiting for. Settings: **Predictions first, then trade data** (on/off) and the two thresholds.

- **Every closed trade** feeds the trade-history (meta) model. A trade counts as a win only if it made money after the fees Alpaca actually charged.
  - Sell fees post at end of day, so when they arrive the bot corrects the trade and re-learns.
  - Positions you close yourself on Alpaca are booked at Alpaca's fill price and learned from too.
  - Live trades count double, because they're real money and real fills.
  - A run of only losses is still a lesson: the model then rates similar setups at their actual (low) win rate and vetoes them.
  - On paper, about 1 in 5 vetoed setups still trades at half size, so the bot can find out whether it has improved instead of locking itself out.
- **Fill quality:** every fill is compared with the mid price at the moment the bot decided to trade. Once there are 10 or more fills, the median slippage (or the quoted spread, whichever is larger) becomes the slippage cost the market model trains with.
- **Prediction grading, calibration and the self-tuning threshold** keep running on every candle, as before.

The Learning tab shows how many Alpaca trades it has learned from (paper / live) and the real fill slippage.

## What it does

Every 1h (or 4h) candle close, the bot:

1. **Pulls fresh market data** from Alpaca's crypto data API. It keeps every hourly bar Alpaca has locally (and builds 4h bars from them), plus recent 1-minute bars for PCBP's coins.
2. **Predicts**, for each coin, the probability that price will be higher than *entry + round-trip fees + a safety margin* after N bars.
3. **Grades its old predictions** whose horizon has passed. That's its report card.
4. **Trades** on Alpaca:
   - Buys the strongest signals above the entry threshold, sized by confidence.
   - Sets an ATR-based stop loss and take profit, with an optional trailing stop.
   - Exits early if a signal turns bearish, or when the horizon is reached. If the signal is still bullish at that point, the trade is rolled forward instead.
5. **Learns** through four feedback loops:

| Loop | Learns from | What changes |
|---|---|---|
| Market model (neural network + trees) | All history plus the newest candles, weighted toward recent data | Retrains every 24h. A neural network and gradient-boosted trees are trained side by side, then blended in the proportion that does best on validation data. A new model only replaces the current one if it does at least as well on recent data neither model trained on (champion vs challenger). |
| Calibration | Its own graded predictions | Maps "model says 70%" to what actually happened, so confidence stays honest. |
| Threshold | Graded predictions | Auto-tunes the entry threshold to whatever has actually been profitable after fees, and gets pickier when nothing is working. |
| Trade meta-model | Its own closed trades | After 30+ trades, learns which kinds of setups lost money and vetoes or shrinks them. |

## Safety rails

- Starts in **paper mode** with trading **off**. You press *Start trading*.
- **Account-sized.** Each position is at most *max position size* × your Alpaca equity, scaled down when the bot is less confident, and never more than Alpaca's crypto buying power. To limit what the bot can risk live, fund the live account with only that much.
- **Your coins stay yours.** The dashboard marks positions you opened yourself as "you", and the bot never sells them. It only ever sells the quantity it bought.
- **Live mode** requires:
  - your password, plus typing `GO LIVE`;
  - a check that the Alpaca live account is ACTIVE with crypto enabled;
  - no open bot positions.

  It starts **paused**.
- **No proven edge = no live trades.** Paper keeps trading so it can keep learning.
- **Daily loss kill switch** (default −5% vs Alpaca's previous-close equity) blocks new trades until you reset it. The manual kill switch can also sell everything.
- **Spot only:** no leverage or shorting, so nothing can be liquidated.
- **No duplicate orders.** Every order has a unique client order ID. After a network error, the bot looks the order up instead of resubmitting.

## Run on Windows (testing)

1. Install Python 3.11+ (tick "Add to PATH").
2. Double-click `run.bat`. The first run creates `.venv`, installs packages, creates `.env` and opens it.
3. Set `ADMIN_PASSWORD` and your Alpaca paper keys in `.env`, save, and run `run.bat` again.
4. The dashboard opens at http://127.0.0.1:8002. Go to Settings → **Test paper account**.

The first start backfills about 2 years of hourly bars (a minute or two), then trains the first model. Watch progress in the **Logs** tab.

> Upgrading from an earlier version? Delete the `.venv` and `data` folders first. The symbols, fees and accounts all changed.

Manual alternative (e.g. from PyCharm):
```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env   (then edit it)
.venv\Scripts\python -m app.main
```

To try it with no keys at all, set `DATA_SOURCE=synthetic`. It runs on fake prices with a local simulator.

## The neural network

The market model is a blend of two models (Settings → **Model**: `ensemble`, which is the default, `neural` or `gbm`):

- **Neural network:** a feed-forward network (multi-layer perceptron) with two hidden layers of 32 and 16 ReLU units, trained with Adam and L2 weight decay. Inputs are the 30 price and BTC-context features, median-filled, standardised and clipped at ±5σ.
- **Gradient-boosted trees:** the original model.

How it trains:
- The network trains one epoch at a time on the older part of history, and is checked after every epoch on a validation slice it never trains on.
- Training stops once validation loss hasn't improved for 20 epochs. It keeps the weights from its best epoch, which is the point before it starts memorising noise.
- The trees and the network are blended in whatever proportion gives the lowest validation loss.
- The blend is then scored on the most recent data neither model has seen. That score decides whether it replaces the live model.

**Learning tab graphs:**
- Training vs validation loss per epoch, and validation AUC per epoch. These update live while it trains, with a marker at the epoch it kept.
- AUC on unseen data for the network, the trees and the blend, for every model version, so you can watch it improve over time.

It's scikit-learn's neural network (no PyTorch or GPU needed), so it installs the same on Windows, Docker and ARM boards.

## Managing trained models

Every training run is a model version. The newest winner is **champion** (live); the ones it replaced are **retired** (kept on disk for rollback). Challengers that lost are **rejected**; they keep only their scores, no file.

The Learning tab's model history has these controls:
- **Use:** makes a retired model live again (a rollback). Only possible when it was trained for your current timeframe and horizon.
- **Delete:** removes one retired or rejected model, file included. The live model can't be deleted.
- **Delete retired models:** removes all retired and rejected models except the newest N. It also clears model files nothing points to, for example from an interrupted run.
- Settings → **Auto-delete old models** does the same after every training run, keeping the newest N.

**Upgrading from a version before the neural network:** your existing models, predictions, trades and calibration are all kept. Your current trees-only model stays live until the new neural-network blend beats it on the same unseen-data test. It's not thrown out automatically. (Choosing a different Model setting yourself does switch straight to the new type.)

Model files are found by name inside the current `data/models` folder. Moving the data folder (Windows to a Docker volume, or to another server) keeps every model working.

## Deploy with Docker / Portainer / Traefik

See **[deploy/README.md](deploy/README.md)**: one stack for all three bots, with this bot as the Traefik hub. It works from the published images (`deploy/stack.yml`), from this repo (`deploy/stack-git.yml`), or from the command line (`docker compose --env-file deploy/stack.env up -d --build`). The included GitHub Action publishes this bot's image to GHCR.

## Going live

1. Paper trade until all of these are true:
   - the **Learning** tab shows the edge check passing;
   - the calibration chart hugs the diagonal;
   - paper P&L is positive *after fees* over a meaningful number of trades.
2. Open an Alpaca live account and fund it with only what you're fine losing. The bot sizes from that balance. Crypto has to be available in your state; **Test live account** will tell you.
3. Switch the Alpaca dashboard to **Live**, generate live API keys, add `ALPACA_LIVE_KEY` / `ALPACA_LIVE_SECRET` to `.env`, and restart.
4. Close any paper positions. Then **Switch to LIVE…** → **Start trading**.

## How the Alpaca connection works (`app/alpaca_client.py`)

Built from docs.alpaca.markets:

- **Hosts:**
  - Trading: `paper-api.alpaca.markets` (paper) or `api.alpaca.markets` (live).
  - Data: `data.alpaca.markets/v1beta3/crypto/us`.
  - Auth uses the `APCA-API-KEY-ID` / `APCA-API-SECRET-KEY` headers.
- **Orders:** market orders with `qty` and `time_in_force=gtc`, rounded to the coin's `min_trade_increment` and checked against its `min_order_size`.
  - The bot polls each order until it's done. If it's still working after 30 seconds, the bot cancels it and keeps whatever filled.
  - If a sell only partly fills, the rest stays open and is retried on the next 30-second tick.
- **Fees:** Alpaca takes crypto fees from the asset you receive: coins on a buy, USD on a sell.
  - On buys, the bot reads the position after the fill, so it knows exactly how many coins it got.
  - Sell fees post at end of day as `CFEE` activities. The bot matches them to the trade hourly. If Alpaca never posts one (for example, if paper doesn't charge it), nothing is booked.
- **Positions:** looked up by the slash-less symbol (`BTCUSD`).
  - If you hold the same coin yourself in that account, the bot only ever sells its own quantity.
  - It's still cleanest to give the bot an account (or paper account) of its own.

## Dashboard

A status strip at the top of every page shows what the bot is doing right now:
- downloading history from Alpaca, with a progress bar;
- training, with the current stage and elapsed time;
- **Ready** (green), with the model version, whether trading is on, the next candle, and the result of the last training run.

A pop-up appears when training finishes and whenever the bot buys or sells. Click **Enable desktop alerts** to also get them as browser notifications while the tab is in the background.


- **Overview:** Alpaca account line (number, status, fee tier), Alpaca equity and change since previous close, buying power, unrealized P&L, the Alpaca equity curve, live signals, and every Alpaca position, marked bot or you.
- **Trades:** the bot's round trips at Alpaca fill prices and fees, P&L by coin and exit reason, and Alpaca's order history.
- **Predictions:** every prediction and how it turned out.
- **Learning:** calibration chart, the four learning loops, model history with why each challenger was promoted or rejected, and *Retrain now*.
- **Settings:**
  - mode, and account tests for paper and live;
  - coins, timeframe, horizon, thresholds, sizing, stops and kill-switch level;
  - read-only costs from Alpaca, the list of tradable coins, change password.
- **Logs:** everything the bot did, filterable to trades, warnings or errors.

## Files

```
deploy/               Combined stack for all three bots (hub on Traefik), env template, guide
.github/workflows/    GitHub Action that builds the Docker image to GHCR
app/config.py         .env loading
app/db.py             SQLite models + runtime settings (defaults live here)
app/alpaca_client.py  Alpaca trading + crypto market-data REST client
app/market_data.py    Bar sync, 1h storage, 4h resampling, latest quotes
app/advisors.py       CPTB + PCBP: read-only access, their opinions as hourly inputs, live recording, Advisors tab data
app/pcbp_compat.py    PCBP's model format and its 12 inputs, rebuilt exactly (vectorised)
app/migrate_volumes.py  One-time copy of the bots' old volumes into the combined stack (originals untouched)
app/features.py       Technical + BTC-context features, fee-aware labels
app/models.py         Neural network (epoch-by-epoch, early stopping), gradient-boosted trees, ensemble blend
app/learner.py        Training, champion/challenger, calibration, threshold tuning, trade meta-model
app/coinpicker.py     Coin picker: scores every Alpaca coin on history, spread, costs and the model's unseen-data picks
app/reality.py        Reality checks: data integrity, out-of-range, disagreement, overconfidence monitor, corrections
app/brokers.py        Alpaca broker (paper/live) + offline simulator
app/engine.py         Main loop: Alpaca sync (account, costs, positions, fees), predict, grade, trade, risk
app/api.py            Dashboard API (login, sessions, controls)
app/static/           Dashboard UI
```

## Notes

- The Alpaca code was tested against a simulated Alpaca API, not a real account. Run *Test paper account* first and watch the first few paper trades in the Logs tab.
- Paper fills don't model slippage, market impact or queue position, so real results will be a bit worse.
- To start paper trading over, create a fresh paper account on alpaca.markets (you choose its starting balance there) and swap its keys into `.env`.
- Forgot your password? Run `python -m app.reset_password NEW_PASSWORD` (Docker: `docker compose exec bot python -m app.reset_password NEW_PASSWORD`).
