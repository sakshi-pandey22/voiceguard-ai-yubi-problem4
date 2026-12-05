# Publishing to GitHub (to be run by the candidate)

Nothing has been pushed. The repository URL below is **proposed**. It becomes real only after you complete step 1 and step 7 succeeds. Run these commands from the project root (the folder that contains `README.md`).

Proposed URL: `https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4`

## 0. Before you start: clean generated files
```bash
make clean           # removes .venv, caches, local DBs, results/run (keeps committed results/*.md)
```

## 1. Create the empty public repository
**Option A, in the browser:** https://github.com/new. Owner `sakshi-pandey22`, name `voiceguard-ai-yubi-problem4`, **Public**, and do **not** add a README, .gitignore or licence (the repo must be empty).

**Option B, with the GitHub CLI** (if installed and logged in with `gh auth login`):
```bash
gh repo create sakshi-pandey22/voiceguard-ai-yubi-problem4 --public \
  --description "VoiceGuard AI - AI Voice Agent Safety & Invariant Verification (VIT x Yubi, Problem 4)"
```

## 2. Initialise Git
```bash
git init
git branch -M main
git config user.name  "Sakshi Pandey"
git config user.email "<the email on your GitHub account>"
```

## 3. Add the files
```bash
git add .
git status            # check: no .venv/, no *.db, no results/run/
```

## 4. Create the initial commit
```bash
git commit -m "VoiceGuard AI: voice-agent safety and invariant verification framework (Problem 4)"
```

## 5. Connect the remote
```bash
git remote add origin https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4.git
git remote -v
```

## 6. Push
```bash
git push -u origin main
```
(If you are asked for a password, use a Personal Access Token, or run `gh auth login` first.)

## 7. Verify public accessibility (from a logged-out context)
```bash
curl -s -o /dev/null -w "%{http_code}\n" https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4
# expect 200. Also open the URL in a private/incognito window.
git ls-remote https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4.git
```

## 8. Check that the required files are present in the pushed tree
```bash
for f in README.md SUBMISSION.md Dockerfile requirements.txt Makefile src/main.py tests TECHNICAL_DEFENSE.md; do
  git ls-tree -r --name-only HEAD | grep -q "^$f" && echo "OK  $f" || echo "MISSING $f"
done
```
Optional, but recommended: do a clean-clone check.
```bash
cd /tmp && rm -rf vg-check && git clone https://github.com/sakshi-pandey22/voiceguard-ai-yubi-problem4.git vg-check \
  && cd vg-check && make run && make test
```

## 9. Get the exact commit SHA, then put it in SUBMISSION.md
A commit cannot contain its own hash, so do this in two steps:
```bash
git rev-parse HEAD            # full 40-char SHA of the code commit (call it CODE_SHA)
```
1. Edit `SUBMISSION.md`. Replace the `GitHub Repository Link` placeholder with the verified URL, and replace the `Target Commit Hash` placeholder with `CODE_SHA`.
2. Commit and push that one-line documentation change:
```bash
git add SUBMISSION.md
git commit -m "SUBMISSION.md: add repository URL and target commit hash"
git push
git rev-parse HEAD            # FINAL_SHA, the commit that evaluators will check out
```
3. Submit **FINAL_SHA** in the form. Its tree contains exactly the code of `CODE_SHA` plus the filled-in SUBMISSION.md, so the hash written inside SUBMISSION.md (`CODE_SHA`) is the parent commit of FINAL_SHA. If the form or coordinator wants the two to match exactly, submit `CODE_SHA` instead. Either way, you should be ready to explain this difference.

Before you submit, re-check `SUBMISSION.md` with: `python3 scripts/count_words.py SUBMISSION.md` (must be ≤ 800).

## 10. Freeze the submitted branch
Push nothing after the 5:00 PM IST cutoff. To make the freeze explicit:
```bash
git tag -a submission-problem4 -m "Frozen submission for VIT x Yubi Problem 4" FINAL_SHA
git push origin submission-problem4
```
On GitHub, open Settings → Branches → Add branch protection rule for `main`. Tick "Lock branch" (read-only), or at least block force-pushes and deletions. After this, `git log -1 --format=%H origin/main` must keep printing FINAL_SHA.
