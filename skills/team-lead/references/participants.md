# Choose and dispatch

Run the installed `scripts/select_team.py` by its absolute path.

```text
python -B <selector> --role reviewer --name NAME
python -B <selector> --role council --count 2
python -B <selector> --role worker
```

For a named participant, pass the name from the user's request with the role the user gave it. For an unnamed assignment, choose a suitable result in the order returned. Worker and reviewer results are alternatives; a council result is the panel. Use `--list` when the available choices need more context.

**Independence.** Prefer a reviewer outside the actual writers' families for an unnamed review when available. When independence is required, use `--cross-family --writer-model MODEL` for the final review and repeat the writer flag for everyone who wrote part of the deliverable. The Lead counts when it writes part of the deliverable itself. Merging returned work, resolving conflicts and the small fixes that make the parts fit do not count. To reserve a named independent reviewer before writing, select with `--role worker --reserve-reviewer NAME` and pass any existing writer models. A strict requirement that cannot be met stays open; describe a same-family review accurately when the user allows it. An `excluded` list in the result names profiles that only the independence rule removed. Tell the user when a reviewer choice narrows the writers this way, since another reviewer could keep them available.

**If selection needs attention.** For `clarify`, use any qualifiers the user already supplied, then ask about the remaining choices. Fuzzy spelling is a suggestion to confirm. For `unavailable`, tell the user the reported cause. Select a substitute for a mandatory name only with user authorization. With no roster, unconstrained work can use permitted host defaults; if the user needs a specific account, verified independence or a personal roster, establish it before dispatch (see [roster management](roster.md)).

**Dispatch.** If the profile description names a separate launch channel, use its instructions with the selected model and options instead of dispatching to a host provider. Otherwise, when T3 orchestration tools are available, consult capabilities and use its dispatch rules with the exact selected account, model and options, including an empty options object. A setting the user states for this request, such as an effort level, replaces the matching option for that launch when the host accepts the value; the saved roster stays unchanged. In standalone sessions use the host's own delegation mechanism. A native model tier or same-account child establishes only the identity and settings the host can verify. If the required account cannot be reached, identify that constraint before choosing another route or participant.

Whenever you regain control while a participant is still running, check its state once if the host exposes it—one stuck in provider retries may never report back. Reconcile uncertain launches and stop a running attempt before replacing it, treating anything it left behind as an unsubmitted draft. For a confirmed quota limit or repeated rate-limit retries, run the installed `scripts/cooldown.py set PROVIDER MODEL` (or `--account-wide` instead of `MODEL` only when the provider confirms account-wide exhaustion), with `--until TIMESTAMP` or `--retry-after SECONDS` when supplied. For other repeated errors or long silence with no progress, treat the target as unavailable for this attempt only.

Reselect the same profile ID, carrying failed `(PROVIDER, MODEL)` pairs with `--unavailable` within the same attempt only. Pin required accounts with `--pin-account PROFILE_ID PROVIDER`. Use exact IDs with `--name` or `--reserve-reviewer`, retaining each filled council seat. If a profile has no remaining account, unnamed roles can select the next eligible profile; otherwise report `next_retry_at` when available.

To report why an attempt failed, pass `--failed PROVIDER MODEL CLASS` (see [failure classes](roster.md#failures-and-fallback)). When a named profile is unavailable and declares `fallback`, the selector returns the next usable profile in that chain. The result carries `fallback_from`, or `fallbacks` for council seats; tell the user that the model changed. A pinned account, a role mismatch and an independence conflict never trigger a fallback. Retry from one place only, so provider retries and your own do not multiply.
