# shaj-actions-guard

Pauses CI in the private SHAJ repos when GitHub Actions minutes pass a threshold.
This repo is public on purpose: public repos use no Actions minutes, so the guard is free.

| Level | Usage of monthly pool | Effect |
|---|---|---|
| ok | below 60% | everything runs |
| soft | 60% or more | repo variable `CI_PAUSED=true`: non-essential workflows skip |
| hard | 90% or more | also `CI_HARD_PAUSED=true`: the backend deploy gate skips too |

Flags clear themselves on the 1st of the month (usage is read for the current month).
When the level goes up, the guard run fails on purpose so GitHub emails you.

## Setup
1. Secret `GH_GUARD_TOKEN` in this repo: Settings > Secrets and variables > Actions.
   Fine-grained token with Variables (read/write) and Actions (read) on the private repos,
   plus account permission Plan (read). If billing returns 403, use a classic token with `repo` and `user`.
2. Edit `config.json` (owner, pool size, thresholds, repo list).
3. Run the workflow once manually with **dry run on**. Compare the usage it prints with
   Settings > Billing > Usage. Only then rely on the schedule.

## In a workflow
```yaml
jobs:
  my-job:
    if: vars.CI_PAUSED != 'true'        # non-essential
    # or: vars.CI_HARD_PAUSED != 'true' # deploy gate and backups: pause last
```
A skipped job costs 0 minutes. If the variable does not exist, the job runs normally.

## Limits
- Billing numbers can lag behind real usage; thresholds leave a margin.
- If the usage endpoint changes, the guard fails with exit code 2 (email) instead of guessing.
