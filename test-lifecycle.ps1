[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference='Stop'
$t=Join-Path $env:LOCALAPPDATA 'AgentHub-Test'
if(!$PSCmdlet.ShouldProcess($t,'test and uninstall isolated instance')){return}
if(!(Get-Content "$t/installed.json" -Raw|ConvertFrom-Json).test){throw 'Not a fixture'}
$label='Agent Hub Test'
$taskName="$label Monitor $env:USERNAME"
$menu=Join-Path ([Environment]::GetFolderPath('Programs')) "$label.lnk"
$startup=Join-Path ([Environment]::GetFolderPath('Startup')) "$label.lnk"
$empty=Join-Path $t 'fixture/.codex/sessions/2026/12/19/test.jsonl'
$second=Join-Path $t 'fixture/.copilot/session-state/fixture/events.jsonl'
function Write-Sample([string]$key) {
    $time=[datetime]::UtcNow.ToString('o')
    @{type='event_msg';timestamp=$time;payload=@{type='task_complete';turn_id=$key;last_agent_message="Codex $key"}}|ConvertTo-Json -Compress|Add-Content -LiteralPath $empty -Encoding utf8NoBOM
    @{type='assistant.message';timestamp=$time;data=@{phase='final_answer';interactionId=$key;content="Copilot $key"}}|ConvertTo-Json -Compress|Add-Content -LiteralPath $second -Encoding utf8NoBOM
}
function Read-Fixture {
    $result=python -I -S -B "$t/monitor.py" status|ConvertFrom-Json
    if($LASTEXITCODE){throw 'status'}
    return $result
}
function Assert-Fixture([int]$count) {
    foreach($n in 1..16){
        $status=Read-Fixture
        if($status.receipts -ge $count){break}
        Start-Sleep -Milliseconds 250
    }
    if($status.receipts -ne $count -or $status.errors -or $status.listeners_failed.Count){throw ($status|ConvertTo-Json)}
    "PASS receipts=$count active=$($status.sources -join ',') running=$($status.running) paused=$($status.paused)"
}
function Set-Fixture {
    [CmdletBinding(SupportsShouldProcess)]
    param([string]$action,[string]$names='')
    if(!$PSCmdlet.ShouldProcess($t,$action)){return}
    & "$t/install-monitor.ps1" -TestInstance -Action $action -Clients $names | Out-Null
}
if(!(Test-Path $menu) -or !(Test-Path $startup)){throw 'Missing shortcuts'}
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$files=@((Get-Item -LiteralPath $t))+@(Get-ChildItem -LiteralPath $t -Force -Recurse)
if(!(Get-Acl -LiteralPath $t).AreAccessRulesProtected){throw 'inheritance'}
foreach($f in $files){
    foreach($rule in (Get-Acl -LiteralPath $f.FullName).Access){
        if($rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin @($sid,'S-1-5-18','S-1-5-32-544')){throw 'ACL mismatch'}
    }
}
$job=Get-ScheduledTask -TaskName $taskName
if($job.Principal.RunLevel -ne 'Limited' -or !$job.Actions.Arguments.Contains("$t\monitor.py")){throw 'unexpected task'}
"PASS ACLs $($files.Count) paths. Task: Limited"
$old=Read-Fixture
$proc=Get-CimInstance Win32_Process -Filter "ProcessId=$($old.pid)"
if($proc.Name -ne 'pythonw.exe' -or !$proc.CommandLine.Contains("$t\monitor.py") -or !$proc.CommandLine.EndsWith(' worker')){throw 'unexpected worker'}
$restart=[Diagnostics.Stopwatch]::StartNew()
Stop-Process -Id $proc.ProcessId -Force
foreach($i in 1..40){
    Start-Sleep -Milliseconds 500
    $next=Read-Fixture
    if($next.running -and $next.pid -ne $old.pid){break}
}
if(!$next.running -or $next.pid -eq $old.pid){throw 'restart failed'}
"PASS worker restarted within $($restart.ElapsedMilliseconds) ms"
'PASS startup and Start menu shortcuts'
python -I -S -B -X utf8 "$t/panel.py" --smoke
$timer=[Diagnostics.Stopwatch]::StartNew()
Write-Sample 'first'
Assert-Fixture 1
"notification delivered within $($timer.ElapsedMilliseconds) ms"
Set-Fixture select copilot
if(Test-Path "$t/fixture/.codex/AGENTS.md"){throw 'rule left'}
if(!(Test-Path "$t/fixture/.copilot/copilot-instructions.md")){throw 'rule absent'}
Write-Sample 'second'
Assert-Fixture 2
Set-Fixture pause
if(Test-Path $startup){throw 'startup still exists'}
if((Get-ScheduledTask -TaskName $taskName).State -ne 'Disabled'){throw 'pause did not disable task'}
Write-Sample 'during-pause'
Start-Sleep -Seconds 2
Assert-Fixture 2
if((Read-Fixture).running){throw 'pause failed'}
python -I -S -B -X utf8 "$t/panel.py" --smoke
Set-Fixture select copilot
if(!(Read-Fixture).paused -or (Test-Path $startup)){throw 'selection resumed monitoring'}
'PASS selection while paused does not resume monitoring'
Set-Fixture resume
Start-Sleep -Seconds 1
Assert-Fixture 2
Set-Fixture select 'copilot,codex'
Start-Sleep -Seconds 1
Assert-Fixture 2
Write-Sample 'both'
Assert-Fixture 4
$final=Read-Fixture
if($final.audit_batches -gt 0){throw 'sample not isolated from periodic scan'}
@'
from pathlib import Path
import json,sys,sqlite3
root=Path(sys.argv[1])
sys.path.insert(0,str(root))
import vault,sources
db=sqlite3.connect((root/'local/monitor/events.sqlite').as_uri()+'?mode=ro', uri=True)
items=[sources.response(json.loads(vault.unseal(blob,'event:'+eid))) for eid,blob in db.execute('select id,data from receipts')]
assert sorted(items)==sorted(['Codex first','Copilot second','Codex both','Copilot both']),items
print('PASS selected events only; no backfill',items)
'@ | python -I -S -B - "$t"
if($LASTEXITCODE){throw 'history leak'}
& "$t/install-monitor.ps1" -TestInstance -Action remove -ConfirmRemoval
if((Test-Path $menu) -or (Test-Path $startup) -or (Test-Path $t) -or (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue)){throw 'uninstall residue'}
if(Get-CimInstance Win32_Process -Filter "name='pythonw.exe'"|Where-Object {$_.CommandLine -like "*$t\monitor.py*"}){throw 'leftover process'}
'PASS uninstall: no files, no scheduler task, no processes, no shortcuts'
