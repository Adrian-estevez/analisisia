# Instalador de Picks Fútbol para Windows
# Instala Python (si falta), descarga la app, guarda tus claves gratuitas y crea un acceso directo.
$ErrorActionPreference = 'Continue'   # los avisos de pip/python por stderr no deben cortar el script
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo       = 'https://github.com/Adrian-estevez/analisisia/archive/refs/heads/main.zip'
$PyVersion  = '3.12.8'
$PyUrl      = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-amd64.exe"
$Destino    = Join-Path $env:USERPROFILE 'PicksFutbol'

function Paso($n, $t) { Write-Host ""; Write-Host "[$n/4] $t" -ForegroundColor Green }
function Ok($t)  { Write-Host "    OK  $t" -ForegroundColor Gray }
function Aviso($t) { Write-Host "    !   $t" -ForegroundColor Yellow }

function Recargar-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}

function Probar-Python($exe, $pre) {
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { return $false }
    try {
        $out = & $exe @pre -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$out" -match '^3\.(\d+)$' -and [int]$Matches[1] -ge 9)
    } catch { return $false }
}

function Buscar-Python {
    # Busca un Python 3.9+ que funcione (ignora el acceso falso de Microsoft Store)
    $cands = @(@{exe = 'py'; pre = @('-3')}, @{exe = 'python'; pre = @()})
    foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
                     "$env:ProgramFiles\Python312\python.exe", "$env:ProgramFiles\Python313\python.exe")) {
        $cands += @{exe = $p; pre = @()}
    }
    foreach ($c in $cands) {
        if (Probar-Python $c.exe $c.pre) { $script:PyExe = $c.exe; $script:PyPre = $c.pre; return $true }
    }
    return $false
}

function Py {
    $pre = $script:PyPre
    & $script:PyExe @pre @args
}

Write-Host "=============================================" -ForegroundColor Green
Write-Host "   Instalador de Picks Fútbol" -ForegroundColor Green
Write-Host "=============================================" -ForegroundColor Green

