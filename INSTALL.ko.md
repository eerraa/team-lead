[English](INSTALL.md) | **한국어**

# Team Lead 설치하기

Python 3.9 이상이 필요합니다. 직접 하는 대신 [에이전트에게 맡길 수도 있습니다](README.ko.md#에이전트에게-맡기기).

## 1. 내려받기

[team-lead.zip](https://github.com/eerraa/team-lead/releases/latest/download/team-lead.zip)을 내려받습니다.

## 2. 에이전트마다 복사하기

쓰는 에이전트 **모두**의 스킬 폴더에 ZIP을 풉니다. 폴더가 없으면 만듭니다.

| 에이전트 | 스킬 폴더 |
| --- | --- |
| Claude Code | `~/.claude/skills` |
| Codex, Pi | `~/.agents/skills` |
| Antigravity CLI | `~/.gemini/antigravity-cli/skills` |

`~`는 홈 폴더입니다. Windows에서는 `C:\Users\<사용자>`입니다. Claude Code라면 이렇게 합니다.

```powershell
# Windows
Expand-Archive "$HOME\Downloads\team-lead.zip" "$HOME\.claude\skills"
```

```sh
# macOS, Linux
mkdir -p ~/.claude/skills && unzip ~/Downloads/team-lead.zip -d ~/.claude/skills
```

**확인:** 스킬 폴더 안에 `team-lead/SKILL.md`가 있습니다. 예를 들면 `~/.claude/skills/team-lead/SKILL.md`입니다.

## 3. 로스터 쓰기

로스터는 리드가 부를 수 있는 에이전트의 목록입니다. `~/.config/team-lead/roster.json`을 아래 내용으로 만들고 대문자로 적힌 값을 바꿉니다.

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
      "aliases": ["일꾼"]
    },
    "b-review": {
      "account": "ACCOUNT-B",
      "model": "MODEL-B",
      "options": {},
      "roles": { "reviewer": 1 },
      "aliases": ["검토자"]
    }
  }
}
```

| 항목 | 적을 내용 |
| --- | --- |
| `accounts` | 호스트가 프로바이더에 쓰는 ID입니다. T3 Code에서는 프로바이더 인스턴스 ID입니다. `"active": false`를 적으면 어디서도 그 계정을 쓰지 않습니다. |
| `families` | 같은 계열의 모델을 묶습니다. 작성자와 다른 계열의 검토자를 고를 때 씁니다. 쓰는 모델을 모두 적습니다. |
| `profiles` | 부를 수 있는 에이전트입니다. 계정, 모델, 옵션, 부를 이름(`aliases`)을 적습니다. |
| `roles` | 맡길 수 있는 역할입니다. `worker`(작업), `reviewer`(검토), `research`(조사)가 있고 숫자가 작을수록 먼저 고릅니다. 위원회에는 검토자가 둘 필요합니다. |

ID를 모르면 에이전트에게 “Team Lead 로스터를 만들어 줘”라고 하세요. 나중에 고치는 일도 맡길 수 있습니다. 계정 묶음, 모델 제한, 대체 프로필은 [예시](skills/team-lead/assets/roster.example.json)와 [로스터 규칙](skills/team-lead/references/roster.md)(영문)에 있습니다.

## 4. 확인하기

2단계에서 쓴 폴더마다 실행합니다.

```sh
python -B ~/.claude/skills/team-lead/scripts/select_team.py --list
```

**확인:** 출력이 `"status": "listed"`로 시작하고 적어 둔 프로필이 보입니다. `"invalid"`라면 `reason`에 고칠 곳이 나옵니다.

에이전트에서 새 대화를 열고 “검토자에게 이 계획의 문제를 물어봐”처럼 직접 정한 이름으로 말해 보세요.

## 업데이트

스킬 폴더 **모두**에서 `team-lead` 폴더를 새 릴리스로 바꿉니다. 예전 파일이 남지 않도록 기존 폴더를 먼저 지웁니다. 로스터는 다른 곳에 있어 그대로 남습니다.

모든 에이전트가 같은 로스터를 읽습니다. 한 곳에 구버전이 남아 있으면 로스터에 새 항목을 쓰는 순간 `unrecognized fields` 오류로 멈춥니다. 어느 사본이 실행됐는지와 그 버전이 오류에 나옵니다.

## 지우기

스킬 폴더마다 `team-lead` 폴더를 지웁니다. 로스터도 필요 없으면 `~/.config/team-lead`를 지웁니다.

## T3 Code와 함께 쓰기

T3 Code는 없어도 됩니다. 있으면 다음 기능을 더 쓸 수 있습니다.

- **여러 계정에 나눠 쓰기:** 한 프로필의 계정들을 남은 한도에 따라 고르고, 다 쓴 계정은 초기화될 때까지 건너뜁니다.
- **T3 Code의 계정 따라가기:** 프로필에 `"accounts": "all"`과 `"driver"`를 적으면 그 드라이버의 켜진 계정을 모두 씁니다.

T3 Code가 없으면 적은 순서대로 계정을 씁니다. `TEAM_LEAD_LIVE_LIMITS=0`으로 한도 조회를 끌 수 있습니다.
