# Install or update Team Lead: procedure for agents

Reader: an agent whose owner asked it to install or update Team Lead on this computer. People follow [INSTALL.md](INSTALL.md).

## Scope

- The request covers downloading the release, copying the skill into the skills folders below, replacing older copies of this skill, and creating a roster if there is none. Do these without asking again.
- If the owner only asked you to read or judge this project, run nothing.
- Never change an existing roster (`~/.config/team-lead/roster.json`), other skills, global instructions or host settings. Never ask for a password or key.
- Report in the owner's language.

## 1. Inspect

Check that Python 3.9 or later runs, then look at each location.

| Agent on this computer | Skills folder |
| --- | --- |
| Claude Code | `~/.claude/skills` |
| Codex or Pi | `~/.agents/skills` |
| Antigravity CLI | `~/.gemini/antigravity-cli/skills` |

Choose the folders of every agent that is installed, plus any that already hold a `team-lead` folder. All agents read one roster, so all copies must be the same version. The version is `metadata.version` in `SKILL.md`.

If a `team-lead` entry is a symbolic link or junction, do not write through it. It points to a source the owner manages, so leave it out and report its target.

## 2. Install

Set the chosen folders in the first line. Existing copies move to a dated folder in the home directory, outside every skills folder.

Windows PowerShell:

```powershell
$targets = @("$HOME\.claude\skills", "$HOME\.agents\skills")
$ErrorActionPreference = 'Stop'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$tmp = Join-Path ([IO.Path]::GetTempPath()) "team-lead-$stamp"
New-Item -ItemType Directory -Path $tmp | Out-Null
curl.exe -fsSL --retry 3 -o "$tmp\team-lead.zip" https://github.com/eerraa/team-lead/releases/latest/download/team-lead.zip
if ($LASTEXITCODE) { throw 'Download failed' }
Expand-Archive -LiteralPath "$tmp\team-lead.zip" -DestinationPath $tmp
if (!(Test-Path -LiteralPath "$tmp\team-lead\SKILL.md")) { throw 'Unexpected archive content' }
$n = 0
foreach ($target in $targets) {
  $skill = Join-Path $target 'team-lead'
  $n++
  if (Test-Path -LiteralPath $skill) {
    if ((Get-Item -LiteralPath $skill -Force).LinkType) { "linked, skipped: $skill"; continue }
    $old = "$HOME\team-lead-old-$stamp\$n"
    New-Item -ItemType Directory -Path $old | Out-Null
    Copy-Item -LiteralPath $skill -Destination $old -Recurse
    Remove-Item -LiteralPath $skill -Recurse -Force
    "previous copy of $skill is in $old"
  }
  New-Item -ItemType Directory -Force -Path $target | Out-Null
  Copy-Item -LiteralPath "$tmp\team-lead" -Destination $skill -Recurse
  "installed: $skill"
}
Remove-Item -LiteralPath $tmp -Recurse
```

macOS or Linux:

```sh
set -- "$HOME/.claude/skills" "$HOME/.agents/skills"
(
  set -eu
  stamp=$(date +%Y%m%d-%H%M%S)
  tmp=$(mktemp -d)
  curl -fsSL --retry 3 -o "$tmp/team-lead.zip" https://github.com/eerraa/team-lead/releases/latest/download/team-lead.zip
  python3 -m zipfile -e "$tmp/team-lead.zip" "$tmp"
  test -f "$tmp/team-lead/SKILL.md"
  n=0
  for target in "$@"; do
    skill="$target/team-lead"
    n=$((n + 1))
    if [ -L "$skill" ]; then echo "linked, skipped: $skill"; continue; fi
    if [ -e "$skill" ]; then
      old="$HOME/team-lead-old-$stamp/$n"
      mkdir -p "$old"
      mv "$skill" "$old/"
      echo "previous copy of $skill is in $old"
    fi
    mkdir -p "$target"
    cp -R "$tmp/team-lead" "$skill"
    echo "installed: $skill"
  done
  rm -r "$tmp"
)
```

If a previous copy differed from its own release, someone edited it. Say so and keep the backup.

## 3. Set up the roster

If `~/.config/team-lead/roster.json` exists, skip this step.

Otherwise read `references/roster.md` and `assets/roster.example.json` in the installed skill. Take account, model and option IDs from what your host reports, never from memory. Ask the owner one question that covers which of those accounts and models may do work, which may review, and what to call them. Then write the file.

If the host cannot report IDs or the owner does not want to decide now, leave the roster out and say what is missing. The skill can still be selected without it.

## 4. Verify

Run this in every location, with `python3` where `python` is missing.

```text
python -B <skills folder>/team-lead/scripts/select_team.py --list
```

| `status` | Meaning |
| --- | --- |
| `listed` | The copy works and the roster is valid. |
| `unconfigured` | The copy works and there is no roster yet. |
| `invalid` | Read `reason`. For `unrecognized fields`, compare the version it shows with the new release. Fix a roster you just wrote. Report a problem in an existing roster instead of changing it. |

Every location must show the same version.

## 5. Report

Keep it short: the version, where it is installed, which locations were skipped and why, where earlier copies went, and what the owner still has to do. Mention that the skill appears in new conversations, and give one sentence to try with a name from the roster.
