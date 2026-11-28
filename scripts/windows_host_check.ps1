<#
.SYNOPSIS
    Run docs/release-validation.md's "Windows host acceptance before approval"
    checklist on one Windows/WSL2 host and write the host record.

.DESCRIPTION
    The candidate ZIP is the `windows-package` artifact of the workflow run
    named by -RunId, and its facts are the committed candidate block (the
    run's step summary, unchanged). Every PowerShell block the checklist
    documents is taken from the checklist itself, with X.Y.Z and <version id>
    filled in, and run under Windows PowerShell 5.1 (powershell.exe), the
    shell a maintainer's Windows opens by default. This script only adds what
    a person at the keyboard does by looking: the checks of each step's
    stated outcome.

    The access token is read into memory only, masked in the job log, and
    never written to a file. The record is checked by
    `scripts/release_receipts.py verify-windows-host` before it is kept.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string] $RunId,
    [Parameter(Mandatory = $true)] [string] $CandidatePath,
    [string] $Repository = $env:GITHUB_REPOSITORY,
    [string] $Evidence = 'host-check',
    [string] $Notes = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$env:WSL_UTF8 = '1'

$Root = (Get-Location).Path
$EvidenceDir = Join-Path $Root $Evidence
New-Item -ItemType Directory -Force $EvidenceDir | Out-Null
$Candidate = Get-Content -Raw $CandidatePath | ConvertFrom-Json
$Version = [string] $Candidate.version
$ZipName = [string] $Candidate.zip
$Distro = 'openai4s-release-check'
$LinuxUser = 'oa'
$WslDataDir = '/home/oa/release-check'
$Port = 18760
$Base = "http://127.0.0.1:$Port"
$PackageDir = Join-Path $Root "OpenAI4S-$Version-windows-x86_64"
$Launcher = Join-Path $PackageDir 'OpenAI4S.cmd'
$script:Token = $null
$script:Doctor = $null
$script:FirstVersion = $null
$script:FirstSha = $null
$script:FrameId = $null
$script:CsvArtifact = $null

$StepNames = @(
    'zip_digest', 'cmd_start', 'browser_auth', 'python_sample',
    'wsl_restart_readback', 'relaunch_readback', 'r_unavailable',
    'sandbox_enforced', 'status_stop'
)
$Steps = [ordered] @{}
foreach ($name in $StepNames) { $Steps[$name] = [ordered] @{ status = 'not_run' } }

function Protect([string] $Text) {
    if (-not $Text) { return $Text }
    $safe = $Text -replace '(?i)([?&]token=)[^&#\s]+', '$1<redacted>'
    if ($script:Token) { $safe = $safe.Replace($script:Token, '<redacted>') }
    return $safe
}

function Save-Log([string] $Name, $Content) {
    $text = Protect (($Content | Out-String))
    [IO.File]::WriteAllText((Join-Path $EvidenceDir $Name), $text, [Text.UTF8Encoding]::new($false))
}

function Bounded([string] $Text, [int] $Limit) {
    $one = (Protect $Text) -replace '\s+', ' '
    if ($one.Length -gt $Limit) { $one = $one.Substring(0, $Limit) }
    return $one.Trim()
}

function Invoke-Step([string] $Name, [scriptblock] $Body) {
    Write-Host "== $Name"
    try {
        $detail = @(& $Body)[-1]
        $result = [ordered] @{ status = 'passed' }
        if ($detail) { $result.detail = Bounded ([string] $detail) 480 }
        $Steps[$Name] = $result
        Write-Host "   passed"
    } catch {
        $message = Bounded $_.Exception.Message 480
        $Steps[$Name] = [ordered] @{ status = 'failed'; detail = $message }
        Write-Host "::error::$Name failed: $message"
    }
}

function Assert-That([bool] $Condition, [string] $Message) {
    if (-not $Condition) { throw $Message }
}

