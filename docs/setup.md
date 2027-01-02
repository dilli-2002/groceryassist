# Development setup

For Windows 11 with an NVIDIA GPU. Every tool here is free.

## 1. WSL2 and Ubuntu

In PowerShell as administrator, then restart Windows:

```powershell
wsl --install
```

Limit what Linux can use by creating `%USERPROFILE%\.wslconfig`:

```ini
[wsl2]
memory=8GB
processors=8
networkingMode=mirrored
```

Mirrored networking lets Ubuntu use `localhost` to reach programs on Windows,
such as Ollama. Apply it with `wsl --shutdown`, which also stops Docker.

**Check (in Ubuntu):** `nproc` prints `8`, and `wslinfo --networking-mode` prints
`mirrored`.

## 2. Docker Desktop

```powershell
winget install --id Docker.DockerDesktop -e --source winget
```

In Docker Desktop, open **Settings > WSL integration**, turn on the default
distro, and apply. Docker Desktop must be running before you use `docker`.

**Check (in Ubuntu):** `docker run --rm hello-world` prints "Hello from Docker!".

## 3. VS Code

Install the WSL extension:

```powershell
code --install-extension ms-vscode-remote.remote-wsl
```

**Check:** `code --list-extensions` includes `ms-vscode-remote.remote-wsl`.

## 4. uv and Python 3.12

In Ubuntu:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal afterwards.

**Check (in Ubuntu):** `uv python find 3.12` prints a path.

## 5. Ollama

Ollama runs on Windows so it can use the GPU directly:

```powershell
winget install --id Ollama.Ollama -e --source winget
ollama pull llama3.2:3b
```

**Check:** after `ollama run llama3.2:3b "Say hello"`, `ollama ps` shows the
model on the GPU.

**Check (in Ubuntu):** `curl http://localhost:11434/api/version` prints a version.

The first question takes 10 seconds or more, because the model has to load. Later
ones are fast until it has been idle for 5 minutes. Do not set `OLLAMA_HOST` to
`0.0.0.0`: Ollama has no password, so anyone on the same Wi-Fi could use it.

## 6. Get the code

Keep the code inside Linux, not under `/mnt/c`, because file access is faster:

```bash
mkdir -p ~/projects && cd ~/projects
git clone https://github.com/dilli-2002/groceryassist.git
```

**Check:** `git -C ~/projects/groceryassist status` shows branch `main`.

## 7. Install the project

```bash
cd ~/projects/groceryassist
uv sync
uv run pre-commit install
cp .env.example .env
```

Then change the five database passwords in `.env`. Git ignores that file.

**Check:** `uv run pytest -m "not integration"` and
`uv run pre-commit run --all-files` pass.

Linting, formatting and type checks now run before every commit.

## 8. Start the database

```bash
docker compose up -d --wait
uv run alembic upgrade head
```

The first start creates four limited users, and Alembic creates the tables. Later
changes to the `.env` passwords do not affect a database that already exists. To
start again, run `docker compose down --volumes`, which **deletes all its data**.

If your database is older than the refund, staff or chats user, add the missing user
once. First add its `POSTGRES_..._PASSWORD` and `DATABASE_..._URL` lines from
`.env.example` to `.env`. For the staff user, use `03-staff-role.sql` here,
and for the chats user `04-chats-role.sql`:

```bash
docker compose up -d --wait
docker compose exec db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /docker-entrypoint-initdb.d/02-refunds-role.sql'
```

To change the tables, create a new migration and fill in both functions:

```bash
uv run alembic revision --rev-id 0002 -m "describe the change"
```

Never edit a migration that is already on `main`. `uv run alembic downgrade -1`
undoes the latest one, including any data in tables it created. The dbt views
depend on the store tables, so before undoing a migration, remove them with
`DROP SCHEMA analytics, clean CASCADE`. `dbt build` creates them again.

**Check:** `uv run pytest` passes, including the database tests.

## 9. Schedule the pipeline with Airflow

Airflow lives in its own environment, because it pins its own versions of many
packages:

```bash
uv tool install --python 3.12 "apache-airflow==3.4.1" \
  --with-executables-from apache-airflow-core \
  --constraints https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.12.txt
```

Start it, and leave this terminal open:

```bash
scripts/airflow.sh standalone
```

In a second terminal, switch the daily job on once:

```bash
scripts/airflow.sh dags unpause daily_store
```

