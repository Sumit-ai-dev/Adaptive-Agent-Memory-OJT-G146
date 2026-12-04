# Contributing

Thanks for considering a contribution to **AEMA (Adaptive Experience Memory Agent)**!

## Getting Set Up

```bash
git clone https://github.com/Sumit-ai-dev/Adaptive-Agent-Memory-OJT-G146.git
cd Adaptive-Agent-Memory-OJT-G146

# Frontend
cd frontend
npm ci
npm run dev

# Backend / Tests (in a separate terminal from repo root)
pip install -r backend/requirements.txt
pytest -q
```

## Before Opening a Pull Request

Run the local checks before pushing—they must pass with no errors:

```bash
# Backend / AEMA tests
pytest -q

# Frontend build check
cd frontend && npm run build
```

## Picking Up an Issue

- **Comment on the issue and wait to be assigned** before starting work so two people don't duplicate effort.
- Check for an existing open PR first.
- Keep at most **one** open PR on a `good first issue` at a time.
- Inactive assignments may be unassigned after 14 days.

## Pull Request Guidelines

- **Keep PRs focused:** One concern per PR reviews much faster than mixing unrelated changes.
- **Explain how you tested it:** List what you verified and how (e.g., *"Tested in Light and Dark themes at 1280px"* or *"Ran pytest -q and npm run build"*).
- **UI changes:** Verify both Light and Dark themes in a real browser, not just unit tests.

## Warnings & Important Rules

- Do **not** force-push to `main` or bypass CI checks.
- Do **not** manually edit auto-generated benchmark result files—use the benchmark runners in `benchmarks/` instead.
- All participation is governed by our [Code of Conduct](CODE_OF_CONDUCT.md).
