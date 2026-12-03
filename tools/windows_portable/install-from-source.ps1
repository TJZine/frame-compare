Param(
  [Parameter(Mandatory = $false)]
  [string]$ManifestPath = (Join-Path $PSScriptRoot "manifest.windows-x64.json"),

  [Parameter(Mandatory = $false)]
  [string]$OutDir = "",

  [Parameter(Mandatory = $false)]
  [string]$CacheDir = "",

  [Parameter(Mandatory = $false)]
  [Alias("SkipSync")]
  [switch]$SkipPythonInstall,

  [ValidateSet("Move", "Leave")]
  [string]$UserData = "Move"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

if ($PSVersionTable.PSVersion.Major -lt 7) {
  throw "PowerShell 7 or newer is required to build Frame Compare from source. Run this installer with pwsh or install PowerShell 7, then rerun install.cmd."
}

function Assert-LastExitCode([string]$Label) {
  if ($LASTEXITCODE -ne 0) {
    throw "$Label failed with exit code $LASTEXITCODE"
  }
}

function Resolve-FullPath([string]$PathValue, [string]$BaseDir) {
  if ([System.IO.Path]::IsPathRooted($PathValue)) {
    return [System.IO.Path]::GetFullPath($PathValue)
  }
  return [System.IO.Path]::GetFullPath((Join-Path $BaseDir $PathValue))
}

function Update-ProcessPathFromRegistry() {
  $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
  $user = [Environment]::GetEnvironmentVariable("Path", "User")
  if ($null -eq $machine) { $machine = "" }
  if ($null -eq $user) { $user = "" }
  $env:Path = @($machine, $user) -join ";"
}

function Add-ToProcessPathIfMissing([string]$CandidateDir) {
  if ([string]::IsNullOrWhiteSpace($CandidateDir)) {
    return
  }
  if (!(Test-Path -LiteralPath $CandidateDir)) {
    return
  }
  if ($env:Path -like "*$CandidateDir*") {
    return
  }
  $env:Path = "$CandidateDir;$env:Path"
}

function Get-UserScriptsDir([string]$PythonExe) {
  try {
    $scripts = & $PythonExe -c "import sysconfig; print(sysconfig.get_path('scripts', scheme='nt_user'))"
    if ($LASTEXITCODE -ne 0) {
      return $null
    }
    if ([string]::IsNullOrWhiteSpace($scripts)) {
      return $null
    }
    return $scripts.Trim()
  } catch {
    return $null
  }
}

function Ensure-UvOnPath() {
  if (Get-Command uv -ErrorAction SilentlyContinue) {
    return
  }

  Write-Host "uv not found on PATH. Attempting automatic install..."

  if (Get-Command winget -ErrorAction SilentlyContinue) {
    $wingetIds = @(
      "astral-sh.uv",
      "AstralSh.uv",
      "astral.uv",
      "Astral.uv"
    )

    foreach ($wingetId in $wingetIds) {
      Write-Host "Attempting uv install via winget id '$wingetId'..."
      & winget install --id $wingetId -e --source winget --accept-source-agreements --accept-package-agreements
      if ($LASTEXITCODE -eq 0) {
        Write-Host "winget install succeeded with id '$wingetId'."
        Update-ProcessPathFromRegistry
        $wingetLinks = Join-Path $env:LOCALAPPDATA "Microsoft\\WinGet\\Links"
        Add-ToProcessPathIfMissing -CandidateDir $wingetLinks
        break
      }
      Write-Host "winget install failed for id '$wingetId' (exit code $LASTEXITCODE)."
    }
  } else {
    Write-Host "winget not found; skipping winget uv install attempts."
  }

  if (!(Get-Command uv -ErrorAction SilentlyContinue)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
      Write-Host "Attempting uv install via py -m pip install --user uv..."
      & py -m pip install --user uv
      if ($LASTEXITCODE -eq 0) {
        Write-Host "pip install via py succeeded."
        Update-ProcessPathFromRegistry
        $userScripts = Get-UserScriptsDir -PythonExe "py"
        Add-ToProcessPathIfMissing -CandidateDir $userScripts
      } else {
        Write-Host "pip install via py failed (exit code $LASTEXITCODE)."
      }
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
      Write-Host "Attempting uv install via python -m pip install --user uv..."
      & python -m pip install --user uv
      if ($LASTEXITCODE -eq 0) {
        Write-Host "pip install via python succeeded."
        Update-ProcessPathFromRegistry
        $userScripts = Get-UserScriptsDir -PythonExe "python"
        Add-ToProcessPathIfMissing -CandidateDir $userScripts
      } else {
        Write-Host "pip install via python failed (exit code $LASTEXITCODE)."
      }
    } else {
      Write-Host "Neither py nor python was found; skipping pip-based uv install attempts."
    }
  }

  if (!(Get-Command uv -ErrorAction SilentlyContinue)) {
    throw @"
uv is still not available on PATH.
Try one of the following commands, then re-run install.cmd:
  winget install --id astral-sh.uv -e --source winget
  py -m pip install --user uv
Docs: https://docs.astral.sh/uv/getting-started/installation/
"@
  }
}

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
  throw "install-from-source.ps1 is supported on Windows only."
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..\\..")).Path
$buildScript = Join-Path $PSScriptRoot "build_portable.ps1"
if (!(Test-Path -LiteralPath $buildScript)) {
  throw "Build script not found: $buildScript"
}

