# Lanzador de Windows del Panel Uso de Tokens AI (compatible con PowerShell 5.1 y 7).
# Guardado como UTF-8 con BOM: sin BOM, PowerShell 5.1 lee el archivo como ANSI y
# rompe los acentos de los mensajes.
param(
    [ValidateSet("start", "start-bg", "stop", "install-desktop", "install-startup", "uninstall-startup")]
    [string]$Action = "start",
    # Vacío = distro predeterminada de WSL
    [string]$Distro = "",
    [ValidateRange(1, 65535)]
    [int]$Port = 8080
)

$ErrorActionPreference = "Stop"

$PortGiven = $PSBoundParameters.ContainsKey("Port")
$ProjectDir = Split-Path -Parent $PSScriptRoot
$Url = "http://localhost:$Port/"
$LogPath = Join-Path $ProjectDir ".cache\server.log"
$Title = "Panel Uso de Tokens AI"
$DistroLabel = if ($Distro) { $Distro } else { "distro predeterminada" }

function Convert-ToWslPath([string]$WinPath) {
    # Conversión local (sin wslpath): leer la salida de wsl.exe en PowerShell 5.1
    # usa la página de códigos OEM y estropea rutas con acentos.
    $resolved = (Resolve-Path -LiteralPath $WinPath).ProviderPath
    if ($resolved -match '^([A-Za-z]):\\(.*)$') {
        return "/mnt/" + $Matches[1].ToLowerInvariant() + "/" + ($Matches[2] -replace '\\', '/')
    }
    if ($resolved -match '^\\\\wsl(?:\$|\.localhost)\\[^\\]+\\(.*)$') {
        return "/" + ($Matches[1] -replace '\\', '/')
    }
    throw "Ruta no compatible con WSL: $resolved"
}

function Show-Message([string]$Text, [bool]$IsError = $false) {
    Add-Type -AssemblyName System.Windows.Forms
    $icon = if ($IsError) {
        [System.Windows.Forms.MessageBoxIcon]::Error
    } else {
        [System.Windows.Forms.MessageBoxIcon]::Information
    }
    [System.Windows.Forms.MessageBox]::Show(
        $Text, $Title, [System.Windows.Forms.MessageBoxButtons]::OK, $icon
    ) | Out-Null
}

# Argumentos de wsl.exe. Con -e no interviene ningún shell: la ruta del script
# viaja como un único argumento, así que espacios, $, ` o ; en la ruta no se
# interpretan (antes se armaba un "bash -c" que se rompía y era inyectable).
function Get-WslArgs([string]$CtlAction) {
    $wslArgs = @()
    if ($Distro) { $wslArgs += @("-d", $Distro) }
    $ctlScript = (Convert-ToWslPath $ProjectDir) + "/scripts/panel-ctl.sh"
    return $wslArgs + @("-e", "env", "PORT=$Port", "bash", $ctlScript, $CtlAction)
}

# Start-Process une -ArgumentList con espacios SIN comillas (5.1 y 7), así que
# se construye una sola línea con las comillas de Windows. Las rutas de Linux no
# contienen comillas dobles ni terminan en barra invertida.
function Join-WinArgs([string[]]$ArgList) {
    $quoted = foreach ($a in $ArgList) {
        if ($a -eq "" -or $a -match '[\s"]') { '"' + ($a -replace '"', '\"') + '"' } else { $a }
    }
    return ($quoted -join " ")
}

function Invoke-WslCtl([string]$CtlAction) {
    # En 5.1, con ErrorActionPreference=Stop, cualquier línea en stderr de un
    # comando nativo redirigido con 2>&1 se vuelve un error terminante.
    $ErrorActionPreference = "Continue"
    $wslArgs = Get-WslArgs $CtlAction
    $output = & wsl.exe @wslArgs 2>&1 | Out-String
    return @{ Code = $LASTEXITCODE; Output = $output.Trim() }
}

function Test-PanelReady {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/status" -UseBasicParsing -TimeoutSec 2
        # Comprobar que es este panel y no otro servicio en el mismo puerto
        return ($resp.StatusCode -eq 200 -and $resp.Content -match '"snapshots"')
    } catch {
        return $false
    }
}

function Find-AlternativePort {
    # Si 8080 está bloqueado por otro servicio, prueba 8081..8085
    foreach ($p in ($Port..($Port + 5))) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$p/api/status" -UseBasicParsing -TimeoutSec 1
            if ($resp.StatusCode -eq 200 -and $resp.Content -match '"snapshots"') {
                return $p
            }
        } catch {}
    }
    return $null
}

