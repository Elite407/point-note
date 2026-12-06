## Summary
<!-- Briefly describe what this PR implements or fixes. -->

## Linked Issue & Dependencies
Closes #
<!-- Depends on: # (if any) -->

## Pipeline & Architecture Checklist
- [ ] Follows the decoupled 5-stage pipeline in `CORE_PIPELINE.md` (no one-shot collapse)
- [ ] All Gemini calls route through `LLMGateway` and respect `QuotaGuard` / BYOK rules
- [ ] No secrets, `.env`, `backend/data/`, or unencrypted BYOK keys included
- [ ] Unit / API tests added or updated

## Verification & Review Gate
- [ ] Local checks passed (`pytest` + `ruff check` / `npm run build`)
- [ ] CI checks green (`backend-ci`, `secret-scan`, `frontend-ci`)
- [ ] Reviewed by **GitHub Copilot Code Review** (all review comments resolved)
