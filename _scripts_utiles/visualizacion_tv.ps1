<#
.SYNOPSIS
    Pone la Visualizacion de COJOsw en la TV de un puesto con dos pantallas
    (monitor vertical del puesto + TV por la segunda salida HDMI), y la
    mantiene ahi.

.DESCRIPTION
    El jaleo de siempre era este: el navegador abre la ventana donde le da la
    gana (casi siempre en el monitor del puesto, tapandolo), hay que
    arrastrarla a la TV y pulsar F11, y en cuanto la TV se apaga o cambia de
    entrada Windows la "pierde" y la devuelve encima del puesto.

    Este script lo hace solo:
      - Busca la TV: la pantalla en horizontal (el puesto esta en vertical).
      - Abre la Visualizacion en ESA pantalla, a pantalla completa, sin barras.
        Usa un perfil de navegador propio, separado del del puesto: asi es otro
        proceso, el navegador respeta la posicion que se le pide y no se mezcla
        con la ventana de la app del puesto.
      - Se queda vigilando (cada 15 s, sin consumir nada):
          * TV desconectada/apagada -> cierra la Visualizacion, para que no
            caiga encima del puesto.
          * TV de vuelta o pantallas cambiadas -> la vuelve a abrir en la TV.
          * Alguien la cierra -> la vuelve a abrir.
          * Servidor sin responder -> espera a que conteste antes de abrir.

    No necesita administrador ni el codigo de la app: es un solo fichero que se
    copia al PC del puesto (USB o carpeta compartida).

.EXAMPLE
    # Una vez, en el PC del puesto (doble clic no vale: boton derecho ->
    # "Ejecutar con PowerShell", o desde una consola):
    powershell -ExecutionPolicy Bypass -File .\visualizacion_tv.ps1 -Instalar

    Deja:
      - Arranque automatico al iniciar sesion en Windows.
      - Un icono "Visualizacion TV" en el escritorio. Si algun dia la TV se
        descoloca, doble clic en ese icono y se recoloca sola.

.EXAMPLE
    # Servidor en otra IP, o fijar un bono concreto en la TV:
    .\visualizacion_tv.ps1 -Instalar -Servidor "http://192.168.50.1:5001"
    .\visualizacion_tv.ps1 -Instalar -Ruta "/visualizacion/NOMBRE_DEL_BONO"

.EXAMPLE
    # Quitarlo todo (accesos directos y vigilante):
    .\visualizacion_tv.ps1 -Desinstalar

.NOTES
    Requisitos en Windows (Win + P): "Extender", no "Duplicar". Y el monitor
    vertical del puesto como PANTALLA PRINCIPAL: la app del puesto se abre en
    la principal. Registro en %LOCALAPPDATA%\COJOsw\visualizacion_tv.log
#>

[CmdletBinding()]
param(
    # Origen de la app, igual que en configurar_pc_puesto.ps1.
    [string]$Servidor = "http://192.168.50.1:5001",

    # Pagina a mostrar en la TV.
    [string]$Ruta = "/visualizacion",

    # Copiar el script a este PC, crear arranque automatico + icono, y arrancar.
    [switch]$Instalar,

    # Quitar accesos directos, cerrar la Visualizacion y parar el vigilante.
    [switch]$Desinstalar,

    # Segundos entre comprobaciones.
    [int]$Intervalo = 15,

    # Zoom de la ventana de la TV. Las TV suelen venir con el zoom de Windows
    # al 150 %, y entonces la pagina "ve" menos de 1400 px de ancho y pone los
    # dos bonos uno encima del otro en vez de lado a lado. -1 = automatico:
    # que la pagina vea unos 1920 px de ancho (100 % en una TV Full HD, 200 %
    # en una 4K). 1 = 100 %. 0 = dejar el de Windows. Solo afecta a esta ventana.
    [double]$Escala = -1
)

$ErrorActionPreference = 'Stop'

