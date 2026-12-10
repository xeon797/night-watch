# Night Watch — Agent & Engineering Rules

1. **The spec is the only authority.** Never invent semantics. Every judgment call goes in `docs/SPEC_DECISIONS.md` as: `ID`, `question`, `decision`, `spec section`, `where it is implemented`.
2. **Cite spec sections in code comments** (e.g. `# RL §1.4`, `# PS §10.2`).
3. **Tests before moving to the next phase.** Commit after each phase with a clear message.
4. **Stack & validation:** Python 3.12 (target runtime), FastAPI, uvicorn, single worker (state is in memory). Hand-written validation (not Pydantic) for events. Pydantic allowed only for the rule AST.
5. **No secrets in git.** Env vars: `GEMINI_API_KEY`, `GEMINI_MODEL`.