# --- the checklist's own PowerShell blocks --------------------------------
$ChecklistText = Get-Content -Raw (Join-Path $Root 'docs/release-validation.md')
$Section = [regex]::Match(
    $ChecklistText,
    '(?s)### Windows host acceptance before approval(.*?)\n### ').Groups[1].Value
Assert-That ($Section.Length -gt 0) 'the checklist section was not found in docs/release-validation.md'
$Blocks = @([regex]::Matches($Section, '(?s)```powershell\r?\n(.*?)```') | ForEach-Object { $_.Groups[1].Value })
Assert-That ($Blocks.Count -eq 4) "the checklist has $($Blocks.Count) PowerShell blocks, expected 4"

function Invoke-Documented([int] $Index, [string] $Label, [hashtable] $Fill = @{}) {
    # One documented block, as written, under Windows PowerShell 5.1.
    $text = $Blocks[$Index].Replace('X.Y.Z', $Version)
    foreach ($key in $Fill.Keys) { $text = $text.Replace($key, $Fill[$key]) }
    $script = "`$ProgressPreference = 'SilentlyContinue'`n" + $text
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
    $output = & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $encoded 2>&1
    $code = $LASTEXITCODE
    Save-Log "documented-$Label.log" @("exit $code", $output)
    Assert-That ($code -eq 0) "the documented $Label block exited $code under Windows PowerShell 5.1"
    return ($output | Out-String)
}

function Invoke-Launcher([string[]] $Arguments, [string] $Label) {
    Push-Location $PackageDir
    try {
        $output = & $Launcher @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally { Pop-Location }
    Save-Log "launcher-$Label.log" @("exit $code", $output)
    return [pscustomobject] @{ Code = $code; Output = ($output | Out-String) }
}

function Invoke-Api([string] $Method, [string] $Path, $Body = $null, [switch] $Anonymous, [int] $Timeout = 120) {
    $headers = @{ Accept = 'application/json' }
    if (-not $Anonymous) { $headers.Authorization = "Bearer $script:Token" }
    $params = @{
        Method = $Method; Uri = "$Base$Path"; Headers = $headers; TimeoutSec = $Timeout
        SkipHttpErrorCheck = $true; StatusCodeVariable = 'status'
    }
    if ($null -ne $Body) {
        $params.Body = ($Body | ConvertTo-Json -Depth 8 -Compress)
        $params.ContentType = 'application/json'
    }
    $answer = Invoke-RestMethod @params
    return [pscustomobject] @{ Status = [int] $status; Body = $answer }
}

function Read-WslToken {
    $value = (& wsl.exe -d $Distro -- cat "$WslDataDir/access-token" | Out-String).Trim()
    Assert-That ($value.Length -gt 0) 'the access token file is empty'
    Write-Host "::add-mask::$value"
    $script:Token = $value
}

function Sha256Of([byte[]] $Bytes) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hasher.ComputeHash($Bytes)) -replace '-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
}

# --- 1. zip_digest ----------------------------------------------------------
Invoke-Step 'zip_digest' {
    $download = Join-Path $Root 'candidate-download'
    & gh run download $RunId --repo $Repository --name windows-package --dir $download 2>&1 | Out-Host
    Assert-That ($LASTEXITCODE -eq 0) "gh run download exited $LASTEXITCODE"
    $zip = Get-ChildItem -Recurse -File $download | Where-Object Name -eq $ZipName | Select-Object -First 1
    Assert-That ($null -ne $zip) "the run's windows-package artifact has no $ZipName"
    Move-Item $zip.FullName (Join-Path $Root $ZipName)
    $digest = (Get-FileHash (Join-Path $Root $ZipName) -Algorithm SHA256).Hash.ToLowerInvariant()
    Assert-That ($digest -eq [string] $Candidate.zip_sha256) "the ZIP's SHA-256 $($digest.Substring(0,12)) is not the candidate's $(([string]$Candidate.zip_sha256).Substring(0,12))"
    Push-Location $Root
    try { Invoke-Documented 0 'extract' | Out-Null } finally { Pop-Location }
    Assert-That (Test-Path $Launcher) "the extracted folder has no OpenAI4S.cmd"
    "SHA-256 recomputed with Get-FileHash and equal to the candidate block; the documented Expand-Archive block ran under Windows PowerShell 5.1"
}