try {
    # 1) Python ------------------------------------------------------------
    Paso 1 'Python'
    if (Buscar-Python) {
        Ok ("Ya tienes Python: " + (Py --version))
    } else {
        $instalado = $false
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host '    Instalando Python con winget (puede tardar un par de minutos)...'
            try {
                winget install --id Python.Python.3.12 -e --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Host
                $instalado = $true
            } catch { Aviso 'winget no pudo instalarlo; pruebo con el instalador oficial.' }
        }
        Recargar-Path
        if (-not (Buscar-Python)) {
            $tmp = Join-Path $env:TEMP "python-$PyVersion.exe"
            Write-Host "    Descargando Python $PyVersion de python.org..."
            Invoke-WebRequest -Uri $PyUrl -OutFile $tmp -UseBasicParsing -ErrorAction Stop
            Write-Host '    Instalando (sin ventanas)...'
            $p = Start-Process -FilePath $tmp -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_launcher=1', 'Include_pip=1' -Wait -PassThru
            if ($p.ExitCode -ne 0) { throw "El instalador de Python terminó con el código $($p.ExitCode)." }
            Recargar-Path
            [void](Buscar-Python)
        }
        if (-not $script:PyExe) { throw 'No he podido instalar Python. Instálalo a mano desde https://www.python.org/downloads/ marcando "Add python.exe to PATH" y vuelve a ejecutar este instalador.' }
        Ok ("Python instalado: " + (Py --version))
    }

    # 2) La app -------------------------------------------------------------
    Paso 2 'Descargando la app desde GitHub'
    $aqui = $PSScriptRoot
    $cfgPath = Join-Path $Destino 'config.ini'
    $claves = @{}
    if (Test-Path $cfgPath) {           # conserva tus claves de una instalación anterior
        foreach ($l in (Get-Content $cfgPath -Encoding UTF8)) {
            if ($l -match '^\s*(clave_football_data|clave_odds_api)\s*=\s*(\S+)\s*$') { $claves[$Matches[1]] = $Matches[2] }
        }
    }
    $zip = Join-Path $env:TEMP 'picksfutbol.zip'
    $tmpdir = Join-Path $env:TEMP 'picksfutbol_tmp'
    try {
        Invoke-WebRequest -Uri $Repo -OutFile $zip -UseBasicParsing -ErrorAction Stop
        if (Test-Path $tmpdir) { Remove-Item $tmpdir -Recurse -Force }
        Expand-Archive -Path $zip -DestinationPath $tmpdir -Force -ErrorAction Stop
        $src = Get-ChildItem $tmpdir -Directory | Select-Object -First 1
        New-Item -ItemType Directory -Force -Path $Destino | Out-Null
        if (Test-Path (Join-Path $Destino 'web')) { Remove-Item (Join-Path $Destino 'web') -Recurse -Force }
        if (Test-Path (Join-Path $Destino 'cache')) { Remove-Item (Join-Path $Destino 'cache') -Recurse -Force }
        Copy-Item -Path (Join-Path $src.FullName '*') -Destination $Destino -Recurse -Force -ErrorAction Stop
        Ok "App descargada en $Destino"
    } catch {
        if (Test-Path (Join-Path $aqui 'app.py')) {
            Aviso 'No pude descargarla de GitHub; uso la copia de esta carpeta.'
            New-Item -ItemType Directory -Force -Path $Destino | Out-Null
            if ($aqui -ne $Destino) { Copy-Item -Path (Join-Path $aqui '*') -Destination $Destino -Recurse -Force -ErrorAction Stop }
        } else { throw "No he podido descargar la app de GitHub: $($_.Exception.Message)" }
    }

    # 3) Claves gratuitas ----------------------------------------------------
    Paso 3 'Claves gratuitas de datos'
    function Poner-Clave($nombre, $valor) {
        $txt = Get-Content $cfgPath -Raw -Encoding UTF8
        $txt = [regex]::Replace($txt, "(?m)^\s*$nombre\s*=.*$", "$nombre = $valor")
        [IO.File]::WriteAllText($cfgPath, $txt, (New-Object System.Text.UTF8Encoding $false))
    }
    foreach ($k in $claves.Keys) { Poner-Clave $k $claves[$k] }
    $pedir = @(
        @{k = 'clave_football_data'; t = 'football-data.org (partidos y clasificaciones)'; u = 'https://www.football-data.org/client/register'},
        @{k = 'clave_odds_api'; t = 'The Odds API (cuotas de las casas)'; u = 'https://the-odds-api.com/#get-access'}
    )
    foreach ($c in $pedir) {
        if ($claves[$c.k]) { Ok "Ya tienes la clave de $($c.t)"; continue }
        Write-Host ""
        Write-Host "    Clave de $($c.t)" -ForegroundColor White
        Write-Host "    Es gratis: te registras con tu email y te la mandan al momento."
        $r = Read-Host '    ¿Abro la página de registro en el navegador? (S/N)'
        if ($r -match '^[sSyY]') { Start-Process $c.u }
        $v = Read-Host '    Pega aquí la clave (o pulsa Enter para dejarlo para luego)'
        $v = "$v".Trim()
        if ($v) { Poner-Clave $c.k $v; Ok 'Clave guardada' } else { Aviso 'Sin clave: puedes ponerla más tarde en config.ini' }
    }

    # 4) Acceso directo -------------------------------------------------------
    Paso 4 'Acceso directo en el escritorio'
    $escritorio = [Environment]::GetFolderPath('Desktop')
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path $escritorio 'Picks Futbol.lnk'))
    $lnk.TargetPath = Join-Path $Destino 'Abrir Picks Futbol.bat'
    $lnk.WorkingDirectory = $Destino
    $lnk.IconLocation = "$env:SystemRoot\System32\shell32.dll,13"
    $lnk.Description = 'Analizador de partidos de fútbol'
    $lnk.Save()
    if (-not (Test-Path (Join-Path $Destino 'Abrir Picks Futbol.bat'))) { throw "Falta 'Abrir Picks Futbol.bat' en $Destino." }
    Ok "Acceso directo 'Picks Futbol' creado en el escritorio"

    Write-Host ""
    Write-Host "=============================================" -ForegroundColor Green
    Write-Host "   Todo listo." -ForegroundColor Green
    Write-Host "   Abre la app con el icono 'Picks Futbol' del escritorio." -ForegroundColor Green
    Write-Host "=============================================" -ForegroundColor Green
    $r = Read-Host '¿Quieres abrirla ahora? (S/N)'
    if ($r -match '^[sSyY]') { Start-Process -FilePath (Join-Path $Destino 'Abrir Picks Futbol.bat') -WorkingDirectory $Destino }
} catch {
    Write-Host ""
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Haz una captura de esta ventana y mándasela a Claude.' -ForegroundColor Yellow
    exit 1
}
