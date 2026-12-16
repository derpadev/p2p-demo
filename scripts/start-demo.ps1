[CmdletBinding()]
param(
  [string]$RunName,
  [ValidateRange(1, 100)]
  [int]$Peers = 4,
  [ValidateRange(1, 60)]
  [int]$Interval = 5,
  [ValidateRange(0, 1000)]
  [double]$CapMbps = 4,
  [switch]$SmokeRun,
  [switch]$Headed,
  [switch]$NoP2P,
  [switch]$ServicesOnly,
  [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($RunName)) {
  $RunName = 'smoke-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
}
if ($RunName -notmatch '^[a-zA-Z0-9_-]+$') {
  throw 'RunName may contain only letters, digits, hyphens, and underscores.'
}

function Test-TcpPort {
  param([int]$Port)

  $client = [System.Net.Sockets.TcpClient]::new()
  try {
    $connection = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
    if (-not $connection.AsyncWaitHandle.WaitOne(300)) {
      return $false
    }
    $client.EndConnect($connection)
    return $true
  } catch {
    return $false
  } finally {
    $client.Close()
  }
}

function Wait-TcpPort {
  param(
    [int]$Port,
    [string]$ServiceName
  )

  for ($attempt = 0; $attempt -lt 30; $attempt++) {
    if (Test-TcpPort -Port $Port) {
      Write-Host "$ServiceName is listening on port $Port."
      return
    }
    Start-Sleep -Seconds 1
  }

  throw "$ServiceName did not start listening on port $Port. Check its terminal window."
}

function Start-ServiceWindow {
  param(
    [string]$Title,
    [string]$Command
  )

  $cmdLine = "title `"$Title`" && cd /d `"$repoRoot`" && $Command"
  Start-Process -FilePath $env:ComSpec -ArgumentList @('/k', $cmdLine) | Out-Null
}

Push-Location $repoRoot
try {
  if (-not (Test-Path 'node_modules\playwright')) {
    throw 'Node dependencies are missing. Run npm install first.'
  }

  & python -c 'import psutil, websockets' 2>$null
  if ($LASTEXITCODE -ne 0) {
    throw 'Python dependencies are missing. Install both requirements files; see README.md.'
  }

  $services = @(
    @{ Name = 'BitTorrent tracker'; Port = 8000; Command = 'node tracker.mjs' },
    @{ Name = 'P2P demo HTTP server'; Port = 8080; Command = "node server.mjs $CapMbps" },
    @{ Name = 'Device capability agent'; Port = 8765; Command = 'python tools\device-agent\device_agent.py' },
    @{ Name = 'Capability relay'; Port = 8787; Command = 'python tools\capability-relay\relay.py --host 127.0.0.1 --port 8787 --ttl 15 --log-file runs\capabilities.jsonl --results-dir results' }
  )

  $occupied = @($services | Where-Object { Test-TcpPort -Port $_.Port })
  if ($occupied.Count -gt 0) {
    $ports = ($occupied | ForEach-Object { "$($_.Name) ($($_.Port))" }) -join ', '
    throw "Required ports are already in use: $ports. Stop the existing services before running this script."
  }

  if ($DryRun) {
    foreach ($service in $services) {
      Write-Host "Would open [$($service.Name)]: $($service.Command)"
    }
    if ($SmokeRun) {
      Write-Host "Would run: node launcher\run.mjs $RunName --peers $Peers --interval $Interval --relay ws://127.0.0.1:8787 --agent ws://127.0.0.1:8765"
    } elseif (-not $ServicesOnly) {
      Write-Host 'Would open the dashboard: http://localhost:8080/dashboard'
    }
    return
  }

  foreach ($service in $services) {
    Start-ServiceWindow -Title $service.Name -Command $service.Command
  }

  foreach ($service in $services) {
    Wait-TcpPort -Port $service.Port -ServiceName $service.Name
  }

  try {
    $serverStatus = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/__stats' -TimeoutSec 3
    $relayStatus = Invoke-RestMethod -Uri 'http://127.0.0.1:8787/__telemetry' -TimeoutSec 3
  } catch {
    throw "A service port opened but its health check failed: $($_.Exception.Message)"
  }

  if (-not $SmokeRun) {
    if ($ServicesOnly) {
      Write-Host 'All services are running. Open http://localhost:8080/dashboard to use the dashboard.'
    } else {
      Write-Host 'All services are running. Opening the dashboard; start a demo from there.'
      Start-Process 'http://localhost:8080/dashboard'
    }
    return
  }

  $runArguments = @(
    $RunName,
    '--peers', "$Peers",
    '--interval', "$Interval",
    '--relay', 'ws://127.0.0.1:8787',
    '--agent', 'ws://127.0.0.1:8765'
  )
  if ($Headed) {
    $runArguments += '--headed'
  }
  if ($NoP2P) {
    $runArguments += '--no-p2p'
  }

  Write-Host "Starting run '$RunName'. Service terminals will remain open when the run finishes."
  & node launcher\run.mjs @runArguments
  if ($LASTEXITCODE -ne 0) {
    throw "The run launcher exited with code $LASTEXITCODE."
  }
} finally {
  Pop-Location
}
