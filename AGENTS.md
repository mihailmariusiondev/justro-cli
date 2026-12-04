# JustRO CLI

- Read-only client for Romania's public court case records, calendars and official catalogue.
- `justro.py` contains the CLI, transport and cache. `justro_shape.py` defines the response schema. `tests/fixtures/` contains invented responses. `scripts/` holds release and verification tooling.
- Build with `uv build`. Set up with `uv sync --locked` and run the offline suite with `uv run --locked pytest`.
- Regenerate the README help with `uv run --locked python scripts/command-inventory.py` when CLI help changes.
- Never commit personal data. Keep user-specific settings in environment variables or a shell file under `$XDG_CONFIG_HOME/justro-cli/` (defaults to `~/.config/justro-cli/`).