The page is at <http://localhost:8080>. The user is `admin`, and the password is
in `~/airflow/simple_auth_manager_passwords.json.generated`.

The job runs at 6am Melbourne time while Airflow and the database are running. If
the laptop was off at 6am, it runs once when Airflow next starts. **Each run
rebuilds the whole fake store as of that date**, so individual orders change.

**Check:** `scripts/airflow.sh dags list-import-errors` prints `No data found`.

## 10. Debug in VS Code

Open the project from Ubuntu with `code .` and install the recommended
extensions when asked. Click left of a line number to add a breakpoint, open
**Run and Debug**, choose **Whole pipeline** and press F5. The program pauses at
that line, so you can look at every variable.

**Check:** a breakpoint inside `check_rows` in `data_pipeline/quality.py` pauses
the program.

## 11. Add the AI models

Create a free key at [Google AI Studio](https://aistudio.google.com/apikey) and at
[Groq](https://console.groq.com/keys), and add them to `.env`. Neither needs a
card. Both are optional: without them, the local Ollama model answers.

Free Gemini requests may be used to improve Google's products, so never send real
personal data.

**Check:** `uv run python -m groceryassist.llm` lists every model as `works`.

## 12. Make the policies searchable

```bash
uv run alembic upgrade head
uv run python -m groceryassist.policy_search --index
```

The first run downloads a small AI model. Run the second command again whenever a
policy changes.

**Check:** `uv run python -m groceryassist.policy_search "my eggs were smashed"`
lists `Damaged items` in the first two.

## 13. Start the web API

Fill in `SIGN_IN_SECRET` in `.env`. This makes a random value:

```bash
openssl rand -hex 32
```

Then start it:

```bash
uv run uvicorn --factory groceryassist.api:create_app
```

Make accounts for a customer and a staff member. Each command asks for a new password:

```bash
uv run python -m groceryassist.accounts customer135@example.com
uv run python -m groceryassist.accounts staff@example.com --staff
```

Open <http://localhost:8000/docs>, choose **Authorize** and sign in with one of them. Leave
the other boxes empty. On the chat page, **Try the demo** needs no account.

**Check:** <http://localhost:8000/v1/health> shows `{"status":"ok"}`.

## 14. Connect an AI app

Any app that supports MCP can start the server itself. Many read a settings file like
this one. Change the folder to where your project is:

```json
{
  "mcpServers": {
    "groceryassist": {
      "command": "uv",
      "args": [
        "run", "--directory", "/home/you/projects/groceryassist",
        "python", "-m", "groceryassist.mcp_server", "--customer", "135"
      ]
    }
  }
}
```

If the app runs on Windows and the project is in WSL, start `uv` through `wsl.exe`:

```json
"command": "wsl.exe",
"args": [
  "-d", "Ubuntu", "--", "/home/you/.local/bin/uv",
  "run", "--directory", "/home/you/projects/groceryassist",
  "python", "-m", "groceryassist.mcp_server", "--customer", "135"
]
```

The first policy search takes several seconds, because it loads a small AI model.

**Check:** the app lists five tools, and "what did I order last?" shows the customer's
orders.

## 15. Run the API in Docker

Stop the API from step 13 first, because both use port 8000. `.env` needs the same values.

```bash
docker compose --profile app up -d --build --wait
```

The first build downloads several hundred MB and takes several minutes. Later ones take seconds. It
creates missing tables and indexes the policies, but adds no store data. If your database
is empty, fill it with `uv run python -m data_pipeline.run`.

To see the logs, or to stop only the API:

```bash
docker compose --profile app logs api
docker compose stop api
```

Without `--profile app`, `docker compose` starts only the database, as before. Inside Docker,
all your sign-ins can seem to come from one address, so they share one limit.

**Check:** <http://localhost:8000/v1/health> shows `{"status":"ok"}`.

The chat page is at <http://localhost:8000>.

## 16. Change the chat page

Only needed to work on the page itself: Docker builds it for you. Install
[Node 24](https://nodejs.org/en/download), start the API as in step 13, and in a second
terminal:

```bash
cd web
npm ci
npm run dev
```

Open the address it prints. The page updates while you edit. Before you commit:

```bash
npm run check
npm test
```

If you run the API without Docker, `npm run build` makes it serve the page as well.

**Check:** `npm test` passes.

## 17. Turn on monitoring

Optional. The easy way is Langfuse Cloud, which has a free plan that needs no card:

1. Sign up at <https://cloud.langfuse.com> and create a project.
2. Create API keys in the project's settings and put them in `.env`:

   ```ini
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_URL=https://cloud.langfuse.com
   ```

   Use the address that the page shows with your keys, because it depends on the region.
3. Start the API again and send a message in the chat.

You can also [run Langfuse yourself](https://langfuse.com/self-hosting/deployment/docker-compose),
but it asks for 16 GB of memory, so do not start it next to everything else on a laptop.

**Check:** Langfuse shows a trace called `reply`, with the models and tools inside it.

## 18. Put the demo online

Free, and neither site should ask for a card. If one does, stop. Do this after the changes
are on `main`.

1. **Database.** Sign up at <https://neon.com> and create a project in Sydney with
   Postgres 17. Copy its connection address into a new file called `.env.hosted`:

   ```ini
   DATABASE_URL=postgresql://...
   ```

2. **Fill it.** This makes the limited users, the tables, the orders and the policies. It
   replaces what is in that database, and adds the other addresses to the file:

   ```bash
   uv run python -m data_pipeline.hosted
   ```

3. **App.** Sign up at <https://render.com> with GitHub, choose New, then Blueprint, and pick
   this repository. Render reads [`render.yaml`](../render.yaml) and asks for the four
   limited addresses in `.env.hosted` and your `GROQ_API_KEY`. It never needs
   `DATABASE_URL`.

4. **New orders every night.** Refunds must be asked for within 48 hours, so old orders make
   a poor demo. Give GitHub the `DATABASE_URL` from `.env.hosted`. It asks for the value, so
   that it does not stay in the terminal's history:

   ```bash
   gh secret set LIVE_DATABASE_URL
   ```

After 15 quiet minutes the app sleeps, and the next visitor waits one or two minutes. GitHub
stops nightly jobs after 60 days without changes to the repository, and sends an email first.

**Check:** the address that Render shows opens the chat page, and "Try the demo" answers.

## 19. Load store files with AWS

Optional. This creates the S3 → Lambda → Postgres part, and removes it again. You need an AWS
account on the **Free plan**. AWS says that most new customers need no card, but it may ask.
Never upgrade the plan, and do not use the root user for this.

Install [Terraform](https://developer.hashicorp.com/terraform/install) and the
[AWS command line](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html),
and sign in. AWS picks the region of a free account from your address. If it is not Sydney
(`ap-southeast-2`), add `region = "..."` to the file below.

1. **Your email**, for the alerts:

   ```bash
   cd infra
   echo 'email = "you@example.com"' > terraform.tfvars   # Git ignores this file
   terraform init
   ```

2. **The budget alert first**, then the place for the program:

   ```bash
   terraform apply -target=aws_budgets_budget.one_dollar
   terraform apply -target=aws_ecr_repository.loader
   ```

3. **The program.** Build it and push it:

   ```bash
   REPOSITORY=$(terraform output -raw repository)
   aws ecr get-login-password | docker login --username AWS --password-stdin "${REPOSITORY%%/*}"
   docker build -f Dockerfile --provenance=false -t "$REPOSITORY:1" ..
   docker push "$REPOSITORY:1"
   ```

4. **The database address.** This reads it from `.env.hosted`, so it does not stay in the
   terminal's history:

   ```bash
   aws ssm put-parameter --name /groceryassist/database-url --type SecureString \
     --value "$(grep '^DATABASE_URL=' ../.env.hosted | cut -d= -f2-)"
   ```

5. **Everything else.** Confirm the email that AWS sends you afterwards:

   ```bash
   terraform apply
   ```

Now load a file. This replaces the store of the live demo with new made-up orders:

```bash
cd ..
uv run python -m data_pipeline.generate --as-of "$(date +%F)" --out data/raw
python3 -m zipfile -c store.zip data/raw/*.csv
aws s3 cp store.zip "s3://$(terraform -chdir=infra output -raw bucket)/"
aws logs tail /aws/lambda/groceryassist-loader --follow
```

**Check:** the log ends with `step finished`.

**When you are done**, remove everything:

```bash
aws ssm delete-parameter --name /groceryassist/database-url
terraform -chdir=infra destroy
```

Without an account you can still check the code. The tests use a made-up AWS:

```bash
terraform -chdir=infra init -backend=false
terraform -chdir=infra test
```