function Start-PanelServer {
    if (Test-PanelReady) { return @{ Ok = $true } }

    # Si el panel ya está corriendo en otro puerto cercano
    $alt = Find-AlternativePort
    if ($alt) {
        $script:Port = $alt
        $script:Url = "http://localhost:$alt/"
        return @{ Ok = $true }
    }

    # "run" deja el servidor en primer plano dentro de un wsl.exe oculto que
    # sigue vivo al cerrar este script: mientras exista, WSL no apaga la distro
    # por inactividad (con nohup/setsid sin un wsl.exe abierto, podía matarlo).
    $proc = Start-Process -FilePath "wsl.exe" -ArgumentList (Join-WinArgs (Get-WslArgs "run")) `
        -WindowStyle Hidden -PassThru
    $null = $proc.Handle  # en 5.1, sin tomar el handle, ExitCode queda vacío

    $deadline = (Get-Date).AddSeconds(45)  # el primer arranque de WSL puede tardar
    while ((Get-Date) -lt $deadline) {
        if (Test-PanelReady) { return @{ Ok = $true } }
        # Código 0 al salir = "ya estaba en marcha" (otro lanzador ganó la carrera): seguir esperando
        if ($proc.HasExited -and $proc.ExitCode -ne 0) {
            return @{ Ok = $false; Code = $proc.ExitCode }
        }
        Start-Sleep -Milliseconds 400
    }
    return @{ Ok = $false; Code = $null }
}

function Get-StartErrorText($Code) {
    if ($Code -eq 3) {
        return "El puerto $Port está ocupado por otro programa dentro de WSL.`nCierra ese programa o usa otro puerto."
    }
    if ($null -eq $Code) {
        return "El servidor no respondió a tiempo en http://localhost:$Port.`n" +
            "Puede que otro programa de Windows esté usando el puerto $Port.`n`nRegistro: $LogPath"
    }
    return "No se pudo iniciar el servidor en WSL ($DistroLabel), código $Code.`n`nRegistro: $LogPath"
}

function New-Shortcut([string]$ShortcutPath, [string]$TargetPath, [string]$Arguments, [string]$Description) {
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    if ($Arguments) { $sc.Arguments = $Arguments }
    $sc.WorkingDirectory = $ProjectDir
    $sc.Description = $Description
    $sc.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
    $sc.Save()
}

$DesktopLink = Join-Path ([Environment]::GetFolderPath("Desktop")) "Panel Uso de Tokens AI.lnk"
$StartupLink = Join-Path ([Environment]::GetFolderPath("Startup")) "Panel Uso de Tokens AI (Segundo plano).lnk"

try {
    switch ($Action) {
        "start" {
            $r = Start-PanelServer
            if ($r.Ok) {
                Start-Process $Url | Out-Null
            } else {
                Show-Message (Get-StartErrorText $r.Code) $true
                exit 1
            }
        }
        "start-bg" {
            if (-not (Start-PanelServer).Ok) { exit 1 }
        }
        "stop" {
            # "start" pudo abrir un panel que ya corría en un puerto cercano:
            # detener ese mismo, salvo que se haya pedido un puerto concreto
            if (-not $PortGiven -and -not (Test-PanelReady)) {
                $alt = Find-AlternativePort
                if ($alt) { $Port = $alt }
            }
            $r = Invoke-WslCtl "stop"
            if ($r.Code -eq 0) {
                $text = if ($r.Output -match "not running") { "El servidor no estaba en ejecución." } else { "Servidor detenido." }
                Show-Message $text $false
            } elseif ($r.Code -eq 4) {
                Show-Message "El panel está en ejecución pero no lo inició este lanzador (por ejemplo, start.sh).`nCiérralo desde la terminal donde se inició." $true
                exit 1
            } else {
                Show-Message "No se pudo detener el servidor en WSL ($DistroLabel).`n`n$($r.Output)" $true
                exit 1
            }
        }
        "install-desktop" {
            $vbs = Join-Path $ProjectDir "Abrir Panel AI.vbs"
            New-Shortcut $DesktopLink "wscript.exe" "`"$vbs`"" "Inicia y abre el Panel de Uso de Tokens AI"
            Write-Host "Acceso directo creado en el Escritorio: $DesktopLink"
        }
        "install-startup" {
            $bgVbs = Join-Path $ProjectDir "scripts\start-bg.vbs"
            New-Shortcut $StartupLink "wscript.exe" "`"$bgVbs`"" "Inicia en segundo plano el Panel de Uso de Tokens AI"
            Write-Host "Inicio automático activado en: $StartupLink"
        }
        "uninstall-startup" {
            if (Test-Path -LiteralPath $StartupLink) {
                Remove-Item -LiteralPath $StartupLink -Force
                Write-Host "Inicio automático desactivado: se eliminó $StartupLink"
            } else {
                Write-Host "El inicio automático no estaba activado."
            }
        }
    }
} catch {
    # La ventana está oculta: sin este aviso un error (wsl.exe ausente, ruta
    # no convertible...) fallaba en silencio.
    $msg = "Error: $($_.Exception.Message)"
    if ($Action -in @("start", "stop")) { Show-Message $msg $true } else { Write-Host $msg }
    exit 1
}