# --- 2. isolation (a record object, not a step) -----------------------------
$IsolationOk = $false
try {
    Write-Host '== isolation'
    & wsl.exe --install -d Ubuntu-24.04 --name $Distro --web-download --no-launch 2>&1 | Out-String | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "wsl --install --name exited $LASTEXITCODE" }
    Invoke-Documented 1 'isolation' | Out-Null
    $who = (& wsl.exe -d $Distro -- id -un | Out-String).Trim()
    if ($who -ne $LinuxUser) { throw "id -un printed '$who', expected $LinuxUser" }
    $IsolationOk = $true
    Write-Host '   isolated'
} catch {
    Write-Host "::error::isolation failed: $(Bounded $_.Exception.Message 300)"
}

$env:OPENAI4S_WSL_DISTRO = $Distro
$env:OPENAI4S_WSL_DATA_DIR = $WslDataDir
$env:OPENAI4S_PORT = [string] $Port
# A hosted runner has no desktop session: Playwright's Chromium opens the
# workbench in step 4 instead of the launcher's browser call.
$env:OPENAI4S_NO_OPEN = '1'
$env:OPENAI4S_NONINTERACTIVE = '1'
$env:OPENAI4S_WSL_PYPI_INDEX = 'off'
$env:OPENAI4S_WSL_CONDA_MIRROR = 'off'
$env:OPENAI4S_WSL_FAKE_IP_DNS = 'off'
$env:OPENAI4S_SECRET_STORE = 'env'
$env:OPENAI4S_SECRET_ENV = '1'
$env:OPENAI4S_SKIP_DOTENV = '1'
$env:OPENAI4S_UPDATE_SOURCE = 'offline'
$env:OPENAI4S_OPENMHS = 'off'
# Manual Notebook Cells, the switch a maintainer turns on in Settings.
$env:OPENAI4S_NOTEBOOK_REPL = '1'
$env:WSLENV = 'OPENAI4S_SECRET_STORE:OPENAI4S_SECRET_ENV:OPENAI4S_SKIP_DOTENV:OPENAI4S_UPDATE_SOURCE:OPENAI4S_OPENMHS:OPENAI4S_NOTEBOOK_REPL'