$carpeta  = Join-Path $env:LOCALAPPDATA 'COJOsw'
$perfil   = Join-Path $carpeta 'perfil_visualizacion_tv'
$registro = Join-Path $carpeta 'visualizacion_tv.log'
$copia    = Join-Path $carpeta 'visualizacion_tv.ps1'
$nombreAcceso = 'Visualizacion TV'
$url = $Servidor.TrimEnd('/') + $Ruta

if (-not (Test-Path $carpeta)) { New-Item -ItemType Directory -Path $carpeta | Out-Null }

function Write-Registro([string]$texto) {
    $linea = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $texto
    Write-Host $linea
    try {
        if ((Test-Path $registro) -and (Get-Item $registro).Length -gt 1MB) {
            Move-Item $registro "$registro.1" -Force
        }
        Add-Content -Path $registro -Value $linea -Encoding UTF8
    } catch { }
}

# --- Pantallas ---------------------------------------------------------------
# Se preguntan a Windows en cada vuelta (EnumDisplayMonitors), no con
# System.Windows.Forms.Screen: esa guarda la lista la primera vez y no se
# entera de que la TV se ha apagado o vuelto a encender.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class CojoPantallas {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    public struct MONITORINFO { public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }

    delegate bool MonitorEnumProc(IntPtr hMon, IntPtr hdc, ref RECT r, IntPtr data);

    [DllImport("user32.dll")]
    static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr clip, MonitorEnumProc cb, IntPtr data);

    [DllImport("user32.dll")]
    static extern bool GetMonitorInfo(IntPtr hMon, ref MONITORINFO mi);

    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();

    // Cada pantalla: { izquierda, arriba, ancho, alto, esPrincipal(0/1) }
    public static List<int[]> Listar() {
        List<int[]> lista = new List<int[]>();
        MonitorEnumProc cb = delegate(IntPtr h, IntPtr hdc, ref RECT r, IntPtr d) {
            MONITORINFO mi = new MONITORINFO();
            mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
            if (GetMonitorInfo(h, ref mi)) {
                lista.Add(new int[] {
                    mi.rcMonitor.Left, mi.rcMonitor.Top,
                    mi.rcMonitor.Right - mi.rcMonitor.Left,
                    mi.rcMonitor.Bottom - mi.rcMonitor.Top,
                    (mi.dwFlags & 1) != 0 ? 1 : 0 });
            }
            return true;
        };
        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, cb, IntPtr.Zero);
        GC.KeepAlive(cb);
        return lista;
    }
}
'@
# Coordenadas reales en pixeles aunque alguna pantalla tenga zoom (125 %...).
[void][CojoPantallas]::SetProcessDPIAware()

function Get-Pantallas {
    @([CojoPantallas]::Listar() | ForEach-Object {
        [pscustomobject]@{ X = $_[0]; Y = $_[1]; Ancho = $_[2]; Alto = $_[3]; Principal = ($_[4] -eq 1) }
    })
}

function Get-PantallaTV($pantallas) {
    # Con una sola pantalla no hay TV (o esta apagada/desenchufada).
    if ($pantallas.Count -lt 2) { return $null }
    # La TV es la horizontal; el puesto esta en vertical. Si hay varias
    # horizontales, la mas grande.
    $horizontales = @($pantallas | Where-Object { $_.Ancho -gt $_.Alto } |
                      Sort-Object { $_.Ancho * $_.Alto } -Descending)
    if ($horizontales.Count -gt 0) { return $horizontales[0] }
    # Ninguna horizontal: la que no es principal.
    return ($pantallas | Where-Object { -not $_.Principal } | Select-Object -First 1)
}

function Get-Firma($pantallas) {
    ($pantallas | Sort-Object X, Y | ForEach-Object { '{0},{1},{2}x{3},{4}' -f $_.X, $_.Y, $_.Ancho, $_.Alto, $_.Principal }) -join ' | '
}

