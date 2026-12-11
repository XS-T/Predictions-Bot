# Deploying all three bots as one stack

One stack runs everything:

| Service | What it is | Reachable from |
|---|---|---|
| `hub` | **Predictions Bot**, the hub. The only container on Traefik. | `https://BOT_DOMAIN/` |
| `cptb` | CPTB crypto bot | `https://BOT_DOMAIN/cptb/`, through the hub |
| `pcbp` | PCBP | `https://BOT_DOMAIN/pcbp/`, through the hub |
| `migrate` | Runs once before the bots start: brings existing data across | (exits when done) |

- **CPTB and PCBP have no Traefik configuration and publish no ports.** They sit on a private Docker network called `bots`. The hub reaches them there by name (`http://cptb:8000`, `http://pcbp:8501`), serves their dashboards under `/cptb/` and `/pcbp/`, and reads their data volumes read-only to learn from them.
- **You log in to the hub first.** PCBP's dashboard has no login of its own, so the hub's login is what protects it. CPTB still asks for its own login as well. The hub never passes its own login cookie on to the other bots.
- **The hub's header links to both dashboards,** with a green dot when each one is up.

Files:
- `deploy/stack.yml` — Portainer **Web editor**, all three from published images (recommended)
- `deploy/stack-git.yml` — Portainer **Repository** stack; the hub is built from this repo
- `docker-compose.yml` — the same from the command line
- `deploy/stack.env.example` — every variable, with explanations

---

## Moving from separate stacks (your existing data)

Your CPTB and PCBP data lives in their old volumes (CPTB's is usually `<stack name>_crypto-bot-data`, PCBP's is `pcbp_data`). The `migrate` step copies each one into this stack **once**:

- **The originals are never changed.** They're mounted read-only, so they stay as a backup until you delete them yourself.
- **Databases are copied consistently.** It uses SQLite's own backup method, then checks the copy table by table, row counts included. Other files keep their owner and permissions.
- **Nothing half-copied is ever used.** The copy is built in a temporary folder and only moved into place once it's complete and checked. If anything fails, the bots don't start, the log says why, and the next deploy tries again from scratch.
- **It never overwrites.** If this stack's volume for a bot already has data, it's left exactly as it is, so redeploying is always safe.
- **It won't copy from a running bot.** If the old CPTB or PCBP still looks active (files changed in the last two minutes), it stops with a message, because two copies of a bot must never trade at the same time.
- **A record of each migration** (files, sizes, database checks) is kept in the hub's volume under `.migration/`.

Steps:
1. **Note the old volume names:** Portainer → **Volumes**.
2. **Stop the old CPTB and PCBP stacks** (and the Predictions Bot's, if you ran it on its own). Use **Stop**, or remove the stack **without** removing its volumes.
3. **Wait two minutes,** so the activity check sees they've stopped.
4. **Deploy this stack** with `OLD_CPTB_VOLUME` (and `OLD_HUB_VOLUME` if needed) set. `OLD_PCBP_VOLUME` already defaults to `pcbp_data`.
5. **Check the result:** open the `migrate` container's logs. Each bot should say `copied … files`, `already has data` or `fresh start`. Then check that each dashboard shows its history.

**Inside each bot, existing databases upgrade themselves:**
- **CPTB and the Predictions Bot** add any missing columns on start and keep all rows.
- **PCBP** reads its older model formats.

**Prefer to keep using an old volume in place?** Set `CPTB_VOLUME=<old name>` (or `PCBP_VOLUME=pcbp_data`). The migrate step sees data there and leaves it alone.

**Rolling back:** stop this stack and start the old one again. Its volume was never touched.

**Once you've checked everything,** you can delete the old volumes yourself. Until then they're your backup. Note that `docker compose down -v` on this stack would remove them as well.

---

## Deploy (Portainer + Traefik)

1. **Alpaca:** each trading bot needs its own paper account (CPTB, Predictions Bot, and PCBP if it trades). In Alpaca's account menu, open another paper account for each and generate keys there.
2. **Images:** the defaults are `ghcr.io/xs-t/predictions-bot`, `ghcr.io/xs-t/crypto-bot` and `ghcr.io/xs-t/pcbp`, built by each repo's GitHub Action. A private repo's image needs Portainer to have a GHCR login (Registries → Add registry → `ghcr.io`, your GitHub user, a classic token with `read:packages`), or the package made public. **"unauthorized"** on deploy means one of the images couldn't be pulled: check the name first, then the login.
3. **Portainer:** Stacks → Add stack → **Web editor** → paste `deploy/stack.yml`.
4. **Environment variables:** upload a filled-in `deploy/stack.env.example`. Required: `BOT_DOMAIN`, `HUB_ADMIN_PASSWORD`, `CPTB_ALPACA_PAPER_KEY/SECRET`, `HUB_ALPACA_PAPER_KEY/SECRET`. PCBP's keys are optional; without them it runs its simulator.
5. **Deploy.** `migrate` runs and exits, then the three bots start.
6. **Open `https://BOT_DOMAIN/`,** log in, and use the **CPTB ↗** / **PCBP ↗** links in the header.

Match these to your Traefik:

| Variable | Default | How to find yours |
|---|---|---|
| `BOT_DOMAIN` | (required) | A DNS name pointing at your Traefik host |
| `TRAEFIK_NETWORK` | `traefik` | `docker network ls`; the network your Traefik container is on |
| `TRAEFIK_ENTRYPOINT` | `websecure` | Traefik static config: the HTTPS entrypoint |
| `TRAEFIK_CERTRESOLVER` | `letsencrypt` | Traefik static config: `certificatesResolvers.<name>` |

The hub gets HSTS, nosniff and no-framing headers, secure-only cookies, and real client IPs from Traefik. CPTB gets the visitor's IP from the hub, so its login rate limit still works.

**Updating:** set `PULL_POLICY=always` (or tick **Re-pull image**) and **Update the stack**. `migrate` runs again, sees the data already there, and does nothing.

---

## After it's running

- **Advisors tab** (hub): CPTB and PCBP should both say *connected*, and the header dots should be green.
- **First start** (fresh hub): downloads every hourly bar Alpaca has, plus 90 days of 1-minute bars for the coins PCBP has models for, then trains.
- **Logs:** Portainer → Containers → `predictions-bot`, the stack's `cptb` and `pcbp` containers, and `migrate`.
- **Passwords:** reset the hub's with Containers → `predictions-bot` → Console → `python -m app.reset_password NEW_PASSWORD`, and CPTB's the same way in its container.
- **Backups:** the three volumes `bots_hub_data`, `bots_cptb_data`, `bots_pcbp_data`, e.g. `docker run --rm -v bots_cptb_data:/d -v $PWD:/b alpine tar czf /b/cptb.tgz -C /d .`.

Keys entered as Portainer stack variables are stored in Portainer's database and visible to anyone with access to the stack. Don't add live keys until you're ready.