if ($IsolationOk -and $Steps.zip_digest.status -eq 'passed') {
    # --- 3. cmd_start -------------------------------------------------------
    Invoke-Step 'cmd_start' {
        $start = Invoke-Launcher @() 'start'
        Assert-That ($start.Code -eq 0) "OpenAI4S.cmd exited $($start.Code)"
        $health = Invoke-RestMethod "$Base/health" -TimeoutSec 30
        Assert-That ([string] $health.status -eq 'ok') "/health answered $($health.status)"
        Read-WslToken
        "OpenAI4S.cmd exited 0 and /health answered ok from Windows (browser opening left to step 4 on a desktop-less runner)"
    }

    # --- 4. browser_auth ----------------------------------------------------
    if ($Steps.cmd_start.status -eq 'passed') {
        Invoke-Step 'browser_auth' {
            $env:OPENAI4S_TOKEN = $script:Token
            $env:OPENAI4S_BROWSER_URL = "$Base/"
            $env:OPENAI4S_EVIDENCE_DIR = $EvidenceDir
            try {
                $out = & node (Join-Path $Root 'scripts/windows_host_browser.mjs') 2>&1
                $code = $LASTEXITCODE
            } finally {
                Remove-Item Env:OPENAI4S_TOKEN -ErrorAction SilentlyContinue
            }
            Save-Log 'browser.log' @("exit $code", $out)
            Assert-That ($code -eq 0) "the Windows Chromium check exited $code"
            $anonymous = Invoke-Api GET '/api/v1/projects' -Anonymous
            Assert-That ($anonymous.Status -eq 401) "/api/v1/projects without the token answered $($anonymous.Status)"
            "Windows Chromium showed the authenticated workbench with no page error; /api/v1/projects without the token answered 401"
        }

        # --- 5. python_sample -----------------------------------------------
        Invoke-Step 'python_sample' {
            $project = Invoke-Api POST '/api/v1/projects' @{ name = 'Windows host check' }
            Assert-That ($project.Status -lt 300) "POST /projects answered $($project.Status)"
            $pid_ = [string] ($project.Body.project_id ?? $project.Body.id)
            $frame = Invoke-Api POST '/api/v1/frames' @{ project_id = $pid_ }
            Assert-That ($frame.Status -lt 300) "POST /frames answered $($frame.Status)"
            $script:FrameId = [string] ($frame.Body.frame_id ?? $frame.Body.id)
            $first = @'
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
with open("windows-check.csv", "w", newline="\n") as handle:
    handle.write("x,y\n0,1\n1,2\n")
plt.figure()
plt.plot([0, 1], [1, 2])
plt.title("windows host check")
'@
            $second = @'
with open("windows-check.csv", "w", newline="\n") as handle:
    handle.write("x,y\n0,1\n1,3\n")
'@
            foreach ($code in @($first, $second)) {
                $cell = Invoke-Api POST "/api/v1/frames/$($script:FrameId)/kernel/execute" @{ language = 'python'; code = $code; wait = $true } -Timeout 600
                Assert-That ($cell.Status -eq 200) "a Cell answered $($cell.Status)"
                $err = $cell.Body.result.error ?? $cell.Body.error
                Assert-That (-not $err) "a Cell failed: $err"
            }
            $artifacts = @((Invoke-Api GET "/api/v1/frames/$($script:FrameId)/artifacts").Body)
            $csv = $artifacts | Where-Object { $_.filename -eq 'windows-check.csv' } | Select-Object -First 1
            Assert-That ($null -ne $csv) 'windows-check.csv was not captured'
            $figure = $artifacts | Where-Object { ([string] $_.content_type) -like 'image/*' } | Select-Object -First 1
            Assert-That ($null -ne $figure) 'the unsaved matplotlib figure was not captured'
            $script:CsvArtifact = [string] $csv.artifact_id
            $versions = @((Invoke-Api GET "/api/v1/artifacts/$($script:CsvArtifact)/versions").Body.versions | Sort-Object { [int] $_.ordinal })
            Assert-That ($versions.Count -eq 2) "windows-check.csv has $($versions.Count) versions, expected 2"
            $expected = Sha256Of ([Text.Encoding]::ASCII.GetBytes("x,y`n0,1`n1,2`n"))
            $script:FirstVersion = [string] $versions[0].version_id
            $script:FirstSha = [string] $versions[0].checksum
            Assert-That ($script:FirstSha -eq $expected) 'the first version does not keep the first Cell''s bytes'
            if ($versions[0].PSObject.Properties.Name -contains 'snapshot_available') {
                Assert-That ([bool] $versions[0].snapshot_available) 'the first version has no snapshot'
            }
            "two Python Cells through the Notebook REPL route; windows-check.csv and the unsaved figure captured; two CSV versions, the first keeping SHA-256 $($script:FirstSha.Substring(0,12))"
        }

        # --- 6. wsl_restart_readback ----------------------------------------
        Invoke-Step 'wsl_restart_readback' {
            Push-Location $PackageDir
            try { Invoke-Documented 2 'wsl-restart-readback' | Out-Null } finally { Pop-Location }
            $report = (& wsl.exe -d $Distro -- cat /home/oa/runtime-smoke-wsl.json | Out-String) | ConvertFrom-Json
            Save-Log 'runtime-smoke-wsl.json' ($report | ConvertTo-Json -Depth 8)
            Assert-That ([string] $report.status -eq 'passed') "the runtime smoke says $($report.status)"
            $checks = $report.checks
            $restart = if ($checks -is [System.Management.Automation.PSCustomObject]) { $checks.restart_readback } else { ($checks | Where-Object name -eq 'restart_readback').status }
            Assert-That ([string] $restart -eq 'passed') "restart_readback is $restart"
            "the documented block ran the shipped installed_runtime_smoke.py on this ZIP's payload inside the throwaway distribution: status passed, restart_readback passed"
        }

        # --- 7. relaunch_readback -------------------------------------------
        Invoke-Step 'relaunch_readback' {
            Assert-That ([bool] $script:FirstVersion) 'step 5 recorded no first version'
            $stop = Invoke-Launcher @('stop') 'relaunch-stop'
            Assert-That ($stop.Code -eq 0) "OpenAI4S.cmd stop exited $($stop.Code)"
            $again = Invoke-Launcher @() 'relaunch-start'
            Assert-That ($again.Code -eq 0) "the second OpenAI4S.cmd exited $($again.Code)"
            Read-WslToken
            $log = (Invoke-Api GET "/api/v1/frames/$($script:FrameId)/execution-log").Body
            $cells = @($log.entries | Where-Object { ([string] $_.source) -like '*windows-check.csv*' })
            Assert-That ($cells.Count -eq 2) "the reopened session lists $($cells.Count) of its 2 Cells"
            $versions = @((Invoke-Api GET "/api/v1/artifacts/$($script:CsvArtifact)/versions").Body.versions)
            Assert-That ($versions.Count -eq 2) "the reopened session lists $($versions.Count) CSV versions"
            Push-Location $PackageDir
            try {
                Remove-Item readback.csv -ErrorAction SilentlyContinue
                Invoke-Documented 3 'relaunch-readback' @{ '<version id>' = $script:FirstVersion } | Out-Null
                $readback = (Get-FileHash readback.csv -Algorithm SHA256).Hash.ToLowerInvariant()
            } finally { Pop-Location }
            Assert-That ($readback -eq $script:FirstSha) "the first version read back as $($readback.Substring(0,12)), recorded $($script:FirstSha.Substring(0,12))"
            "after OpenAI4S.cmd stop and start, both Cells and both CSV versions were listed and the documented block read the first version's bytes back with the recorded SHA-256"
        }

        # --- 8/9. r_unavailable, sandbox_enforced ---------------------------
        $doctorRun = Invoke-Launcher @('doctor', '--json') 'doctor'
        try {
            $json = $doctorRun.Output.Substring($doctorRun.Output.IndexOf('{'))
            $script:Doctor = $json | ConvertFrom-Json
        } catch { $script:Doctor = $null }
        Invoke-Step 'r_unavailable' {
            Assert-That ($null -ne $script:Doctor) 'doctor --json printed no report'
            Assert-That ($doctorRun.Code -ne 0) 'doctor exited 0 with no model configured'
            $failures = @($script:Doctor.checks | Where-Object status -eq 'fail')
            Assert-That (($failures.Count -eq 1) -and ($failures[0].name -eq 'model')) "doctor failed $(@($failures.name) -join ', '), expected only model"
            $runtime = $script:Doctor.checks | Where-Object name -eq 'runtime'
            Assert-That ($runtime.facts.rscript -eq $false) "the runtime check reports rscript $($runtime.facts.rscript)"
            "doctor --json: runtime reports rscript false; the only failed check is model (no model configured)"
        }
        Invoke-Step 'sandbox_enforced' {
            Assert-That ($null -ne $script:Doctor) 'doctor --json printed no report'
            $iso = ($script:Doctor.checks | Where-Object name -eq 'isolation').facts
            Assert-That ($iso.backend -eq 'bubblewrap') "isolation backend $($iso.backend)"
            Assert-That ($iso.enforced -eq $true) 'isolation is not enforced'
            Assert-That ($iso.self_test_passed -eq $true) 'the sandbox self-test did not pass'
            Assert-That ($iso.network_policy -eq 'blocked') "network policy $($iso.network_policy)"
            "doctor isolation: backend bubblewrap, enforced, self-test passed, network blocked"
        }

        # --- 10. status_stop ------------------------------------------------
        Invoke-Step 'status_stop' {
            $running = Invoke-Launcher @('status') 'status-running'
            Assert-That ($running.Code -eq 0) "status exited $($running.Code) while the daemon ran"
            $stop = Invoke-Launcher @('stop') 'stop'
            Assert-That ($stop.Code -eq 0) "stop exited $($stop.Code)"
            $after = Invoke-Launcher @('status') 'status-stopped'
            $down = $true
            try { Invoke-RestMethod "$Base/health" -TimeoutSec 5 | Out-Null; $down = $false } catch { $down = $true }
            Assert-That $down '/health still answers after stop'
            Assert-That (($after.Code -ne 0) -or ($after.Output -match '(?i)not running|stopped')) 'status does not report the daemon stopped'
            "status reported the daemon, stop stopped it (exit 0), and status then reported it stopped (exit $($after.Code)); /health no longer answers"
        }
    }
}

