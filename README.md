# moach

**moach** (מוח) is a local-Qwen-managed hybrid document, metadata, and traceability service
for `gly.fish`, designed to scale cleanly to enterprise BI and data-analysis pipelines.

Documentation:
- Design specification: [sefer/moach/design.md](../sefer/moach/design.md)
- Implementation plan: [sefer/moach/implementation-plan.md](../sefer/moach/implementation-plan.md)
- CLI reference: [sefer/moach/cli.md](../sefer/moach/cli.md)

## Quickstart (Slice 1)

```bash
# 1. Create the virtual environment and install moach
pyenv virtualenv 3.14.7 moach-3.14.7
pip install -e ".[dev]"

# 2. Configure environment
cp .env.example .env

# 3. Create Postgres 18 database with pgvector & pg_trgm
createdb moach_dev
psql -d moach_dev -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm;"
alembic upgrade head

# 4. Sync sefer + code repos and run checks
moach sync
moach describe
moach check
moach impact yada HEAD~3..HEAD
moach search "how does yada authenticate MCP requests"
```
