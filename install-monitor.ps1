#requires -Version 7.0
[CmdletBinding(SupportsShouldProcess)]
param(
  [ValidateSet('install','pause','resume','select','remove')][string]$Action='install',
  [string]$Clients='',
  [switch]$TestInstance,
  [switch]$ConfirmRemoval
)
$ErrorActionPreference='Stop'
$specimen=if($TestInstance){'AgentHub-Test'}else{'AgentHub'}
$label=if($TestInstance){'Agent Hub Test'}else{'Agent Hub'}
$base=[Environment]::GetFolderPath('LocalApplicationData')
$dir=Join-Path $base $specimen
$task="$label Monitor $env:USERNAME"
if(!$PSCmdlet.ShouldProcess($dir, $Action)){ return }
$startup=[Environment]::GetFolderPath('Startup')
$menu=Join-Path ([Environment]::GetFolderPath('Programs')) "$label.lnk"
$auto=Join-Path $startup "$label.lnk"

$ws=New-Object -ComObject WScript.Shell
$manifest=Join-Path $dir 'installed.json'
$monitor=Join-Path $dir 'monitor.py'
$argsWatch='-I -S -B "'+$monitor+'" supervise'
$files=@('vault.py','privacy.py','watch_events.py','monitor.py','sources.py','hub.py','manage.py','panel.py','install-monitor.ps1')
function Assert-RealDirectory([string]$path){
    $item=Get-Item -LiteralPath $path -Force
    if(!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){
        throw "Unexpected directory: $path"
    }
}
function Set-PrivateDirectory {
    [CmdletBinding(SupportsShouldProcess)]
    param([string]$path)
    if(!$PSCmdlet.ShouldProcess($path, 'private directory ACL')){ return }
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true,$false)
    foreach($sid in @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value,'S-1-5-18','S-1-5-32-544')){
        $rule=[Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid),'FullControl','ContainerInherit,ObjectInherit','None','Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $path -AclObject $acl
    if(!(Get-Acl -LiteralPath $path).AreAccessRulesProtected){throw 'ACL verification failed'}
}
function Set-HubLink {
    [CmdletBinding(SupportsShouldProcess)]
    param($file,$arguments)
    if(!$PSCmdlet.ShouldProcess($file, 'create shortcut')){ return }
    $sc=$ws.CreateShortcut($file)
    if((Test-Path -LiteralPath $file) -and $sc.Arguments -ne $arguments){ throw "Unrelated shortcut $file" }
    $sc.TargetPath=$pythonw
    $sc.Arguments=$arguments
    $sc.WorkingDirectory=$dir
    $sc.Description=$label
    $sc.Save()
}
function Stop-HubRuntime {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    if(!$PSCmdlet.ShouldProcess($task, 'stop monitor')){ return }
    $job=Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    if($job){
        if($job.Actions.Count -ne 1 -or $job.Actions.Arguments -ne $argsWatch){throw 'Unrelated scheduled task'}
        Disable-ScheduledTask -TaskName $task | Out-Null
        Stop-ScheduledTask -TaskName $task
    }
    foreach($kind in @('supervise','worker')){
        foreach($proc in Get-CimInstance Win32_Process -Filter "name='pythonw.exe'"){
            if(!$proc.CommandLine){continue}
            foreach($file in $runtimePaths){
                if($proc.CommandLine -match (' -I -S -B "?'+[regex]::Escape($file)+'"? '+$kind+'$')){
                    Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
    if(Test-Path -LiteralPath $auto){
        if($ws.CreateShortcut($auto).Arguments -ne $argsWatch){throw 'Foreign startup shortcut'}
        Remove-Item -LiteralPath $auto
    }
}
function Start-HubRuntime {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    if(!$PSCmdlet.ShouldProcess($task, 'start monitor')){ return }
    $act=New-ScheduledTaskAction -Execute $pythonw -Argument $argsWatch -WorkingDirectory $dir
    $trigger=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
    $set=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $task -Action $act -Trigger $trigger -Settings $set -Description 'User-local Agent Hub supervisor' -Force | Out-Null
    Set-HubLink $auto $argsWatch
    Start-ScheduledTask -TaskName $task
    foreach($attempt in 1..25){
        Start-Sleep -Milliseconds 600
        if(Test-Path -LiteralPath "$dir/local/monitor/events.sqlite"){
            $status=& $python -I -S -B $monitor check | ConvertFrom-Json
            if($LASTEXITCODE -eq 0 -and $status.running){$status | ConvertTo-Json -Compress;return}
        }
    }
    throw "Start failed. $($status|ConvertTo-Json -Compress)"
}
Assert-RealDirectory $base
if(Test-Path -LiteralPath $dir){Assert-RealDirectory $dir}
$installed=Test-Path -LiteralPath $manifest
if($Action -eq 'install' -and !$TestInstance){
    if(Test-Path -LiteralPath $dir){throw 'Existing directory. Inspect it without making changes.'}
    if((Test-Path -LiteralPath $auto) -or (Test-Path -LiteralPath $menu) -or (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue)){throw 'Existing integration. Inspect it before installing.'}
    if($installed){throw 'An installation exists. Use Start > Agent Hub instead.'}
    if(!$Clients){throw 'Pass -Clients with approved client IDs (see README.md).'}
    $available=python -I -S -B -X utf8 "$PSScriptRoot/manage.py" detect
    if($LASTEXITCODE -or !$available){throw 'Python with Tk and a supported local session are required.'}
    foreach($client in $Clients.Split(',')){
        if($client -cnotin $available.Split(',')){throw "Client not detected: $client"}
    }
}
if($installed){
    $info=Get-Content -LiteralPath $manifest -Raw|ConvertFrom-Json
    if($info.product -ne 'agent-hub.windows.v2' -or $info.test -ne [bool]$TestInstance){throw 'Unknown installation'}
    $repo=$info.repo
    $python=$info.python
} elseif($Action -eq 'install'){
    if(Test-Path -LiteralPath $dir){throw 'Destination already exists'}
    $repo=$PSScriptRoot
    $python=(python -I -S -c "import sys,tkinter; assert sys.version_info>=(3,10);print(sys.executable)").Trim()
    if($LASTEXITCODE -or !$python){throw 'Python 3.10+ and Tk are required'}
    foreach($file in $files){if(!(Test-Path -LiteralPath "$repo/$file" -PathType Leaf)){throw "Missing $file"}}
    New-Item -ItemType Directory -Path $dir|Out-Null
    Set-PrivateDirectory $dir
    @{product='agent-hub.windows.v2';test=[bool]$TestInstance;repo=$repo;python=$python;pwsh=(Get-Process -Id $PID).Path}|ConvertTo-Json|Set-Content -LiteralPath $manifest -Encoding utf8NoBOM
} else {throw 'Not installed'}
$pythonw=Join-Path (Split-Path $python) 'pythonw.exe'
$runtimePaths=@($monitor)

if($Action -eq 'remove' -and !$ConfirmRemoval){throw 'Explicit confirmation required'}
if(($Action -eq 'select' -or ($Action -eq 'install' -and $Clients)) -and $Clients -notmatch '^(codex|opencode|copilot|claude|kimi|hermes|antigravity(-cli)?)(,(codex|opencode|copilot|claude|kimi|hermes|antigravity(-cli)?))*$'){throw 'Invalid clients'}
if($Action -eq 'install'){
    foreach($file in $files){
        if($PSScriptRoot -ne $dir){Copy-Item -LiteralPath "$PSScriptRoot/$file" -Destination "$dir/$file" -Force}
    }
    $instructions=Get-Content -LiteralPath "$repo/AGENTS.md" -Raw
    Set-Content -LiteralPath "$dir/AGENTS.md" -Value $instructions -Encoding utf8NoBOM
    if(!(Test-Path "$dir/INBOX.md")){New-Item -ItemType File -Path "$dir/INBOX.md"|Out-Null}
    if($TestInstance){
        foreach($path in '.codex/sessions/2026/12/19','.copilot/session-state/fixture'){
            New-Item -ItemType Directory -Force -Path "$dir/fixture/$path" |Out-Null
        }
    }
}
Stop-HubRuntime
& $python -I -S -B -X utf8 "$dir/manage.py" $Action $Clients
if($LASTEXITCODE){throw 'Settings or data migration failed. Original data retained.'}
if($Action -eq 'remove'){
    if(Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue){Unregister-ScheduledTask -TaskName $task -Confirm:$false}
    if((Test-Path -LiteralPath $menu) -and $ws.CreateShortcut($menu).Arguments.Contains("$dir\panel.py")){Remove-Item -LiteralPath $menu}
    Assert-RealDirectory $dir
    if((Resolve-Path -LiteralPath $dir).Path -ne [IO.Path]::Combine($base,$specimen) -or !(Test-Path -LiteralPath $manifest)){throw 'Unexpected uninstall target'}
    if(Get-ChildItem -LiteralPath $dir -Force -Recurse -Attributes ReparsePoint){throw 'Unexpected reparse point'}
    $allowed=$files+@('AGENTS.md','INBOX.md','preferences.json','installed.json','local','verified.json','previous-startup.lnk')
    if($TestInstance){$allowed+='fixture'}
    if(Get-ChildItem -LiteralPath $dir -Force | Where-Object Name -NotIn $allowed){throw 'Unexpected files. Kept directory.'}
    Remove-Item -LiteralPath $dir -Recurse -Force
    Write-Output 'Uninstalled'
    return
}
Set-HubLink $menu ('-I -S -B "'+$dir+'\panel.py"')
if($Action -eq 'pause'){Write-Output 'Paused';return}
if(!(Get-Content "$dir/preferences.json" -Raw|ConvertFrom-Json).paused){Start-HubRuntime}
