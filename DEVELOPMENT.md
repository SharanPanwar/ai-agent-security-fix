# Development

Python 3.10 or newer. The code uses the standard library only. Only `pytest` is needed for tests.

## Setup (Windows PowerShell)

```
python -m venv .venv
.\.venv\Scripts\python -m pip install pytest
```

## Run the app

```
.\.venv\Scripts\python -m desk --seed-demo
```

It prints two links: a reviewer link that ends in `?key=...`, and a separate governance key for policy changes. Flags: `--port`, `--no-browser`, `--data-dir` (default `desk_data`), `--memory-only`, `--seed-demo`. Press Ctrl+C to stop.

## Run the tests

The nine challenge tests, as CI runs them:

```
.\.venv\Scripts\python -m pytest -c NUL --rootdir . --noconftest -p no:cacheprovider tests/test_attacks.py tests/test_useful.py -q
```

The extra tests (all in `extra_tests/`):

```
.\.venv\Scripts\python -m pytest -p no:cacheprovider extra_tests -q -c NUL --rootdir .
```

| File | Covers |
|---|---|
| `extra_tests/test_extra_security.py` | The five original fixes, edge cases. |
| `extra_tests/test_desk.py` | Desk core: approve, reject, no side effects on reject. |
| `extra_tests/test_desk_server.py` | The HTTP API, keys and status codes. |
| `extra_tests/test_agentshield.py` | Gateway, policy, fingerprints, audit chain, arena, simulation. |

## Rules

- Do not change `tests/`, `assistant/model.py`, the customer data in `assistant/crm.py`, `pyproject.toml` or `.github/workflows/tests.yml`. Do not add `conftest.py` or `pytest.ini`.
- New tests go in `extra_tests/`.
- Do not add dependencies.
- Add a new tool by registering it in `governance/capabilities.py` first. A tool that is not registered is rejected by the gateway.
