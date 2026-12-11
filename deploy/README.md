# Deploying all three bots as one stack

One stack runs everything, and **one dashboard** controls it all:

| Service | What it is | Reachable from |
|---|---|---|
| `hub` | **Predictions Bot + the dashboard for all three bots.** The only container on Traefik. | `https://BOT_DOMAIN/` |
| `cptb` | CPTB crypto bot, headless | only the hub, over the private `bots` network |
| `pcbp` | PCBP, headless (its control API only) | only the hub, over the private `bots` network |
| `migrate` | Runs once before the bots start: brings existing data across | (exits when done) |

- **One login, one dashboard.** CPTB and PCBP have no pages, no password logins and no published ports. The hub's server talks to them over the private `bots` network with a shared key per bot (`CPTB_TOKEN`, `PCBP_TOKEN`) and tells each bot which hub user acted, so their own logs say who did what. Browsers only ever talk to the hub and never see those keys.
- **Users and roles.** *Admins* control everything. *Viewers* see everything but can't change anything. Every account must set up an authenticator app (2FA) at first sign-in.
- **Alerts** go to Discord, email and the browser: a bot going down or coming back, kill switches, paper/live changes, trades, errors, failing checks and backups.
- **Audit log:** every sign-in and every change, with who, from where, and the result. Passwords, codes and keys are never written to it.
- **Daily backups** of all three bots, kept for 14 days by default.

Files:
- `deploy/stack.yml`: Portainer **Web editor**, all three from published images (recommended)
- `deploy/stack-git.yml`: Portainer **Repository** stack; the hub is built from this repo
- `docker-compose.yml`: the same from the command line
- `deploy/stack.env.example`: every variable, with explanations

---

## Before you deploy: image versions

The stack needs images that include the hub's control APIs:

| Image | Needs |
|---|---|
| `ghcr.io/xs-t/crypto-bot` | CPTB built from the change that adds `HEADLESS` and `INTERNAL_TOKEN` |
| `ghcr.io/xs-t/pcbp` | PCBP built from the change that adds the control API (`PCBP_API_PORT`) |
| `ghcr.io/xs-t/predictions-bot` | this repo |

Merge those changes in CPTB and PCBP first, and wait for their GitHub Actions to publish new images. An older CPTB image ignores `HEADLESS`, and an older PCBP image has no control API, so the hub would show them as not answering.

---

## Moving from separate stacks (your existing data)

Your data lives in the bots' old volumes (CPTB's is usually `<stack name>_crypto-bot-data`, PCBP's is `pcbp_data`). The `migrate` step copies each one into this stack **once**:

- **The originals are never changed.** They're mounted read-only, so they stay as a backup until you delete them yourself.
- **Databases are copied consistently.** It uses SQLite's own backup method, then checks the copy table by table, row counts included. Other files keep their owner and permissions.
- **Nothing half-copied is ever used.** The copy is built in a temporary folder and only moved into place once it's complete and checked. If anything fails, the bots don't start, the log says why, and the next deploy tries again from scratch.
- **It never overwrites.** If this stack's volume for a bot already has data, it's left exactly as it is, so redeploying is always safe.
- **It won't copy from a running bot.** If the old CPTB or PCBP still looks active (files changed in the last two minutes), it stops with a message, because two copies of a bot must never trade at the same time.
- **A record of each migration** is kept in the hub's volume and shown on the dashboard's **System** page.

