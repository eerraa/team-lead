**English** | [한국어](README.ko.md)

# Team Lead

**A skill that turns the coding agent you are talking to into a lead.** It asks another agent for advice, convenes a council, or splits a goal across a team, and answers to you for the result. It works with Claude Code, Codex, Antigravity and Pi.

**[Let an agent install it](#let-an-agent-install-it)** · [Install it yourself](INSTALL.md) · [Latest release](https://github.com/eerraa/team-lead/releases/latest)

## What you can ask for

| You say | What the lead does |
| --- | --- |
| "Ask NAME to find the holes in this design." | Sends that reviewer the question and the evidence, then tells you what the advice changed. |
| "Settle the design with the council." | Asks two reviewers for independent opinions and reports the decision, the reasons and any disagreement. |
| "Split this across the team and finish it." | Gives each part one owner, runs the parts at the same time, merges the results and checks them. |
| "Have NAME do it at high effort." | Starts the agent you named. The effort applies to that run only. |
| "Turn that reviewer off for this month." | Updates your roster. |

NAME is any name you choose. Small tasks still run directly, without the skill.

## What stays in your hands

- **You decide who can be called.** One file on your computer, the roster, lists the accounts, models and names the lead may use. All your agents read the same one.
- **A name you give is binding.** If that agent is unavailable, the lead tells you why. It uses another only with your permission or a substitute you set in the roster.
- **Reviews stay independent.** A reviewer from a different model family than the writer is preferred, and required when you ask for an independent review.
- **It stops instead of looping.** When a review still blocks after a fix, you hear what remains and what fixing it would cost.
- **No credentials are stored.** Each agent keeps its own sign-in.

## Get started

You need Python 3.9 or later and at least one of the four agents. The skill is free. Agents run on the plans and limits of the accounts you already use.

### Let an agent install it

Paste this into an agent that can run commands on your computer.

```prompt
https://raw.githubusercontent.com/eerraa/team-lead/main/INSTALL-AGENT.md
Read the page above and follow it to install Team Lead for the agents on this computer.
When you are done, tell me only what I have to do myself.
```

The same prompt updates an existing installation.

### Install it yourself

[Install Team Lead](INSTALL.md) takes four steps: download, copy, write your roster, check.

## Learn more

| Question | Page |
| --- | --- |
| How do I install, update or remove it by hand? | [Install Team Lead](INSTALL.md) |
| How do I set up accounts, models and names? | [Write your roster](INSTALL.md#3-write-your-roster) |
| Does it use my T3 Code accounts and limits? | [With T3 Code](INSTALL.md#with-t3-code) |
| Why does it work this way? | [Design](docs/design.ko.md) (Korean) |

**For agents:** [INSTALL-AGENT.md](INSTALL-AGENT.md) to install or update, [SKILL.md](skills/team-lead/SKILL.md) to use the skill, [AGENTS.md](AGENTS.md) to change this repository.

## Status

This is an early version. Advice, councils, team delivery and the stop rule have been used on real tasks with Claude Code as the lead inside T3 Code. New sessions of all four agents find the installed skill. Full tasks led by Codex, Pi or Antigravity have not been verified yet.

[MIT License](LICENSE)
