# Deploying on Portainer (with or without Traefik)

Pick one row:

| Your setup | How the image gets built | Stack file |
|---|---|---|
| Portainer | Portainer builds it from your Git repo | `deploy/portainer/stack-git.yml` |
| Portainer | Prebuilt image (GHCR or built on the host) | `deploy/portainer/stack-image.yml` |
| Portainer + Traefik | Portainer builds it from your Git repo | `deploy/portainer-traefik/stack-git.yml` |
| Portainer + Traefik | Prebuilt image | `deploy/portainer-traefik/stack-image.yml` |

Every stack:
- keeps the bot's data (database, models, secret key) in a named volume, `predictions-bot-data`, so it survives redeploys and updates;
- has a health check (`/healthz`), so Portainer shows the container as healthy or unhealthy;
- reads all settings from Portainer's stack environment variables. A template with every variable is in `deploy/stack.env.example`.

Required variables: `ADMIN_PASSWORD`, `ALPACA_PAPER_KEY`, `ALPACA_PAPER_SECRET`, `CPTB_VOLUME`. Traefik stacks also need `BOT_DOMAIN`.

## Before you deploy

1. **Deploy CPTB and PCBP first.** This bot reads their data volumes, so both must exist on the same Docker host.
2. **Give it its own Alpaca paper account.** In Alpaca's account menu, open another paper account and generate keys there. If two bots share an account they see, and may sell, each other's coins.
3. **Find CPTB's volume name.** Portainer → **Volumes**. CPTB's stacks call it `crypto-bot-data`, so Portainer names it `<CPTB stack name>_crypto-bot-data` (e.g. `cptb_crypto-bot-data`). Put that in `CPTB_VOLUME`.
4. **PCBP's volume** is named `pcbp_data` by its own stacks, which is the default for `PCBP_VOLUME`.
5. **PCBP's candle size and horizon** aren't stored in its volume. If you changed `bar_interval` or `horizon_bars` in PCBP's `config.yaml`, set `PCBP_BAR_INTERVAL` / `PCBP_HORIZON_BARS` to match (defaults: `1Min`, `5`).

How it reads them safely:
- Both volumes are mounted **read-only** (`:ro`), and declared **external**, so removing this stack, even with "remove volumes", never deletes them.
- The container runs as **user 900**, the same user PCBP runs as, because PCBP saves its model files readable only by their owner. CPTB's files are readable by anyone.
- CPTB's database is read without locking it; it works whether CPTB is running, stopped or restarting.
- If either bot's volume is missing or unreadable, this bot keeps running without that advisor and the **Advisors** tab says why.

---

## Option A: build from your Git repo (easiest)

1. Push this project to a GitHub repo. It can be private.
2. In Portainer: **Stacks → Add stack** → name it `predictions-bot` → **Repository**.
   - Repository URL: `https://github.com/XS-T/Predictions-Bot`
   - Reference: `refs/heads/main`
   - Compose path: `deploy/portainer/stack-git.yml`, or `deploy/portainer-traefik/stack-git.yml` for Traefik
   - For a private repo: turn on **Authentication** and use a GitHub token with repo read access.
3. Under **Environment variables**, click **Load variables from .env file** and upload your filled-in copy of `deploy/stack.env.example`, or add the variables one by one.
4. **Deploy the stack.** The first build takes a few minutes, mostly installing pandas and scikit-learn.
5. Optional: turn on **GitOps updates** (polling or webhook), so pushing to `main` redeploys automatically.

## Option B: prebuilt image

**Option B1: GitHub builds it for you.** `.github/workflows/docker-publish.yml` builds `ghcr.io/xs-t/predictions-bot:latest` (amd64 + arm64) on every push to `main`. GHCR image names are always lowercase.

1. Push to GitHub, then wait for the **docker-publish** action to finish (Actions tab, green tick).
2. **A private repo makes a private image.** If Portainer already pulls your other private GHCR images, skip this step. Otherwise do one of these:
   - **Give Portainer a login (keeps it private):**
     1. On GitHub: Settings → Developer settings → Personal access tokens → **Tokens (classic)** → Generate new token (classic). Tick only `read:packages`. GitHub Packages don't accept fine-grained tokens.
     2. In Portainer: **Registries → Add registry → Custom registry**. Name it `GHCR`, set the registry URL to `ghcr.io`, and turn on authentication. Username: `XS-T`. Password: the token. Save. (Newer Portainer versions also offer a **GitHub** registry type; use the same username and token.)
   - **Or make the image public:** GitHub → your profile → **Packages → predictions-bot → Package settings → Change visibility → Public**. The code stays private; only the built image becomes pullable by anyone.
