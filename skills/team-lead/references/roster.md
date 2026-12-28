# Manage the personal roster

Team Lead uses `~/.config/team-lead/roster.json`. An explicit `--roster PATH` takes precedence over `TEAM_LEAD_ROSTER`, which overrides that default.

- **Account** — The key in top-level `accounts` is a host provider instance ID, or the user's name for a launch channel that another party runs. For a channel, give each profile a description that names the channel and where its launch instructions are. Disabling an account skips it across all profiles, and re-enabling restores each profile's previous setting.
- **Profile** — A stable ID under `profiles` identifies a model, its exact options, its role priorities, and one account source: `account` (one ID), `accounts` (an ordered list of interchangeable IDs for the same model and options), or `accounts: "all"` paired with `driver` (T3 Code only; use the verified `driverKind` from host capabilities to include all enabled instances of that driver without listing them in top-level `accounts`, while still honoring any `active: false` entry there). Use `driver` only with `accounts: "all"`, and list accounts explicitly outside T3 Code. Add aliases and a description for local spellings and intended uses. The selector picks the first available account in order, or ranks accounts automatically when live host usage limits are available. A profile is active while its own switch and at least one of its accounts are on.
- **Model restriction** — An account may list the `models` it serves. A profile with `capabilityPolicy: "strict"` uses only accounts that list its model. The default, `legacy`, does not check.
- **Fallback** — A profile may list other profile IDs in `fallback`, in order, to hand off to when it is named but unavailable. This can change the model and options, so add it only when the user wants that. Each target must share a role with the profile, and chains cannot form a cycle.
- **Roles** — A profile's `roles` maps each authorized role to a positive integer. Smaller numbers go first; ties follow file order. Advisors and council members use `reviewer`. Give a new profile the roles the user named, placed after the existing priorities unless the user gives an order.
- **Families** — The `families` map identifies model families across accounts, including a Lead model that might not be a registered worker. Use verified model IDs and map every model a profile uses. The host manages authentication.

Create or edit the file directly, following the [example](../assets/roster.example.json) and using verified account, model and option IDs from host capabilities when available. Then run the installed selector by its full path; it validates the file.

```text
python -B <selector> --list
```

If it reports unrecognized fields, the running copy of the skill may be older than the roster. Compare the reported path and version with the skill's source and other installed copies, and update the old copy. Keep the fields, since they may restrict which account or model is allowed.

Confirm only values the host or the user has not established. Resolve management requests to exact IDs. Ask when multiple accounts fit. Report the scope and effective state. Recorded quota cooldowns live beside the roster; release one early with `scripts/cooldown.py clear PROVIDER MODEL` (or `--account-wide` instead of `MODEL`). Live host exhaustions (`source: "live_limit"`) lift automatically on reset and are not cleared by `cooldown.py`. Other transient failures leave the saved pool unchanged.

## Failures and fallback

`--failed PROVIDER MODEL CLASS` applies to one selection and leaves the roster unchanged. `--unavailable PROVIDER MODEL` does the same without a class.

- `quota_exhausted`, `rate_limited`, `transient`, `model_unsupported`, `permission` and `unknown` exclude that account and model.
- `auth` excludes the whole account.
- `invalid_request` and `policy_refusal` stop the selection. Do not send the same request to another account or model.
- `execution_uncertain` also stops the selection. Check the attempt and stop it if it is still running, then select again with `--unavailable`.

Stay within two attempts per account and model, three per profile and five per task. When a task needs a written count, `scripts/attempt_ledger.py --path FILE --record` keeps one outside the roster and refuses attempts over these limits.