# --- 11. host facts ---------------------------------------------------------
$cv = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$windowsFact = "$($cv.ProductName) $($cv.DisplayVersion), OS build $($cv.CurrentBuild).$($cv.UBR)"
$wslLines = @(& wsl.exe --version 2>&1 | ForEach-Object { ([string] $_) -replace "`0", '' } | Where-Object { $_ -match '^(WSL|Kernel)' })
$wslFact = ($wslLines -join '; ')
# `wsl -- <args>` joins its arguments into one shell command line, so read the
# file whole and parse it here rather than quote a shell snippet through it.
$osRelease = (& wsl.exe -d $Distro -- cat /etc/os-release 2>&1 | Out-String)
$distroFact = [regex]::Match($osRelease, '(?m)^PRETTY_NAME="?([^"\r\n]+)').Groups[1].Value.Trim()
$bwrap = (& wsl.exe -d $Distro -- bwrap --version 2>&1 | Out-String).Trim()
$sandboxFact = $bwrap
if ($script:Doctor) {
    $iso = ($script:Doctor.checks | Where-Object name -eq 'isolation').facts
    $sandboxFact = "$bwrap; doctor isolation: backend $($iso.backend), enforced $($iso.enforced), self-test passed $($iso.self_test_passed), network $($iso.network_policy)"
}