3. **Stacks → Add stack → Web editor.** Paste `deploy/portainer/stack-image.yml` (or the `-traefik` one). `BOT_IMAGE` already defaults to `ghcr.io/xs-t/predictions-bot:latest`.
4. To update later: open the stack, click **Update the stack**, and tick **Re-pull image**. Or set `PULL_POLICY=always`.

**"error from registry: unauthorized"** means GHCR refused the pull. GHCR gives the same answer for an image name that doesn't exist, so check, in this order:
1. `BOT_IMAGE` is exactly `ghcr.io/xs-t/predictions-bot:latest`. Older copies of these stack files defaulted to the placeholder `ghcr.io/your-github-user/...`, which always fails this way.
2. The docker-publish action has finished (Actions tab, green tick).
3. Portainer can see the image: if it already pulls your other private GHCR images, it can pull this one too; otherwise do step 2 above.
4. The token has `read:packages` and is a classic token, not a fine-grained one.

**Option B2: build on the Portainer host.** Copy the project to the server and run `sh deploy/build-image.sh` there. Then use the image stack with `BOT_IMAGE=predictions-bot:latest`.

---

## Plain Portainer (no Traefik)

The dashboard is on `http://<server-ip>:8002`. Change the port with `BOT_PORT`.

That's plain HTTP, so keep it on your home LAN or reach it over a VPN or SSH tunnel. Don't port-forward it to the internet. For access from outside, use the Traefik version.

## Portainer + Traefik

The stack publishes **no ports**. Traefik reaches the container over its Docker network, and serves the dashboard over HTTPS at `https://BOT_DOMAIN`.

Match these four variables to your Traefik setup:

| Variable | Default | How to find yours |
|---|---|---|
| `BOT_DOMAIN` | (required) | A DNS name that points at your Traefik host, different from CPTB's, e.g. `predictions.yourdomain.com` |
| `TRAEFIK_NETWORK` | `traefik` | `docker network ls`. It's the network your Traefik container is on (in Portainer: Containers → traefik → Networks) |
| `TRAEFIK_ENTRYPOINT` | `websecure` | Your Traefik static config: the HTTPS entrypoint (`entryPoints.<name>.address: ":443"`) |
| `TRAEFIK_CERTRESOLVER` | `letsencrypt` | Your Traefik static config: `certificatesResolvers.<name>` |

What the stack adds:
- `Host()` routing on your domain;
- TLS through your certificate resolver;
- security headers (HSTS, no framing, nosniff);
- secure-only login cookies (`COOKIE_SECURE=true`);
- real client IPs passed through from Traefik, so the login rate limit and logs see the actual visitor (`FORWARDED_ALLOW_IPS=*`, which is safe here because only Traefik can reach the container).

**LAN-only Traefik without certificates.** In the stack file, delete the two `tls` label lines and set `TRAEFIK_ENTRYPOINT` to your HTTP entrypoint (usually `web`). Then also change `COOKIE_SECURE: "true"` to `"false"`, or logins won't stick over plain HTTP.

**Traefik that sets the certificate resolver on the entrypoint** (`entryPoints.websecure.http.tls.certResolver`). Set `TRAEFIK_CERTRESOLVER` to that same name. That's harmless, or you can delete the `certresolver` label line.

---

## After it's running

- **Logs:** Portainer → Containers → predictions-bot → Logs. If you didn't set `ADMIN_PASSWORD`, the deploy is refused, so you'll never get a random password you can't find.
- **First start** downloads every hourly bar Alpaca has, plus 90 days of 1-minute bars for the coins PCBP has models for, then trains. Watch the status strip, then open the **Advisors** tab: CPTB and PCBP should both say *connected*.
- **Check trading works:** Settings → **Run paper trade test**.
- **Reset the dashboard password:** Containers → predictions-bot → **Console** (`/bin/sh`) → `python -m app.reset_password NEW_PASSWORD`.
- **Back up** the `predictions-bot-data` volume: Volumes → predictions-bot-data, or `docker run --rm -v predictions-bot-data:/d -v $PWD:/b alpine tar czf /b/predictions-bot-data.tgz -C /d .`.
- **Moving from Windows:** copy `data/bot.db` and `data/models/` into the volume to keep the bot's history and what it has learned.

Keys you enter as Portainer stack variables are stored in Portainer's database and shown to anyone with access to that stack. Give the bot its own Alpaca keys, and don't enable live keys until you're ready.
