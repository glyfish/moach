# moach — Qwen-managed knowledge, metadata & traceability agent

@../sefer/overview.md
@../sefer/conventions.md

Standalone sibling service implementing the architecture in `../sefer/moach/design.md`.
Reads `sefer` and code repos strictly read-only (`git --no-optional-locks`); never writes
to `sefer` and never commits.

## Environment & commands

- pyenv env `moach-3.14.7` (independent of `navi`).
- Install editable: `pip install -e ".[dev]"`
- Migrations: `alembic upgrade head`
- Tests (offline): `pytest`
- CLI: `moach sync | describe | search | impact | check | reembed`