if ([string]::IsNullOrWhiteSpace($OutDir)) {
  $OutDir = Join-Path $repoRoot ("dist\frame-compare-portable-win-x64-" + [DateTime]::UtcNow.ToString("yyyyMMdd-HHmmss") + "Z")
}
if ([string]::IsNullOrWhiteSpace($CacheDir)) {
  $CacheDir = Join-Path $repoRoot ".portable_cache"
}

$manifestFullPath = Resolve-FullPath -PathValue $ManifestPath -BaseDir $repoRoot
$outDirFullPath = Resolve-FullPath -PathValue $OutDir -BaseDir $repoRoot
$cacheDirFullPath = Resolve-FullPath -PathValue $CacheDir -BaseDir $repoRoot

if (!(Test-Path -LiteralPath $manifestFullPath)) {
  throw "Manifest not found: $manifestFullPath"
}

# The pre-build read protects the output boundary. Activation reads the pointer again
# after the build, under the same lock, for migration and rollback.
. (Join-Path $PSScriptRoot "portable_activation.ps1")
$stateDirectory = Get-PortableStateDirectory
$pointerPath = Join-Path $stateDirectory "config.json"
$outDirFullPath = ConvertTo-PortableBundlePath $outDirFullPath
Assert-NoReparsePointAncestor -Path $outDirFullPath -Label "New bundle"
Assert-PortableBundleOutsideRegistration -BundleRoot $outDirFullPath -StateDirectory $stateDirectory
$activationLock = Open-PortableActivationLock -StateDirectory $stateDirectory
try {
  Assert-NoPendingPortableMigration -StateDirectory $stateDirectory
  Assert-NoReparsePointAncestor -Path $pointerPath -Label "Install state"
  $null = Get-PreviousPortableBundle -PointerBytes (Read-OptionalPortableFile $pointerPath) -BundleRoot $outDirFullPath -PointerPath $pointerPath -UserData $UserData
  Push-Location -LiteralPath $repoRoot
  try {
    Update-ProcessPathFromRegistry
    Ensure-UvOnPath
    if (-not $SkipPythonInstall) {
      Write-Host "Installing Python 3.13 for the portable build..."
      uv python install 3.13
      Assert-LastExitCode -Label "uv python install 3.13"
    }

    Write-Host "Building portable bundle..."
    & $buildScript -ManifestPath $manifestFullPath -OutDir $outDirFullPath -CacheDir $cacheDirFullPath -RepoRoot $repoRoot
    if ($null -eq $LASTEXITCODE) { throw "build_portable.ps1 terminated unexpectedly." }
    Assert-LastExitCode -Label "build_portable.ps1"
    Assert-NoReparsePointAncestor -Path $outDirFullPath -Label "New bundle"
    $activationScript = Join-Path $outDirFullPath "portable_activation.ps1"
    Assert-NoReparsePointAncestor -Path $activationScript -Label "Bundle activation script"
    if (!(Test-Path -LiteralPath $activationScript -PathType Leaf)) {
      throw "Bundle activation script not found: $activationScript"
    }

    Write-Host "Installing shim from built bundle..."
    . $activationScript
    Invoke-PortableActivation -BundleRoot $outDirFullPath -StateDirectory $stateDirectory -UserData $UserData -ActivationLock $activationLock
  } finally {
    Pop-Location
  }
} finally {
  $activationLock.Dispose()
}

Write-Host "Source install complete."