$record = [ordered] @{
    format         = 'openai4s-windows-host-record'
    schema_version = 1
    candidate      = $Candidate
    host           = [ordered] @{
        windows = Bounded $windowsFact 200
        wsl     = Bounded $wslFact 200
        distro  = Bounded $distroFact 200
        sandbox = Bounded $sandboxFact 200
    }
    isolation      = [ordered] @{
        wsl_distro       = $Distro
        throwaway_distro = $true
        linux_user       = $LinuxUser
        wsl_data_dir     = $WslDataDir
        port             = $Port
    }
    steps          = $Steps
    r_channel      = 'not_exercised'
    recorded_at    = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd')
}
if ($Notes) { $record.notes = Bounded $Notes 1900 }
$recordPath = Join-Path $EvidenceDir 'record.json'
[IO.File]::WriteAllText($recordPath, ($record | ConvertTo-Json -Depth 10) + "`n", [Text.UTF8Encoding]::new($false))
Copy-Item $CandidatePath (Join-Path $EvidenceDir 'candidate.json')

Write-Host '== verify-windows-host'
$verify = & python (Join-Path $Root 'scripts/release_receipts.py') verify-windows-host $recordPath --candidate $CandidatePath --zip (Join-Path $Root $ZipName) 2>&1
$verifyCode = $LASTEXITCODE
Save-Log 'verify.log' @("exit $verifyCode", $verify)
$verify | Write-Host
$failed = @($StepNames | Where-Object { $Steps[$_].status -ne 'passed' })
if ($failed.Count -or -not $IsolationOk -or $verifyCode -ne 0) {
    throw "host check incomplete: failed or not run [$($failed -join ', ')], isolation $IsolationOk, verify exit $verifyCode"
}
