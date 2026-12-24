# CagentOS v2.1 · Research workbench

[简体中文](README.zh-CN.md) · [AI development entry](AGENTS.md) · [Contributing](CONTRIBUTING.md) · [Developer guide](docs/coengineering/README.md)

The two-member workbench connects a daily review, company and industry research, strategy experiments and portfolio decisions. The same synthetic market data can be replayed by two people. Their notes, positions, trial history and decisions are private. This release candidate is for local development and preflight checks. It does not place orders.

## First run

Use Git, macOS or Linux, and Python 3.11 or uv. Clone **`sit`** for v2.1 development. Create a task branch from it and select **`sit` as the PR base**. GitHub still defaults to the legacy `main` branch. The initial `release/v2.1` snapshot stays fixed.

```sh
git clone --branch sit https://github.com/Madao03/Cagent-OS.git cagent-v21
cd cagent-v21
git switch -c feature/str-001
sh dev/setup.sh
.venv/bin/python -IB scripts/dev.py demo --wait-days 3
.venv/bin/python -IB scripts/dev.py serve
```

Check that the checkout contains this v2.1 README before installing. First installation needs public packages or a populated package cache. The terminal prints a loopback address and local test codes. Use two separate browser sessions. Control+C stops the disposable instance. For persistent development use `scripts/dev.py init` and `scripts/dev.py serve --persist` with the same interpreter. No real accounts, credentials, network feeds or model access are needed. Market symbols are a small offline fixture on a clean install. External charts are opt-in.

## Which application is this?

| Path | Purpose |
| --- | --- |
| [v2.1 dual app](src/cagent_os/research/dual.py) | Local two-member workbench, served at /workbench. Use the development commands above. |
| [Main application](src/cagent_os/interfaces/http/app.py) | Historical agent, chat and knowledge services with separate configuration, identities and storage. |
| [Research lab](scripts/open_research_lab.command) and [validation demo](scripts/try_validation.command) | Historical demonstrations. They do not validate the dual account boundary. |

## Development references

[Product requirements](docs/coengineering/PRD.md) · [Architecture](docs/coengineering/ARCHITECTURE.md) · [Technical spec](docs/coengineering/SPEC.md) · [API](docs/coengineering/API.md) · [Module registry](dev/modules.toml) · [First task](docs/coengineering/STR-001.md) · [Roadmap](docs/coengineering/ROADMAP.md) · [Changelog](CHANGELOG.md) · [Preflight](docs/coengineering/OPERATIONS.md) · [License](LICENSE)

The `sit` branch is for code integration. It does not start a hosted service or share local databases. For existing clones, see the [switching instructions](docs/coengineering/README.md#已有克隆).
