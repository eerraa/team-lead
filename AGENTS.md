# Working in this repository

Reader: an agent changing Team Lead itself. To install it, read [INSTALL-AGENT.md](INSTALL-AGENT.md). To use it, read [SKILL.md](skills/team-lead/SKILL.md).

Team Lead is one skill for Claude Code, Codex, Antigravity and Pi: Markdown instructions plus Python scripts that select participants from a personal roster. The scripts support Python 3.9 or later and use only the standard library.

## Where things are

Each fact has one owner. Update the owner in the same change as the code, and link to it from elsewhere.

| Path | Reader | Owns |
| --- | --- | --- |
| `README.md`, `README.ko.md` | people | what it does, how to start, links |
| `INSTALL.md`, `INSTALL.ko.md` | people | installing by hand, first roster, update, removal |
| `INSTALL-AGENT.md` | installing agent | the install and update procedure |
| `skills/team-lead/` | agent using the skill | everything that is installed; `SKILL.md` is its entry |
| `docs/design.ko.md` | maintainer | behavior and reasons |
| `docs/release.ko.md` | maintainer | install locations on the owner's PC, release and rollback |
| `docs/history.ko.md` | maintainer | what changed per version, evidence, what is unverified |
| `tests/` | maintainer | regression tests; they call no model |

## Rules

- Edit `skills/team-lead/` here, never an installed copy. On the owner's PC the installed locations link to this folder, so an edit is live for running sessions at once. Make large changes in a separate worktree.
- Fetch before you start. The local clone can be behind the published version.
- The version is only in `SKILL.md`. Raise it whenever the installed content changes, and add a section to `docs/history.ko.md`.
- Unknown roster fields stay errors. Ignoring one could drop a rule that restricts accounts or models.
- Update every installed location before the roster uses a new field.
- Keep model, account and personal names out of `skills/` and `docs/design.ko.md`. A test checks model names.
- Never touch the owner's roster or cooldown files in tests. Use a temporary roster.
- In the skill, keep only sentences that change what an agent does.
- Keep the English and Korean versions of a page in step.
- Commit, push and release only when the owner asks.

## Check

```text
python -B -m unittest discover -s tests
```

Each test file also runs on its own, so they can run in parallel with `-p <file name>`. Then follow [the release procedure](docs/release.ko.md) if the owner asked for a release.
