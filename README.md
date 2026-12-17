# Team Lead

Team Lead is a skill that lets the agent you are talking to act as a lead. It can consult an advisor, convene a council, split a goal across a team, and manage the list of agents it may call. The current version is 0.0.9.

It is written for four hosts: Claude Code, Codex, Pi and Antigravity. All four read the same personal roster, so a name such as "the reviewer" means the same account, model and settings everywhere.

## What you can ask for

| Request | What the Lead does |
| --- | --- |
| "Ask NAME to find the holes in this design." | Finds the reviewer profile behind that name, sends it the question and evidence, and reports where the advice changed its recommendation. |
| "Settle the design with the council." | Asks two reviewers for independent opinions, then reports the decision, the reasons and any remaining disagreement. |
| "Split this across the team and finish it." | Divides the work so that each writable area has one owner, runs the parts concurrently, integrates the results and checks the real entry point. |
| "Have NAME do it at high effort." | Launches the named profile. A setting stated in the request applies to that launch only; the saved roster stays unchanged. |
| "Turn that reviewer off for this month." | Updates the roster. |

A routine task that one agent can do still runs directly, without the skill.

## Install

Copy `skills/team-lead/` into your host's skills folder, or unzip `team-lead.zip` there.

- Claude Code reads `~/.claude/skills/team-lead`.
- Codex and Pi read `~/.agents/skills/team-lead`.
- Antigravity reads the same folder when its global skills setting points to it.

Check your host's documentation if its skills folder differs. The scripts need Python 3 and use only the standard library.

## Set up your roster

The roster lives at `~/.config/team-lead/roster.json`. Start from [the example](skills/team-lead/assets/roster.example.json).

- **Accounts** are the provider instances your host can call. Turning one off skips that account everywhere—removing single-account profiles and falling through to the next active account on multi-account profiles.
- **Profiles** name an `account` (or an ordered `accounts` list of interchangeable accounts), a model, its options, the roles it may take (`worker`, `reviewer`, `research`) with a priority for each, and any aliases you want to use in conversation.
- **Cooldowns** are stored in a separate runtime file beside the roster (`<roster>.cooldowns.json`) via `scripts/cooldown.py`. When an account hits a quota limit, the selector skips it until reset and automatically returns to priority order once the cooldown expires.
- **Families** record which models belong to the same model family, so that a review can come from a different family than the writer.

The roster stores no credentials. Your host handles sign-in.

You can edit the file yourself or ask the Lead to do it. Either way the file is edited directly, as described in [roster management](skills/team-lead/references/roster.md). This command validates it and shows the effective state:

```text
python -B skills/team-lead/scripts/select_team.py --list
```

## How participants are chosen

The Lead does not pick models from memory. It runs `select_team.py`, which reads the roster and returns the exact account, model and options to launch.

- A name in your request is a constraint. If it matches more than one profile, the Lead asks. If the profile is unavailable, the Lead tells you why and substitutes only with your permission.
- For a review, the selector prefers a reviewer from a different family than the writers. When you ask for an independent review, that preference becomes a requirement, and a requirement that cannot be met is reported as open.
- When a review keeps blocking after a fix, the Lead stops and tells you what remains, when each case occurs and what its fix would cost.

Inside T3 Code the Lead delegates through T3's orchestration tools. In a standalone session it uses the host's own sub-agent mechanism.

## Status

Team Lead is at an early version. Advice, council, team delivery, named workers and the stop rule for repeated review have been exercised on real tasks with Claude Code as the Lead inside T3 Code. Fresh Codex and Pi sessions select the skill from plain requests. Full runs with Codex, Pi or Antigravity as the Lead have not been verified yet.

The design and the development notes are in Korean: [DESIGN.ko.md](DESIGN.ko.md) and [HANDOFF.ko.md](HANDOFF.ko.md).

## Tests

```text
python -B -m unittest discover -s tests
```

The tests call no model.

## License

[MIT](LICENSE)
