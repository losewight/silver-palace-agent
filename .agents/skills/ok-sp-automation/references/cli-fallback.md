# CLI 回退与脱离宿主启动参考（仅在 MCP 陈旧/受限时按需阅读）

当 `oksp_status()` 返回 `mcp_bridge.stale == true`、缺少 `mcp_bridge` 字段或 `ok_sp_version` 落后于 `D:\ok-sp\src\config.py` 时，先提醒用户一次重启 `ok-sp` MCP 服务，同时立即改用新鲜 `D:\ok-sp\python\python.exe` CLI：

## 1. 常用 CLI 命令（PowerShell 5.1 安全）

```powershell
$PY = 'D:\ok-sp\python\python.exe'
& $PY -X utf8 -m src.agent_bridge.runner status
& $PY -X utf8 -m src.agent_bridge.runner catalog
& $PY -X utf8 -m src.agent_bridge.runner config-get
# 使用 --json - stdin 或 --json-file 规避 PowerShell 5.1 引号剥离
'{"dungeon":"动机分析","rate":"双倍"}' | & $PY -X utf8 -m src.agent_bridge.runner config-set --task TrainingTask --json - --dry-run
& $PY -X utf8 -m src.agent_bridge.runner archive-pending --file <file_name> --confirmed
& $PY -X utf8 -m src.agent_bridge.runner wait-run --run-id <rid> --timeout 600
```

> 注：若 `catalog` / `config-get` 已新增 `--summary` / `--task` / `--no-estimate` 等精简参数，优先按 `--help` 选用。

## 2. 脱离宿主提权启动 `run-plan`（防 Job Object 回收）

严禁在 `run_command` 中裸调 `Start-Process -Verb RunAs` 启动 `pythonw.exe`——终端 Job Object 会在命令返回时回收子进程。

1. 先通过 `src.agent_bridge.runner.build_plan_file(...)` 生成计划 JSON 路径 `<plan_path>`。
2. 如 `game_windows[0].minimized` 或 `client_width == 0`，先在同一交互式会话脚本中执行 `win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)` 并等待 2s。
3. 使用临时提权交互式计划任务拉起 `pythonw.exe`，启动后立即注销任务：

```powershell
$realUser = (Get-CimInstance Win32_ComputerSystem).UserName
if (-not $realUser) { $realUser = $env:USERNAME }
$taskName = "OKSP_Run_$(Get-Random)"
$action = New-ScheduledTaskAction -Execute 'D:\ok-sp\python\pythonw.exe' `
  -Argument "D:\ok-sp\src\agent_bridge\runner.py run-plan --plan `"<plan_path>`" --mcp-port 8765" `
  -WorkingDirectory 'D:\ok-sp'
$principal = New-ScheduledTaskPrincipal -UserId $realUser -LogonType Interactive -RunLevel Highest
try {
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Start-Sleep -Seconds 2
} finally {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
}
```

4. 启动后立刻切回主 Skill 的 Step 4：用 `runner.py wait-run --run-id <rid> --timeout 600`（`WaitMsBeforeAsync=500, NotificationTimeoutSeconds=630`）事件等待完成，并及时清理 `$env:TEMP` 下临时启动脚本。
