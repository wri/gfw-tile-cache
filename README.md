# GFW Tile Service
Raster and vector tile API for datasets in the [GFW Data API](https://github.com/wri/gfw-data-api) and Titiler dynamic tiling for raster assets in publicly accessible cloud storage.

## Developing
Run the service from a local [uv](https://docs.astral.sh/uv/) virtualenv, with your local
code, against the production Data API database and the `gfw-data-lake` bucket. There is no
Docker image to build, code changes reload right away, and you can use a debugger.

Prerequisites: `uv`, plus `gcc`, `libpq-dev` and `psql` (`psycopg2` is built from source).
Python 3.11 is fetched by uv if needed.

* Make sure your AWS profile (e.g. `gfw`) works in the production account
  (`aws sts get-caller-identity --profile gfw`), and install the AWS CLI's
  [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).
  The database is reached through an SSM port-forwarding session.

* Copy `.env.example` to `.env` (git-ignored) and fill it in: the **read only** database
  credentials (`DATABASE_RO`, `DB_USER_RO`, `DB_PASSWORD_RO`) from the production secrets
  manager, and `AWS_PROFILE`, a profile in `~/.aws` with access to the data lake bucket.
  With `SSM_TARGET` set (as in the example), the script opens the database tunnel and
  closes it on exit. Otherwise, open it yourself first:

    ```AWS_PROFILE=gfw AWS_DEFAULT_REGION=us-east-1 aws ssm start-session --target i-0a5e9e6931ed704c0 --document-name AWS-StartPortForwardingSessionToRemoteHost --parameters '{"host":["new-larger-instance.ch3jv7fz9pj1.us-east-1.rds.amazonaws.com"],"portNumber":["5432"],"localPortNumber":["5432"]}'```

* Run from the root directory:
```./scripts/run_local```

  This runs `uv sync` (creating `.venv` the first time), checks the database login, and
  starts uvicorn on `localhost:8088` with auto-reload. Options: `--gunicorn` runs gunicorn
  as the container does, `--port N` changes the port, `--no-sync` skips `uv sync`, and
  `--tunnel-only` just opens the tunnel.

* Use explicit versions in tile URLs (e.g. `/gfw_integrated_alerts/v20261205/...`).
  In production, the CloudFront CDN redirects `latest` to the current version before the
  request reaches the service; locally there is no CDN, so `latest` fails.

* With `ENV=dev` (as in the example `.env`), the service's own calls to the Data API and
  RW API go to production, matching the production database, and error responses include
  the full traceback.

* To debug in VS Code: run `./scripts/run_local --tunnel-only` (or open the tunnel
  yourself), then start the "Tile cache: local (debug)" configuration in
  `.vscode/launch.json`. It reads `.env` directly.

* To scan each commit for secrets (detect-secrets against `.secrets.baseline`, plus AWS
  credential and private key checks): `uv run pre-commit install`.

## Running tests
Tests run in Docker, with a test Postgres database and LocalStack, as they do in CI:
```./scripts/test```

Pass a path under `tests/` to run part of the suite, e.g. `./scripts/test unit`, and
`--no_build` to reuse the last test image.
