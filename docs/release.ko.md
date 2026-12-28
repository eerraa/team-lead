# Team Lead 배포

독자: 이 저장소를 고치고 배포하는 에이전트. 다른 컴퓨터에 설치하는 절차는 [INSTALL-AGENT.md](../INSTALL-AGENT.md)에 있다.

## 원칙

- 원본은 이 저장소의 `skills/team-lead/` 하나다. 설치된 사본을 직접 고치지 않는다. 다른 설치 위치에 반영되지 않아 버전이 어긋난다.
- 모든 호스트가 `~/.config/team-lead/roster.json` 하나를 읽는다. 그래서 로스터에 새 필드를 쓰기 전에 모든 설치 위치를 먼저 갱신한다.
- 설치되는 내용이 바뀌면 `SKILL.md`의 버전을 올리고 [개발 기록](history.ko.md)에 절을 더한다.
- 원격에는 최신 커밋 하나와 최신 릴리스 하나만 둔다.
- 백업은 스킬 폴더 밖에 둔다. 안에 두면 스킬로 인식될 수 있다.

## 설치 위치

| 위치 | 읽는 호스트 | 이 PC의 방식 |
| --- | --- | --- |
| `~/.claude/skills/team-lead` | Claude Code | 원본으로 가는 정션 |
| `~/.agents/skills/team-lead` | Codex, Pi | 원본으로 가는 정션 |
| `~/.pi/agent/skills/team-lead` | Pi | `~/.agents` 쪽으로 가는 정션 |
| `~/.gemini/antigravity-cli/skills/team-lead` | Antigravity CLI | 원본으로 가는 정션 |

링크된 위치에는 커밋하지 않은 수정도 바로 적용된다. 실행 중인 세션이 있으면 큰 수정은 별도 워크트리에서 하고 검사를 통과한 뒤 가져온다.

## 갱신 절차

1. 원본을 고치고 버전을 올린 뒤 전체 검사를 돌린다.

   ```powershell
   python -B -m unittest discover -s tests
   ```

2. 배포 ZIP을 다시 만든다. `__pycache__`가 있으면 먼저 지운다.

   ```powershell
   Get-ChildItem skills/team-lead -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
   python -m zipfile -c team-lead.zip skills/team-lead
   ```

3. 링크된 위치는 원본을 고치면 함께 바뀐다. 사본이 있는 위치는 기존 폴더를 스킬 폴더 밖으로 옮긴 뒤 연결한다. Windows의 정션은 관리자 권한 없이 만들 수 있고, 이 PC의 다른 스킬도 정션을 쓴다.

   ```powershell
   New-Item -ItemType Junction -Path "$HOME/.claude/skills/team-lead" -Target (Resolve-Path skills/team-lead).Path
   ```

4. 모든 위치의 버전과 내용이 원본과 같은지, 실제 로스터를 읽는지 확인한다. 저장소 루트에서 실행한다. 위치마다 `same=True exit=0`이 나와야 한다.

   ```powershell
   function Get-SkillTree($root) {
     $base = (Resolve-Path $root).Path
     (Get-ChildItem "$base/" -Recurse -File | Where-Object FullName -NotMatch '__pycache__' | ForEach-Object {
       "$([IO.Path]::GetRelativePath($base, $_.FullName)) $((Get-FileHash $_.FullName).Hash)" } | Sort-Object) -join "`n"
   }
   $source = Get-SkillTree skills/team-lead
   foreach ($path in '.claude/skills', '.agents/skills', '.pi/agent/skills', '.gemini/antigravity-cli/skills') {
     $skill = "$HOME/$path/team-lead"
     if (-not (Test-Path $skill)) { "$skill missing"; continue }
     $version = (Select-String -Path "$skill/SKILL.md" -Pattern 'version: "(.+)"').Matches[0].Groups[1].Value
     python -B "$skill/scripts/select_team.py" --list | Out-Null
     "$skill version=$version same=$((Get-SkillTree $skill) -ceq $source) exit=$LASTEXITCODE"
   }
   ```

## 릴리스 절차

소유자가 요청했을 때만 한다. 원격의 이력을 덮어쓰므로 순서를 지킨다.

1. `git fetch`로 원격을 받고, 내 변경이 원격의 최신 내용을 모두 포함하는지 비교한다.
2. 갱신 절차의 검사, ZIP 생성, 설치 위치 확인을 마친다.
3. 원격의 기존 이력을 저장소 밖에 `git bundle`로 보관한다.
4. 부모 없는 커밋 하나로 만들고, 방금 받은 원격 커밋을 조건으로 걸어 푸시한다. 그사이 원격이 바뀌었으면 거부된다.

   ```powershell
   $previous = git rev-parse origin/main
   git add -A
   $commit = git commit-tree (git write-tree) -m "Team Lead X.Y.Z"
   git push --force-with-lease=main:$previous origin "${commit}:refs/heads/main"
   git reset $commit
   ```

5. `team-lead.zip`을 붙여 릴리스를 만들고, 로그인하지 않은 상태로 내려받아 로컬 ZIP과 해시를 비교한다.

   ```powershell
   gh release create vX.Y.Z team-lead.zip --target $commit --title "Team Lead X.Y.Z" --notes-file NOTES
   ```

6. 해시가 같으면 이전 릴리스와 태그를 지운다. 로컬 태그도 함께 지워진다. 다르면 지우지 않고 멈춘다.

   ```powershell
   gh release delete vOLD --cleanup-tag --yes
   ```

## fallback 확인

실제 쿼터를 쓰지 않고 `--failed`로 확인한다. 이 옵션은 로스터와 쿨다운 파일을 바꾸지 않는다.

```powershell
python -B skills/team-lead/scripts/select_team.py --role worker --name PROFILE --failed ACCOUNT MODEL quota_exhausted
```

`fallback`을 적은 프로필이면 다음 프로필과 `fallback_from`이 나온다. 쿨다운 기록까지 시험할 때는 `--roster`로 임시 로스터를 지정한다. 쿨다운 파일이 로스터 옆에 생기므로 개인 상태와 섞이지 않는다.

## 되돌리기

링크된 위치는 원본을 이전 커밋이나 백업으로 되돌리면 함께 돌아간다. 사본으로 돌릴 때는 `[IO.Directory]::Delete("<링크의 절대 경로>")`로 링크만 지우고 백업 폴더를 그 자리에 복사한다. 링크에 재귀 삭제를 쓰면 원본이 지워질 수 있다. 스킬을 되돌린 뒤에는 이전 버전이 지금 로스터의 필드를 아는지 `--list`로 확인한다.
