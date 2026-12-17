# Manage the personal roster

Team Lead uses `~/.config/team-lead/roster.json`. An explicit `--roster PATH` takes precedence over `TEAM_LEAD_ROSTER`, which overrides that default.

- **Account** — The key in `accounts` is a host provider instance ID, or the user's name for a launch channel that another party runs. For a channel, give each profile a description that names the channel and where its launch instructions are. Disabling an account skips it across all profiles, and re-enabling restores each profile's previous setting.
- **Profile** — A stable ID under `profiles` identifies a model, its exact options, its role priorities, and either `account` (one account) or `accounts` (an ordered list of interchangeable accounts for the same model and options). Add aliases and a description for local spellings and intended uses. The selector picks the first available account; a profile is active while its own switch and at least one of its accounts are on.
- **Roles** — A profile's `roles` maps each authorized role to a positive integer. Smaller numbers go first; ties follow file order. Advisors and council members use `reviewer`. Give a new profile the roles the user named, placed after the existing priorities unless the user gives an order.
- **Families** — The `families` map identifies model families across accounts, including a Lead model that might not be a registered worker. Use verified model IDs and map every model a profile uses. The host manages authentication.

Create or edit the file directly, following the [example](../assets/roster.example.json) and using verified account, model and option IDs from host capabilities when available. Then run the installed selector by its full path; it validates the file.

```text
python -B <selector> --list
```

Confirm only values the host or the user has not established. Resolve management requests to exact IDs. Ask when multiple accounts fit. Report the scope and effective state. Quota cooldowns live beside the roster; release one early with `scripts/cooldown.py clear PROVIDER MODEL` (or `--account-wide` instead of `MODEL`). Other transient failures leave the saved pool unchanged.
