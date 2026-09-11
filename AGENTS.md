# Repository instructions

## Project documentation

- Treat `README.md` as part of every user-facing change.
- Update `README.md` whenever a change affects setup, dependencies, environment variables, commands, directory layout, architecture, deployment, supported inputs, or implemented feature status.
- If a code-only change does not affect documented behavior, explicitly verify that the README remains accurate; do not edit it just to create churn.
- Keep commands in the README runnable from the repository root and verify them against `main.py` before finishing.
- Clearly distinguish implemented features from placeholders. Do not describe hardware protocol integration or reranker activation as complete until their real configuration exists.
- Keep `docs/architecture.md`, `.env.example`, deployment templates, and the README consistent when their shared concepts change.

## Project conventions

- `main.py` is the only application entry point.
- All Python application code belongs under `app/`; do not recreate a top-level `src/`, `asr/`, or `listening_agent/` package.
- `pyproject.toml` is the dependency source of truth. Keep `requirements.txt` synchronized while it remains in the repository.
- Local model files are external assets. Never download, overwrite, or modify configured FunASR, embedding, reranker, or LLM model files unless explicitly requested.

## Verification

- Run `uv run --locked python -m unittest discover -s tests -v` after Python changes.
- Run `uv run --locked python main.py --help` after CLI or entry-point changes.
