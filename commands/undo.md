---
description: Take back the last thing an agent did to this project, files and git alike
argument-hint: "[number from homebound log]"
allowed-tools: Bash(homebound:*)
---

The user wants to undo what an agent did. homebound made a copy before each action.

1. Run `homebound log` and look at the last actions.
2. If the user gave a number (`$ARGUMENTS`), run `homebound undo` with it. If not, and it is clear that they mean the last action, run `homebound undo`. If it is not clear, ask which one.
3. Tell the user in one or two sentences what came back, and pass on every line that says "NOT put back".

Useful: `homebound show NUMBER` shows what an action changed, `--only PATH` limits an undo to a file or folder, `--just` takes back one action and keeps what came after it, and `homebound redo` takes back the undo.
