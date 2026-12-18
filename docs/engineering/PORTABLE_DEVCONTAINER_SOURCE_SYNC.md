# Preview a portable DevContainer source sync

Use the exact installed SHA from the target's trusted installed-source receipt,
not the current checkout's HEAD. Fetch without moving the working tree, then
check the incoming commit:

```bash
git fetch origin kaori/review/staging-uat
incoming=$(git rev-parse FETCH_HEAD)
bash scripts/devcontainer/source-sync-preflight.sh "$INSTALLED_SHA" "$incoming"
```

- **INSTALLED_SOURCE / ORDINARY_REFRESH:** Git and source compatibility checks passed.
  The normal editor startup and runtime checks still apply.
- **REVIEWED_TRANSITION:** The existing policy recognizes this exact transition.
  Use the native lifecycle and its private confirmation; it may rebuild the application images.
- **Abort:** Keep the current checkout. Do not reset volumes, bypass the guard,
  or treat a green application CI run as DevContainer transition approval.

The preflight does not modify Git refs, start equipment or containers, read
credentials, or migrate data. In particular, it does not intercept a raw
`git pull`. Use the exact checked SHA for any later fast-forward, rather than
re-fetching a potentially changed branch.