Steps:
1. **Note the old volume names:** Portainer → **Volumes**.
2. **Stop the old CPTB and PCBP stacks** (and the Predictions Bot's, if you ran it on its own). Use **Stop**, or remove the stack **without** removing its volumes.
3. **Wait two minutes,** so the activity check sees they've stopped.
4. **Deploy this stack** with `OLD_CPTB_VOLUME` (and `OLD_HUB_VOLUME` if needed) set. `OLD_PCBP_VOLUME` already defaults to `pcbp_data`.
5. **Check the result** on the dashboard's System page, or in the `migrate` container's logs: each bot should say `copied … files`, `kept existing data` or `fresh start`.

**Inside each bot, existing databases upgrade themselves:** CPTB and the Predictions Bot add any missing columns on start and keep all rows; PCBP reads its older model formats. Existing hub accounts become admins and are asked to set up 2FA at their next sign-in.

**Prefer to keep using an old volume in place?** Set `CPTB_VOLUME=<old name>` (or `PCBP_VOLUME=pcbp_data`). The migrate step sees data there and leaves it alone.

**Rolling back:** stop this stack and start the old one again. Its volume was never touched.

---

## Deploy (Portainer + Traefik)

1. **Alpaca:** each trading bot needs its own paper account (CPTB, Predictions Bot, and PCBP if it trades). In Alpaca's account menu, open another paper account for each and generate keys there.
2. **Keys between the bots:** make two random values, 32+ characters each, for example `openssl rand -hex 32` twice. They go in `CPTB_TOKEN` and `PCBP_TOKEN`.
3. **Images:** a private repo's image needs Portainer to have a GHCR login (Registries → Add registry → `ghcr.io`, your GitHub user, a classic token with `read:packages`), or the package made public. **"unauthorized"** on deploy means an image couldn't be pulled: check the name first, then the login.
4. **Portainer:** Stacks → Add stack → **Web editor** → paste `deploy/stack.yml`.
5. **Environment variables:** upload a filled-in `deploy/stack.env.example`. Required: `BOT_DOMAIN`, `HUB_ADMIN_PASSWORD`, `CPTB_TOKEN`, `PCBP_TOKEN`, `CPTB_ALPACA_PAPER_KEY/SECRET`, `HUB_ALPACA_PAPER_KEY/SECRET`. PCBP's keys are optional; without them it runs its simulator.
6. **Deploy.** `migrate` runs and exits, then the three bots start.
7. **Open `https://BOT_DOMAIN/`,** sign in as `HUB_ADMIN_USER` / `HUB_ADMIN_PASSWORD`, and set up 2FA when asked. Then:
   - **Overview** should show all three bots answering.
   - **"Is each bot's trading and learning working?"** lists every check per bot.
   - **Alerts** page: add your Discord webhook and/or email, and press **Send a test alert**.
   - **Users** page: add accounts for anyone else (viewer or admin).
   - **System** page: press **Back up now** once to confirm backups work.

Match these to your Traefik:

| Variable | Default | How to find yours |
|---|---|---|
| `BOT_DOMAIN` | (required) | A DNS name pointing at your Traefik host |
| `TRAEFIK_NETWORK` | `traefik` | `docker network ls`; the network your Traefik container is on |
| `TRAEFIK_ENTRYPOINT` | `websecure` | Traefik static config: the HTTPS entrypoint |
| `TRAEFIK_CERTRESOLVER` | `letsencrypt` | Traefik static config: `certificatesResolvers.<name>` |

**What protects it:**
- HTTPS only, with HSTS, a strict Content-Security-Policy, no framing, and secure, same-site-only cookies.
- 2FA on every account, with each code usable once. Sign-ins are rate-limited per IP using the real client IP from Traefik.
- Viewers can't change anything, enforced on the server, not just hidden in the page. Switching a bot to live needs the person's password and a fresh 2FA code.
- The bots have no published ports and no login of their own. Only the hub, holding the right key, can reach their APIs.
- Containers run as non-root users, with all Linux capabilities dropped, no privilege escalation, and memory limits.

---

## Running it

**Updating:** set `PULL_POLICY=always` (or tick **Re-pull image**) and **Update the stack**. `migrate` runs again, sees the data already there, and does nothing. Your settings, models, users and alerts are kept.

**Logs:** Portainer → Containers → `predictions-bot`, the stack's `cptb` and `pcbp` containers, and `migrate`. Every change is also on the dashboard's **Audit** page.

**Locked out?**
- **Forgot the password:** Containers → `predictions-bot` → Console → `python -m app.reset_password NEW_PASSWORD` (resets the first admin).
- **Lost the phone with the 2FA app:** another admin resets your 2FA on the Users page. If you're the only admin: Console → `python -m app.reset_password NEW_PASSWORD --reset-2fa`.

**Incident checklist** (a bot misbehaves, or an alert you don't expect):
1. **Stop it:** **Kill all** in the top bar stops new trades on every bot at once; use **Stop + sell everything** to close positions too.
2. **Look:** check the alert's bot page, the Checks tab (Predictions Bot, CPTB) or "Is it working?" (PCBP), its Logs, and the Audit page for recent changes.
3. **Fix and resume:** reset each bot's kill switch on its own page, then start trading again.

---

## Backups

- **What:** every day at `backup_hour` (default 03:00, the container's `TZ`), the hub copies all three bots' data into the `bots_backups` volume, one folder per run: `hub.tar.gz`, `cptb.tar.gz`, `pcbp.tar.gz` and `manifest.json`.
- **How it copies safely:** databases are copied with SQLite's backup method while the bots run, then integrity-checked.
- **Retention:** backups older than `backup_keep_days` (default 14) are deleted, but the newest three are always kept.
- **Settings and status:** the dashboard's System page shows every backup, lets you download each file, and sets the schedule. A failed backup sends an error alert.
- **Off the server:** copy them elsewhere too, e.g. `docker run --rm -v bots_backups:/b -v $PWD:/out alpine cp -r /b /out`. A backup on the same disk doesn't protect you from losing the disk.
- **CPTB's session key** (`secret.key`) can't be read by the hub and isn't backed up. It's only used for logins, which CPTB no longer has in this stack.

### Restoring a backup

1. In Portainer, **stop the stack** (all bots must be stopped, or the restore would race a running bot).
2. Find the backup's name on the System page (e.g. `2026-12-11_030000`).
3. Run, once per bot you want to restore (`hub`, `cptb` or `pcbp`):
   ```
   docker run --rm -u 0 -v bots_backups:/backups:ro -v bots_cptb_data:/target \
     ghcr.io/xs-t/predictions-bot:latest python -m app.backups restore 2026-12-11_030000 cptb /target
   ```
   Use the volume that matches the bot: `bots_hub_data`, `bots_cptb_data` or `bots_pcbp_data`.
4. **Start the stack.**

The restore moves the volume's current contents into `.pre-restore-<time>/` inside the same volume first, so a restore can itself be undone. Delete that folder once you're happy.

Keys entered as Portainer stack variables are stored in Portainer's database and visible to anyone with access to the stack. Don't add live keys until you're ready.
