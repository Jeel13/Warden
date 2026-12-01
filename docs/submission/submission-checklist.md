# Submission checklist

Status as of the release-readiness review. Nothing has been published, deployed, recorded or submitted.

## Requirements
| Requirement | Status | Evidence or action |
|---|---|---|
| Public GitHub repository | **Owner action** | Commit the release (see the suggested commits in `docs/kiro-usage.md`), push to GitHub and make it public. Repository URL: `<REPOSITORY_URL>` |
| Open-source license | Done in the working tree | `LICENSE` (Apache License 2.0, canonical text, SHA-256 `cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30`), `NOTICE`, `"license": "Apache-2.0"` in both `package.json` files. It is published once committed and pushed. Confirm the copyright line in `NOTICE` ("Copyright 2026 Jeel13"). |
| Root `.kiro` directory | Done in the working tree | 4 steering documents and 9 specifications × 3 files (31 files), none ignored (`git add --dry-run .kiro`). It is tracked once committed. |
| Functional application or test-build access | Ready for local evaluation; **no hosted access** | Judges run `demo/setup-env.sh`, `demo/stack.sh up` and `demo/stack.sh demo` (README Quick start), verified from a clean copy of the release files. If the rules require a hosted instance, that is a blocker: public deployment needs a separate security assessment and has not been done. |
| Public YouTube video under three minutes | **Owner action** | Record from `docs/submission/demo-script.md` (2:55 plan; keep the final cut under 3:00), upload it as public and check its length. Video URL: `<VIDEO_URL>` |
| Project description | Done | `docs/submission/project-description.md` (inspiration, what it does, how it was built, challenges, accomplishments, lessons, what's next) |
| Category selection | **Owner action** | The categories are not known here. Choose one in the submission form: `<CATEGORY>`. Warden fits security, developer tools and AI-agent infrastructure themes. |
| Kiro usage write-up | Done | `docs/kiro-usage.md`: overview, all nine specifications, defects found, actual results |
| Testing instructions | Done | README "Testing", `docs/configuration.md`, `docs/demo-guide.md` |

## Verified in the repository (release-readiness review)
- [x] All specification tasks complete (`.kiro/specs/01` to `09`).
- [x] Clean-copy installation using only the files Git will track: `demo/setup-env.sh`, `demo/stack.sh up`, guided demo 13/13, production frontend tests 47/47.
- [x] Backend, MerchantHub, frontend and browser checks passing (counts in `docs/kiro-usage.md`, release-readiness review).
- [x] Live LLM tool-calling runs with a local model, with transcripts recorded.
- [x] No secrets in tracked or untracked files, Git history or documentation.

## Owner actions
- [ ] Confirm the copyright holder in `NOTICE`.
- [ ] Commit and push, then make the repository public.
- [ ] Verify the competition rules: deadline, video length, required fields, category list, and whether local evaluation is acceptable.
- [ ] Record and upload the video (public, under 3:00) and add `<VIDEO_URL>`.
- [ ] Add a security contact to `SECURITY.md`.
- [ ] Fill in the submission form (description, highlights, category, repository URL, video URL).
- [ ] Optionally delete the ignored local `.env.pre-spec02`: it holds the current PostgreSQL superuser password. Delete it or keep it private; it is not tracked.
- [ ] Optionally delete the `/tmp/warden-browser-shots*` screenshots: they show agent tokens of isolated environments that have since been destroyed, so those tokens are invalid.