# --- Navegador ---------------------------------------------------------------
function Get-Navegador {
    @(
        "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
        "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
        "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe",
        "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
        "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}

# Solo los procesos con NUESTRO perfil: la app del puesto no se toca nunca.
function Get-ProcesosTV {
    @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe' OR Name='msedge.exe'" |
      Where-Object { $_.CommandLine -and $_.CommandLine.Contains($perfil) })
}

function Close-VisualizacionTV {
    foreach ($p in Get-ProcesosTV) {
        try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch { }
    }
    # Que el navegador suelte el perfil antes de volver a abrirlo.
    for ($i = 0; $i -lt 10 -and (Get-ProcesosTV).Count -gt 0; $i++) { Start-Sleep -Milliseconds 500 }
}

function Test-Servidor {
    try {
        $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5
        return ($r.StatusCode -lt 500)
    } catch {
        return $false
    }
}

function Open-VisualizacionTV($tv) {
    $exe = Get-Navegador
    if (-not $exe) { Write-Registro 'No hay Chrome ni Edge en este PC.'; return }

    # Ventana pequena en el centro de la TV: --kiosk la pone a pantalla
    # completa en la pantalla donde cae. Centrada, cae en la TV aunque el
    # navegador haga la cuenta con otro zoom.
    $x = $tv.X + [int]($tv.Ancho / 2) - 400
    $y = $tv.Y + [int]($tv.Alto / 2) - 300

    $argumentos = @(
        "--user-data-dir=`"$perfil`"",
        "--app=$url",
        "--window-position=$x,$y",
        '--window-size=800,600',
        '--kiosk',
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-session-crashed-bubble',
        '--noerrdialogs',
        '--disable-features=Translate'
    )
    $zoom = $Escala
    if ($zoom -lt 0) { $zoom = [math]::Max(1, [math]::Round($tv.Ancho / 1920, 2)) }
    if ($zoom -gt 0) {
        $argumentos += '--force-device-scale-factor=' + $zoom.ToString([Globalization.CultureInfo]::InvariantCulture)
    }
    $argumentos = $argumentos -join ' '

    Start-Process -FilePath $exe -ArgumentList $argumentos
    Write-Registro ("Visualizacion abierta en la TV ({0}x{1} en {2},{3}) con {4}" -f $tv.Ancho, $tv.Alto, $tv.X, $tv.Y, (Split-Path $exe -Leaf))
    if ($tv.Principal) {
        Write-Registro 'AVISO: la TV es la pantalla principal. La app del puesto se abrira tambien en la TV: pon el monitor vertical como principal (Configuracion de pantalla).'
    }
}

# --- Instalar / desinstalar --------------------------------------------------
function New-Acceso($ruta) {
    $shell = New-Object -ComObject WScript.Shell
    $a = $shell.CreateShortcut($ruta)
    $a.TargetPath = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
    $a.Arguments = $argsVigilante
    $a.WorkingDirectory = $carpeta
    $a.Description = 'COJOsw - Visualizacion en la TV (doble clic para recolocarla)'
    $a.IconLocation = "$env:WINDIR\System32\imageres.dll,186"
    $a.Save()
}

$argsVigilante = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$copia`" -Servidor `"$Servidor`" -Ruta `"$Ruta`" -Escala " +
                 $Escala.ToString([Globalization.CultureInfo]::InvariantCulture)

$accesoInicio     = Join-Path ([Environment]::GetFolderPath('Startup')) "$nombreAcceso.lnk"
$accesoEscritorio = Join-Path ([Environment]::GetFolderPath('Desktop')) "$nombreAcceso.lnk"

function Stop-Vigilantes {
    Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and $_.CommandLine.Contains('visualizacion_tv.ps1') } |
        ForEach-Object { try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch { } }
}

if ($Desinstalar) {
    Stop-Vigilantes
    Close-VisualizacionTV
    Remove-Item $accesoInicio, $accesoEscritorio -ErrorAction SilentlyContinue
    Write-Host 'Quitado: ya no se abre sola la Visualizacion en la TV.' -ForegroundColor Cyan
    exit 0
}

if ($Instalar) {
    if ($PSCommandPath -ne $copia) { Copy-Item -Path $PSCommandPath -Destination $copia -Force }
    New-Acceso $accesoInicio
    New-Acceso $accesoEscritorio
    Write-Host ''
    Write-Host '=== Visualizacion en la TV ===' -ForegroundColor Cyan
    Write-Host "  Pagina:    $url"
    Write-Host "  [OK] Arranca sola al iniciar sesion en Windows" -ForegroundColor Green
    Write-Host "  [OK] Icono '$nombreAcceso' en el escritorio (doble clic = recolocar)" -ForegroundColor Green

    $p = Get-Pantallas
    $tv = Get-PantallaTV $p
    Write-Host ''
    Write-Host ("  Pantallas que ve Windows ahora: {0}" -f $p.Count)
    foreach ($s in $p) {
        $tipo = if ($s.Ancho -gt $s.Alto) { 'horizontal' } else { 'vertical' }
        $ppal = if ($s.Principal) { ' (PRINCIPAL)' } else { '' }
        Write-Host ("    - {0}x{1} {2}{3}" -f $s.Ancho, $s.Alto, $tipo, $ppal)
    }
    if (-not $tv) {
        Write-Host '  [--] Solo se ve una pantalla: enciende la TV y pulsa Win+P -> Extender.' -ForegroundColor Yellow
    } elseif ($tv.Principal) {
        Write-Host '  [--] La TV es la principal: marca el monitor vertical como principal.' -ForegroundColor Yellow
    }
    Write-Host ''

    # Reinstalar: fuera el vigilante viejo Y su ventana, que seguiria abierta
    # con las opciones de antes.
    Stop-Vigilantes
    Close-VisualizacionTV
    Start-Process -FilePath "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe" `
        -ArgumentList $argsVigilante -WindowStyle Hidden
    Write-Host 'Arrancado. En unos segundos sale la Visualizacion en la TV.' -ForegroundColor Cyan
    exit 0
}

# --- Vigilar -----------------------------------------------------------------
# Un solo vigilante por sesion. Si ya hay uno (doble clic en el icono con
# todo funcionando), esto es "recolocar": se cierra la ventana de la TV y el
# vigilante la vuelve a abrir en su sitio.
$mutex = New-Object System.Threading.Mutex($false, 'Local\COJOsw_VisualizacionTV')
$esElVigilante = $false
try { $esElVigilante = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $esElVigilante = $true }

if (-not $esElVigilante) {
    Write-Registro 'Recolocar: cierro la Visualizacion; el vigilante la vuelve a abrir en la TV.'
    Close-VisualizacionTV
    exit 0
}

Write-Registro "Vigilante arrancado. Pagina: $url"
$firmaAnterior = $null
$avisadoServidor = $false
$avisadoSinTV = $false

while ($true) {
    try {
        $pantallas = Get-Pantallas
        $firma = Get-Firma $pantallas
        $tv = Get-PantallaTV $pantallas
        $abierta = (Get-ProcesosTV).Count -gt 0

        if (-not $tv) {
            if (-not $avisadoSinTV) { Write-Registro "Sin TV (pantallas: $firma)."; $avisadoSinTV = $true }
            if ($abierta) {
                Write-Registro 'La TV ya no esta: cierro la Visualizacion para que no tape el puesto.'
                Close-VisualizacionTV
            }
        }
        else {
            $avisadoSinTV = $false
            $cambio = ($null -ne $firmaAnterior -and $firma -ne $firmaAnterior)
            if ($abierta -and $cambio) {
                Write-Registro "Han cambiado las pantallas ($firma): recoloco."
                Close-VisualizacionTV
                $abierta = $false
            }
            if (-not $abierta) {
                if (Test-Servidor) {
                    $avisadoServidor = $false
                    Open-VisualizacionTV $tv
                } elseif (-not $avisadoServidor) {
                    Write-Registro "El servidor no contesta en $url; reintento cada $Intervalo s."
                    $avisadoServidor = $true
                }
            }
        }
        $firmaAnterior = $firma
    }
    catch {
        Write-Registro ("Error: {0}" -f $_.Exception.Message)
    }
    Start-Sleep -Seconds $Intervalo
}
