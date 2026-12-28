**English** | [한국어](INSTALL.ko.md)

# Install Team Lead

You need Python 3.9 or later. You can also [let an agent do this](README.md#let-an-agent-install-it).

## 1. Download

Download [team-lead.zip](https://github.com/eerraa/team-lead/releases/latest/download/team-lead.zip).

## 2. Copy it to your agents

Extract the ZIP into the skills folder of **every** agent you use. Create the folder if it does not exist.

| Agent | Skills folder |
| --- | --- |
| Claude Code | `~/.claude/skills` |
| Codex and Pi | `~/.agents/skills` |
| Antigravity CLI | `~/.gemini/antigravity-cli/skills` |

`~` is your home folder, `C:\Users\<you>` on Windows. For example, for Claude Code:

```powershell
# Windows
Expand-Archive "$HOME\Downloads\team-lead.zip" "$HOME\.claude\skills"
```

```sh
# macOS or Linux
mkdir -p ~/.claude/skills && unzip ~/Downloads/team-lead.zip -d ~/.claude/skills
```

**Check:** the folder now has `team-lead/SKILL.md`, for example `~/.claude/skills/team-lead/SKILL.md`.

## 3. Write your roster

The roster is the list of agents the lead may call. Create `~/.config/team-lead/roster.json` with this content and replace the capitalized values.

```json
{
  "version": 1,
  "accounts": {
    "ACCOUNT-A": {},
    "ACCOUNT-B": {}
  },
  "families": {
    "family-a": ["MODEL-A"],
    "family-b": ["MODEL-B"]
  },
  "profiles": {
    "a-work": {
      "account": "ACCOUNT-A",
      "model": "MODEL-A",
      "options": {},
      "roles": { "worker": 1 },
      "aliases": ["builder"]
    },
    "b-review": {
      "account": "ACCOUNT-B",
      "model": "MODEL-B",
      "options": {},
      "roles": { "reviewer": 1 },
      "aliases": ["critic"]
    }
  }
}
```

| Part | What to write |
| --- | --- |
| `accounts` | The IDs your host uses for its providers. In T3 Code these are provider instance IDs. `"active": false` turns an account off everywhere. |
| `families` | Which models belong together, so a review can come from a different family than the writer. List every model you use. |
| `profiles` | The agents you can call: an account, a model, its options and the names you want to say (`aliases`). |
| `roles` | What a profile may do: `worker`, `reviewer` or `research`. Lower numbers are chosen first. A council needs two reviewers. |

If you do not know the IDs, ask your agent: "Set up my Team Lead roster." It can also change the roster later. The [example](skills/team-lead/assets/roster.example.json) shows account pools, model restrictions and fallbacks, and the [roster rules](skills/team-lead/references/roster.md) explain them.

## 4. Check

Run this for each folder from step 2.

```sh
python -B ~/.claude/skills/team-lead/scripts/select_team.py --list
```

**Check:** the output starts with `"status": "listed"` and shows your profiles. If it is `"invalid"`, `reason` names the entry to fix.

Start a new conversation in your agent and say "Ask critic what is wrong with this plan", using one of your own names.

## Update

Replace the `team-lead` folder in **every** skills folder with the new release. Delete the old folder first so no old files remain. Your roster is stored elsewhere and stays as it is.

All agents read the same roster, so an old copy left in one place stops with `unrecognized fields` as soon as the roster uses something newer. The message shows which copy ran and its version.

## Remove

Delete the `team-lead` folder from each skills folder. Delete `~/.config/team-lead` too if you no longer need the roster.

## With T3 Code

T3 Code is optional. When it is present, Team Lead can also do the following.

- **Spread work across accounts.** Accounts in one profile are ranked by their remaining limits, and used-up accounts are skipped until they reset.
- **Follow your T3 Code accounts.** A profile with `"accounts": "all"` and a `"driver"` uses every enabled account of that driver.

Without T3 Code, accounts are used in the order you wrote them. Set `TEAM_LEAD_LIVE_LIMITS=0` to turn off the limit check.
