# Instala la API del vehículo IoT en EC2 Windows Server (PowerShell COMO ADMINISTRADOR).
#   powershell -ExecutionPolicy Bypass -File C:\setup_windows.ps1 -Dominio miwebiot.duckdns.org
# Instala Python 3.12, Git y Caddy si faltan, clona el repo en C:\websocket_iot, crea el venv,
# abre 80/443 en el firewall y registra las tareas IoT-API e IoT-Caddy (arrancan con Windows y
# se reinician si fallan). Se puede volver a correr sin problema.
param(
    [Parameter(Mandatory = $true)][string]$Dominio,
    [string]$Repo = "https://github.com/lissy-Hub1/websocket_iot_aws.git",
    [string]$Ruta = "C:\websocket_iot"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$tmp = "C:\instaladores"; New-Item -ItemType Directory -Force $tmp | Out-Null

function Paso($t) { Write-Host "`n== $t ==" -ForegroundColor Cyan }

# 1. Python 3.12 (todas las cuentas, en el PATH)
$py = "C:\Program Files\Python312\python.exe"
if (-not (Test-Path $py)) {
    Paso "Instalando Python 3.12"
    Invoke-WebRequest "https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe" -OutFile "$tmp\python.exe" -UseBasicParsing
    Start-Process "$tmp\python.exe" -ArgumentList "/quiet InstallAllUsers=1 PrependPath=1 Include_test=0" -Wait
}
& $py --version

# 2. Git
$git = "C:\Program Files\Git\cmd\git.exe"
if (-not (Test-Path $git)) {
    Paso "Instalando Git"
    Invoke-WebRequest "https://github.com/git-for-windows/git/releases/download/v2.47.1.windows.1/Git-2.47.1-64-bit.exe" -OutFile "$tmp\git.exe" -UseBasicParsing
    Start-Process "$tmp\git.exe" -ArgumentList "/VERYSILENT /NORESTART /NOCANCEL /SP-" -Wait
}
& $git --version

# 3. Caddy
$caddy = "C:\caddy\caddy.exe"
if (-not (Test-Path $caddy)) {
    Paso "Instalando Caddy"
    New-Item -ItemType Directory -Force "C:\caddy" | Out-Null
    Invoke-WebRequest "https://github.com/caddyserver/caddy/releases/download/v2.8.4/caddy_2.8.4_windows_amd64.zip" -OutFile "$tmp\caddy.zip" -UseBasicParsing
    Expand-Archive "$tmp\caddy.zip" -DestinationPath "C:\caddy" -Force
}
Set-Content "C:\caddy\Caddyfile" -Encoding ascii -Value @"
$Dominio {
    reverse_proxy 127.0.0.1:8000
}
"@
& $caddy version

# 4. Código y entorno virtual
Paso "Código en $Ruta"
if (-not (Test-Path "$Ruta\.git")) { & $git clone $Repo $Ruta } else { & $git -C $Ruta pull }
if (-not (Test-Path "$Ruta\.venv")) { & $py -m venv "$Ruta\.venv" }
& "$Ruta\.venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
& "$Ruta\.venv\Scripts\pip.exe" install -r "$Ruta\requirements.txt" --quiet
if (-not (Test-Path "$Ruta\.env")) {
    Copy-Item "$Ruta\.env.example" "$Ruta\.env"
    Write-Warning "Se creó $Ruta\.env desde el ejemplo: complétalo (notepad $Ruta\.env) y reinicia IoT-API."
}

# 5. Firewall de Windows (80 para Let's Encrypt, 443 para HTTPS/WSS)
Paso "Firewall"
foreach ($p in 80, 443) {
    if (-not (Get-NetFirewallRule -DisplayName "IoT HTTP $p" -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName "IoT HTTP $p" -Direction Inbound -Protocol TCP -LocalPort $p -Action Allow | Out-Null
    }
}

# 6. Tareas programadas (SYSTEM, al iniciar Windows, reinicio si fallan, sin límite de tiempo)
Paso "Tareas IoT-API e IoT-Caddy"
$config = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
$quien = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$inicio = New-ScheduledTaskTrigger -AtStartup

$api = New-ScheduledTaskAction -Execute "cmd.exe" -WorkingDirectory $Ruta `
    -Argument "/c `"$Ruta\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 >> $Ruta\api.log 2>&1`""
Register-ScheduledTask -TaskName "IoT-API" -Action $api -Trigger $inicio -Principal $quien -Settings $config -Force | Out-Null

$web = New-ScheduledTaskAction -Execute "cmd.exe" -WorkingDirectory "C:\caddy" `
    -Argument "/c `"C:\caddy\caddy.exe run --config C:\caddy\Caddyfile >> C:\caddy\caddy.log 2>&1`""
Register-ScheduledTask -TaskName "IoT-Caddy" -Action $web -Trigger $inicio -Principal $quien -Settings $config -Force | Out-Null

foreach ($t in "IoT-API", "IoT-Caddy") { Stop-ScheduledTask $t -ErrorAction SilentlyContinue; Start-ScheduledTask $t }
Start-Sleep 5
Get-ScheduledTask IoT-API, IoT-Caddy | Select-Object TaskName, State | Format-Table
Write-Host "Logs: Get-Content $Ruta\api.log -Tail 30   ·   Get-Content C:\caddy\caddy.log -Tail 30" -ForegroundColor Green
