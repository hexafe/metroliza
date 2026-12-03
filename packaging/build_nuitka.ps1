param(
    [string]$EntryPoint = "packaging/metroliza_package_entry.py",
    [string]$OutputName,
    [string]$IconPath = "$PSScriptRoot/metroliza_icon2.ico",
    [switch]$BundleCredentials,
    [string]$CredentialsPath = "",
    [ValidateSet('onefile', 'standalone')]
    [string]$Mode = 'onefile',
    [switch]$FastDev,
    [switch]$RequireNative,
    [switch]$EnableConsole,
    [switch]$AllowBrokenPdfParserBuild,
    [switch]$AllowMissingHeaderOcrBuild,
    [switch]$AllowMissingOznakBuild,
    [ValidateSet('user', 'benchmark')]
    [string]$BuildFlavor,
    [ValidateSet('auto', 'gcc', 'clang')]
    [string]$CompilerStrategy = 'auto',
    [switch]$AutoInstallCompiler,
    [switch]$OpenInstallHelp,
    [string]$OutputDirectory
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
$repoRoot = Split-Path -Parent $PSScriptRoot
$srcRoot = Join-Path $repoRoot 'src'
$pathSeparator = [System.IO.Path]::PathSeparator
if ([string]::IsNullOrWhiteSpace($env:PYTHONPATH)) {
    $env:PYTHONPATH = "$srcRoot$pathSeparator$repoRoot"
} elseif (-not ($env:PYTHONPATH -split [regex]::Escape($pathSeparator) | Where-Object { $_ -eq $srcRoot })) {
    $env:PYTHONPATH = "$srcRoot$pathSeparator$repoRoot$pathSeparator$env:PYTHONPATH"
}
# Build flavor: 'user' (default) never ships OpenVINO or other unused payload; 'benchmark' is the
# explicitly named dev/benchmark build that keeps OpenVINO. Child Python validators read the env var.
if ($PSBoundParameters.ContainsKey('BuildFlavor')) {
    $env:METROLIZA_BUILD_FLAVOR = $BuildFlavor
}
$resolvedBuildFlavor = if ([string]::IsNullOrWhiteSpace($env:METROLIZA_BUILD_FLAVOR)) { 'user' } else { $env:METROLIZA_BUILD_FLAVOR.Trim().ToLowerInvariant() }
if ($resolvedBuildFlavor -notin @('user', 'benchmark')) {
    throw "Unsupported METROLIZA_BUILD_FLAVOR '$resolvedBuildFlavor'; expected 'user' or 'benchmark'."
}
$env:METROLIZA_BUILD_FLAVOR = $resolvedBuildFlavor
$credentialsPathWasBound = $PSBoundParameters.ContainsKey('CredentialsPath')
$modeWasBound = $PSBoundParameters.ContainsKey('Mode')

if ($FastDev -and $modeWasBound -and $Mode -ne 'standalone') {
    throw '-FastDev is a compatibility alias for -Mode standalone. Do not combine it with -Mode onefile.'
}

if ($FastDev -and -not $modeWasBound) {
    $Mode = 'standalone'
}

if ($credentialsPathWasBound -and -not $BundleCredentials) {
    throw '-CredentialsPath no longer bundles credentials by itself. Re-run with -BundleCredentials -CredentialsPath <path> only for an explicitly approved release build.'
}

if ($BundleCredentials -and [string]::IsNullOrWhiteSpace($CredentialsPath)) {
    throw '-BundleCredentials requires -CredentialsPath <path>. Do not rely on an implicit credentials.json release default.'
}

$isWindowsHost = $env:OS -eq "Windows_NT"
$isMacOSHost = $false
$isLinuxHost = $false

if ($PSVersionTable.PSEdition -eq 'Core') {
    $macVar = Get-Variable -Name IsMacOS -ValueOnly -ErrorAction SilentlyContinue
    $linuxVar = Get-Variable -Name IsLinux -ValueOnly -ErrorAction SilentlyContinue

    $isMacOSHost = [bool]$macVar
    $isLinuxHost = [bool]$linuxVar
}

$compilerInstallConfig = @{
    Windows = @{
        PreferredCompiler = 'gcc'
        InstallUrl = 'https://www.msys2.org/'
        WingetId = 'MSYS2.MSYS2'
        WingetArgs = @(
            'install', '--id', 'MSYS2.MSYS2', '--exact', '--silent'
        )
        Guidance = @(
            'Install MSYS2 or another MinGW-w64 distribution that provides gcc/g++ on PATH.',
            'Inside MSYS2, install a MinGW-w64 toolchain such as mingw-w64-ucrt-x86_64-gcc.',
            'Ensure gcc/g++ are visible on PATH before invoking Nuitka.',
            'If GCC is unavailable, install LLVM/Clang and rerun with -CompilerStrategy clang.'
        )
    }
    Linux = @{
        PreferredCompiler = 'clang'
        AptPackages = @{ clang = @('clang', 'lld'); gcc = @('build-essential') }
        DnfPackages = @{ clang = @('clang', 'lld'); gcc = @('gcc', 'gcc-c++') }
        YumPackages = @{ clang = @('clang', 'lld'); gcc = @('gcc', 'gcc-c++') }
        ApkPackages = @{ clang = @('clang', 'lld'); gcc = @('build-base') }
        PacmanPackages = @{ clang = @('clang', 'lld'); gcc = @('base-devel') }
    }
    macOS = @{
        PreferredCompiler = 'clang'
        InstallUrl = 'https://developer.apple.com/xcode/resources/'
        BrewPackages = @{ clang = @('llvm'); gcc = @('gcc') }
        Guidance = @(
            'Install Xcode Command Line Tools (`xcode-select --install`) for Apple clang.',
            'If you prefer Homebrew-managed toolchains, install `llvm` or `gcc` and ensure the binaries are on PATH.'
        )
    }
}

function Invoke-CheckedPythonCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$FailureMessage
    )

    # Redirected Python output on Windows can use a legacy code page for paths.
    $previousPythonIOEncoding = $env:PYTHONIOENCODING
    try {
        $env:PYTHONIOENCODING = 'utf-8'
        python @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw $FailureMessage
        }
    } finally {
        $env:PYTHONIOENCODING = $previousPythonIOEncoding
    }
}

function Test-CommandAvailable {
    param(
        [Parameter(Mandatory = $true)]
        [string]$CommandName
    )

    return $null -ne (Get-Command $CommandName -ErrorAction SilentlyContinue)
}

function New-CompilerCandidate {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Name,
        [Parameter(Mandatory = $true)]
        [bool]$Available,
        [Parameter(Mandatory = $true)]
        [string]$Reason,
        [string]$Command = '',
        [string]$Version = '',
        [int]$Priority = 100,
        [string[]]$NuitkaArgs = @()
    )

    return [pscustomobject]@{
        Name = $Name
        Available = $Available
        Reason = $Reason
        Command = $Command
        Version = $Version
        Priority = $Priority
        NuitkaArgs = $NuitkaArgs
    }
}

function Get-CommandVersionText {
    param(
        [Parameter(Mandatory = $true)]
        [string]$CommandName,
        [string[]]$Arguments = @('--version')
    )

    $command = Get-Command $CommandName -ErrorAction SilentlyContinue
    if (-not $command) {
        return $null
    }

    $output = & $command.Source @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        return $null
    }

    return (($output | Select-Object -First 1) -as [string])
}

function Test-ClangToolchain {
    param(
        [switch]$WindowsMode
    )

    $commandsToTry = if ($WindowsMode) { @('clang-cl.exe', 'clang.exe', 'clang-cl', 'clang') } else { @('clang', 'clang++') }
    foreach ($commandName in $commandsToTry) {
        $versionLine = Get-CommandVersionText -CommandName $commandName
        if ($versionLine) {
            $reason = if ($WindowsMode) {
                "LLVM/clang is callable as a non-MSVC fallback for Windows Nuitka packaging"
            } else {
                "clang is callable and reports a version"
            }

            return New-CompilerCandidate -Name 'clang' -Available $true -Reason $reason -Command $commandName -Version $versionLine.Trim() -Priority ($(if ($WindowsMode) { 20 } else { 10 }))
        }
    }

    $reason = if ($WindowsMode) {
        'Neither clang-cl nor clang reported a usable version'
    } else {
        'clang was not found or did not return a version banner'
    }
    return New-CompilerCandidate -Name 'clang' -Available $false -Reason $reason -Priority ($(if ($WindowsMode) { 20 } else { 10 }))
}

function Test-GccToolchain {
    param(
        [switch]$WindowsMode
    )

    if (-not (Test-CommandAvailable -CommandName 'g++') -and -not (Test-CommandAvailable -CommandName 'gcc')) {
        return New-CompilerCandidate -Name 'gcc' -Available $false -Reason 'gcc/g++ were not found on PATH' -Priority ($(if ($WindowsMode) { 10 } else { 20 }))
    }

    $compilerVersion = Get-CommandVersionText -CommandName 'g++'
    if (-not $compilerVersion) {
        $compilerVersion = Get-CommandVersionText -CommandName 'gcc'
    }

    if ($compilerVersion) {
        $reason = if ($WindowsMode) {
            'gcc/g++ are callable; prefer MinGW-w64/GCC for this Windows Nuitka packaging path'
        } else {
            'gcc/g++ are callable and report a version'
        }

        return New-CompilerCandidate -Name 'gcc' -Available $true -Reason $reason -Command 'g++' -Version $compilerVersion.Trim() -Priority ($(if ($WindowsMode) { 10 } else { 20 }))
    }

    return New-CompilerCandidate -Name 'gcc' -Available $false -Reason 'gcc/g++ were found but did not return a healthy version banner' -Priority ($(if ($WindowsMode) { 10 } else { 20 }))
}

function Get-WindowsCompilerCandidates {
    return @(
        Test-GccToolchain -WindowsMode
        Test-ClangToolchain -WindowsMode
    )
}

function Get-PosixCompilerCandidates {
    $candidates = @(
        Test-ClangToolchain
        Test-GccToolchain
    )

    if ($isMacOSHost) {
        return $candidates | Sort-Object Priority, Name
    }

    $healthyClang = $candidates | Where-Object { $_.Name -eq 'clang' -and $_.Available }
    $healthyGcc = $candidates | Where-Object { $_.Name -eq 'gcc' -and $_.Available }
    if ($healthyGcc -and -not $healthyClang) {
        ($candidates | Where-Object { $_.Name -eq 'gcc' }).Priority = 10
        ($candidates | Where-Object { $_.Name -eq 'clang' }).Priority = 20
    }

    return $candidates | Sort-Object Priority, Name
}

function Resolve-PreferredCompiler {
    param(
        [Parameter(Mandatory = $true)]
        [pscustomobject[]]$Candidates,
        [Parameter(Mandatory = $true)]
        [string]$Strategy
    )

    $requested = $Strategy.ToLowerInvariant()
    $selectedCandidate = $null
    $selectionReason = ''

    if ($requested -eq 'auto') {
        $selectedCandidate = $Candidates | Where-Object { $_.Available } | Sort-Object Priority, Name | Select-Object -First 1
        if ($selectedCandidate) {
            $selectionReason = "Auto-selected the highest-priority healthy compiler for this platform ($($selectedCandidate.Name))."
        }
    } else {
        $selectedCandidate = $Candidates | Where-Object { $_.Name -eq $requested } | Select-Object -First 1
        if ($selectedCandidate -and $selectedCandidate.Available) {
            $selectionReason = "Explicit compiler strategy '$requested' was requested and that toolchain is healthy."
        } else {
            $selectedCandidate = $null
        }
    }

    return [pscustomobject]@{
        RequestedStrategy = $requested
        Candidates = $Candidates
        Selected = $selectedCandidate
        SelectionReason = $selectionReason
        AutoInstallAttempted = $false
    }
}

function Show-CompilerInstallGuidance {
    param(
        [Parameter(Mandatory = $true)]
        [pscustomobject]$Resolution
    )

    $platformKey = if ($isWindowsHost) { 'Windows' } elseif ($isMacOSHost) { 'macOS' } else { 'Linux' }
    $config = $compilerInstallConfig[$platformKey]
    $preferredCompiler = if ($Resolution.RequestedStrategy -eq 'auto') { $config.PreferredCompiler } else { $Resolution.RequestedStrategy }

    Write-Warning "No healthy compiler toolchain was available for strategy '$($Resolution.RequestedStrategy)'. Preferred compiler for this platform: $preferredCompiler"
    Write-Host 'Rejected compiler candidates:'
    foreach ($candidate in $Resolution.Candidates | Sort-Object Priority, Name) {
        $status = if ($candidate.Available) { 'healthy but not selected' } else { 'rejected' }
        $detail = if ($candidate.Version) { "$($candidate.Reason) [$($candidate.Version)]" } else { $candidate.Reason }
        Write-Host "      - $($candidate.Name): $status ($detail)"
    }

    if ($isWindowsHost) {
        Write-Host 'Recommended install action:'
        foreach ($item in $config.Guidance) {
            Write-Host "      - $item"
        }
        Write-Host "      - winget command: winget $($config.WingetArgs -join ' ')"
        Write-Host "      - download URL: $($config.InstallUrl)"
        return
    }

    if ($isMacOSHost) {
        Write-Host 'Recommended install action:'
        foreach ($item in $config.Guidance) {
            Write-Host "      - $item"
        }
        Write-Host "      - Homebrew clang: brew install $($config.BrewPackages.clang -join ' ')"
        Write-Host "      - Homebrew gcc: brew install $($config.BrewPackages.gcc -join ' ')"
        Write-Host "      - Apple tools URL: $($config.InstallUrl)"
        return
    }

    Write-Host 'Recommended install action:'
    if (Test-CommandAvailable -CommandName 'apt-get') {
        Write-Host "      - sudo apt-get update && sudo apt-get install -y $($config.AptPackages[$preferredCompiler] -join ' ')"
    }
    if (Test-CommandAvailable -CommandName 'dnf') {
        Write-Host "      - sudo dnf install -y $($config.DnfPackages[$preferredCompiler] -join ' ')"
    }
    if (Test-CommandAvailable -CommandName 'yum') {
        Write-Host "      - sudo yum install -y $($config.YumPackages[$preferredCompiler] -join ' ')"
    }
    if (Test-CommandAvailable -CommandName 'apk') {
        Write-Host "      - sudo apk add $($config.ApkPackages[$preferredCompiler] -join ' ')"
    }
    if (Test-CommandAvailable -CommandName 'pacman') {
        Write-Host "      - sudo pacman -S --needed $($config.PacmanPackages[$preferredCompiler] -join ' ')"
    }
}

function Install-PreferredCompiler {
    param(
        [Parameter(Mandatory = $true)]
        [pscustomobject]$Resolution
    )

    $platformKey = if ($isWindowsHost) { 'Windows' } elseif ($isMacOSHost) { 'macOS' } else { 'Linux' }
    $config = $compilerInstallConfig[$platformKey]
    $preferredCompiler = if ($Resolution.RequestedStrategy -eq 'auto') { $config.PreferredCompiler } else { $Resolution.RequestedStrategy }

    Write-Host "Attempting compiler installation for strategy '$preferredCompiler'."

    if ($isWindowsHost) {
        if (-not (Test-CommandAvailable -CommandName 'winget')) {
            Write-Warning 'winget is not available, so automatic MSYS2/MinGW installation cannot run.'
            return $false
        }

        Write-Host "      Running: winget $($config.WingetArgs -join ' ')"
        & winget @($config.WingetArgs)
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'winget install did not complete successfully.'
            return $false
        }

        return $true
    }

    if ($isMacOSHost) {
        if (-not (Test-CommandAvailable -CommandName 'brew')) {
            Write-Warning 'Homebrew is not available, so automatic compiler installation cannot run on macOS.'
            return $false
        }

        $packages = $config.BrewPackages[$preferredCompiler]
        if (-not $packages) {
            Write-Warning "No Homebrew package mapping is defined for compiler '$preferredCompiler'."
            return $false
        }

        Write-Host "      Running: brew install $($packages -join ' ')"
        & brew install @packages
        return ($LASTEXITCODE -eq 0)
    }

    if ((Test-CommandAvailable -CommandName 'apt-get') -and (Test-CommandAvailable -CommandName 'sudo')) {
        $packages = $config.AptPackages[$preferredCompiler]
        if ($packages) {
            Write-Host '      Running: sudo apt-get update'
            & sudo apt-get update
            if ($LASTEXITCODE -ne 0) {
                return $false
            }
            Write-Host "      Running: sudo apt-get install -y $($packages -join ' ')"
            & sudo apt-get install -y @packages
            return ($LASTEXITCODE -eq 0)
        }
    }

    if ((Test-CommandAvailable -CommandName 'dnf') -and (Test-CommandAvailable -CommandName 'sudo')) {
        $packages = $config.DnfPackages[$preferredCompiler]
        if ($packages) {
            Write-Host "      Running: sudo dnf install -y $($packages -join ' ')"
            & sudo dnf install -y @packages
            return ($LASTEXITCODE -eq 0)
        }
    }

    if ((Test-CommandAvailable -CommandName 'yum') -and (Test-CommandAvailable -CommandName 'sudo')) {
        $packages = $config.YumPackages[$preferredCompiler]
        if ($packages) {
            Write-Host "      Running: sudo yum install -y $($packages -join ' ')"
            & sudo yum install -y @packages
            return ($LASTEXITCODE -eq 0)
        }
    }

    if ((Test-CommandAvailable -CommandName 'apk') -and (Test-CommandAvailable -CommandName 'sudo')) {
        $packages = $config.ApkPackages[$preferredCompiler]
        if ($packages) {
            Write-Host "      Running: sudo apk add $($packages -join ' ')"
            & sudo apk add @packages
            return ($LASTEXITCODE -eq 0)
        }
    }

    if ((Test-CommandAvailable -CommandName 'pacman') -and (Test-CommandAvailable -CommandName 'sudo')) {
        $packages = $config.PacmanPackages[$preferredCompiler]
        if ($packages) {
            Write-Host "      Running: sudo pacman -S --needed $($packages -join ' ')"
            & sudo pacman -S --needed @packages
            return ($LASTEXITCODE -eq 0)
        }
    }

    Write-Warning 'No supported automatic compiler installation flow is available on this host.'
    return $false
}

function Get-DefaultOutputName {
    $names = python (Join-Path $repoRoot 'scripts/release_identity.py') names | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or -not $names.nuitka) {
        throw 'Could not read canonical release identity'
    }
    return [string]$names.nuitka
}

if (-not $OutputName) {
    $OutputName = Get-DefaultOutputName
}
$outputNameParts = $OutputName -split '[/\\]'
if ([System.IO.Path]::IsPathRooted($OutputName) -or $OutputName.Contains(':') -or
    @($outputNameParts | Where-Object { $_ -in @('', '.', '..') }).Count -ne 0) {
    throw '-OutputName must be a relative filename inside the build output directory.'
}
if ($Mode -eq 'standalone' -and $outputNameParts.Count -ne 1) {
    throw '-OutputName must be a filename without directories in standalone mode.'
}
$OutputName = $outputNameParts -join [System.IO.Path]::DirectorySeparatorChar

# Section: environment validation
Write-Host '[1/6] Validating environment'
python -c "import importlib.util,sys;mods=['nuitka','PyQt6'];missing=[m for m in mods if importlib.util.find_spec(m) is None];sys.exit(1 if missing else 0)" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw 'Missing build requirements. Install with: pip install -r requirements-build.txt'
}

python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('PyQt5') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    Write-Warning 'PyQt5 detected in this environment. Remove it to avoid PyQt6 plugin/import conflicts: pip uninstall PyQt5'
}

$jobs = if ($env:NUMBER_OF_PROCESSORS) { $env:NUMBER_OF_PROCESSORS } else { 4 }
$modeLabel = if ($Mode -eq 'standalone') {
    'standalone (faster startup/comparison build)'
} else {
    'onefile (release-like build)'
}
$nativeModeLabel = if ($RequireNative) { 'required' } else { 'optional' }
$credentialsPathLabel = if ($BundleCredentials) { $CredentialsPath } else { '(disabled)' }
$consoleMode = if ($EnableConsole) { 'force' } else { 'disable' }
$pdfGateLabel = if ($AllowBrokenPdfParserBuild) { 'UNSAFE OVERRIDE ENABLED' } else { 'strict' }
$headerOcrGateLabel = if ($AllowMissingHeaderOcrBuild) { 'UNSAFE OVERRIDE ENABLED' } else { 'strict' }
$oznakGateLabel = if ($AllowMissingOznakBuild) { 'UNSAFE OVERRIDE ENABLED' } else { 'strict' }

Write-Host '[2/6] Build mode'
Write-Host "      Native parser module: $nativeModeLabel"
Write-Host "      PDF parser gate: $pdfGateLabel"
Write-Host "      Header OCR gate: $headerOcrGateLabel"
Write-Host "      Oznak connector gate: $oznakGateLabel"
Write-Host "      Credentials bundle path: $credentialsPathLabel"
Write-Host "      Windows console mode: $consoleMode"
Write-Host "      Nuitka packaging mode: $Mode"
Write-Host "      Requested compiler strategy: $CompilerStrategy"
Write-Host "      Auto-install compiler: $($AutoInstallCompiler.IsPresent)"
Write-Host "      Open install help: $($OpenInstallHelp.IsPresent)"

$nativeModuleAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('_metroliza_cmm_native') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $nativeModuleAvailable = $true
}

$chartNativeModuleAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('_metroliza_chart_native') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $chartNativeModuleAvailable = $true
}

$groupStatsNativeModuleAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('_metroliza_group_stats_native') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $groupStatsNativeModuleAvailable = $true
}

$comparisonStatsNativeModuleAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('_metroliza_comparison_stats_native') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $comparisonStatsNativeModuleAvailable = $true
}

$distributionFitNativeModuleAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('_metroliza_distribution_fit_native') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $distributionFitNativeModuleAvailable = $true
}

$oznakPackageAvailable = $false
python -c "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('oznak') else 1)" 2>$null
if ($LASTEXITCODE -eq 0) {
    $oznakPackageAvailable = $true
}

$pdfBackendPackageAvailable = $false
python -c "import sys,pathlib;root=pathlib.Path.cwd();sys.path.insert(0, str(root / 'src'));sys.path.insert(1, str(root));from scripts.validate_packaged_pdf_parser import require_pdf_backend_available;print(require_pdf_backend_available(allow_broken=False))" 2>$null
if ($LASTEXITCODE -eq 0) {
    $pdfBackendPackageAvailable = $true
}

$headerOcrPackageAvailable = $false
python -c "import sys,pathlib;root=pathlib.Path.cwd();sys.path.insert(0, str(root / 'src'));sys.path.insert(1, str(root));from scripts.validate_packaged_pdf_parser import require_header_ocr_available,validate_vendored_header_ocr_models;require_header_ocr_available(allow_missing=False);validate_vendored_header_ocr_models()" 2>$null
if ($LASTEXITCODE -eq 0) {
    $headerOcrPackageAvailable = $true
}

if ($RequireNative -and -not $nativeModuleAvailable) {
    throw "Native module '_metroliza_cmm_native' is required but unavailable. Build/install it first: python -m maturin develop --locked --manifest-path src/metroliza/native/cmm_parser/Cargo.toml"
}

if (-not $pdfBackendPackageAvailable -and -not $AllowBrokenPdfParserBuild) {
    throw 'PyMuPDF is required for packaged builds. Install PyMuPDF before invoking Nuitka, or pass -AllowBrokenPdfParserBuild only for explicitly unsafe local diagnostics.'
}

if ($AllowBrokenPdfParserBuild) {
    Write-Warning 'UNSAFE: continuing even though packaged PDF parsing may be broken. Do not use this switch for release artifacts.'
}

if (-not $headerOcrPackageAvailable -and -not $AllowMissingHeaderOcrBuild) {
    throw 'RapidOCR header OCR is required for packaged builds. Install requirements-ocr.txt and run python scripts/fetch_rapidocr_models.py before invoking Nuitka, or pass -AllowMissingHeaderOcrBuild only for explicitly unsafe local diagnostics.'
}

if ($AllowMissingHeaderOcrBuild) {
    Write-Warning 'UNSAFE: continuing even though packaged header OCR may be broken. Do not use this switch for release artifacts.'
}

if (-not $oznakPackageAvailable -and -not $AllowMissingOznakBuild) {
    throw 'Oznak is required for packaged builds with industrial database integration. Install requirements-build.txt before invoking Nuitka, or pass -AllowMissingOznakBuild only for explicitly unsafe local diagnostics.'
}

if ($AllowMissingOznakBuild) {
    Write-Warning 'UNSAFE: continuing even though packaged industrial database integration may be unavailable. Do not use this switch for release artifacts.'
}

# Section: compiler detection / selection
Write-Host '[3/6] Detecting compiler toolchains'
$compilerCandidates = if ($isWindowsHost) { Get-WindowsCompilerCandidates } else { Get-PosixCompilerCandidates }
$compilerResolution = Resolve-PreferredCompiler -Candidates $compilerCandidates -Strategy $CompilerStrategy

Write-Host '      Detected compiler candidates:'
foreach ($candidate in $compilerResolution.Candidates | Sort-Object Priority, Name) {
    $status = if ($candidate.Available) { 'healthy' } else { 'rejected' }
    $detail = if ($candidate.Version) { "$($candidate.Reason) [$($candidate.Version)]" } else { $candidate.Reason }
    Write-Host "      - $($candidate.Name): $status ($detail)"
}

if (-not $compilerResolution.Selected -and $AutoInstallCompiler) {
    Write-Host '[4/6] Attempting compiler installation'
    $compilerResolution.AutoInstallAttempted = $true
    $installSucceeded = Install-PreferredCompiler -Resolution $compilerResolution
    if ($installSucceeded) {
        $compilerCandidates = if ($isWindowsHost) { Get-WindowsCompilerCandidates } else { Get-PosixCompilerCandidates }
        $compilerResolution = Resolve-PreferredCompiler -Candidates $compilerCandidates -Strategy $CompilerStrategy
        $compilerResolution.AutoInstallAttempted = $true
    }
}

if (-not $compilerResolution.Selected) {
    if ($OpenInstallHelp) {
        Show-CompilerInstallGuidance -Resolution $compilerResolution
        if ($isWindowsHost -and (Test-CommandAvailable -CommandName 'Start-Process')) {
            Start-Process $compilerInstallConfig.Windows.InstallUrl | Out-Null
        }
    } else {
        Show-CompilerInstallGuidance -Resolution $compilerResolution
    }

    throw "No usable compiler toolchain was found for strategy '$CompilerStrategy'."
}

Write-Host "      Selected compiler: $($compilerResolution.Selected.Name)"
Write-Host "      Selection reason: $($compilerResolution.SelectionReason)"
Write-Host "      Auto-install attempted: $($compilerResolution.AutoInstallAttempted)"
if ($nativeModuleAvailable) {
    Write-Host '      Native parser packaging: include compiled native module'
} else {
    Write-Warning "Native module '_metroliza_cmm_native' not found in this environment. Building with pure-Python parser fallback only."
}

if ($chartNativeModuleAvailable) {
    Write-Host '      Native chart packaging: include compiled native module'
} else {
    Write-Warning "Native module '_metroliza_chart_native' not found in this environment. Building with matplotlib chart fallback only."
}

if ($oznakPackageAvailable) {
    Write-Host '      Oznak packaging: include optional industrial database adapter package'
} else {
    Write-Host '      Oznak packaging: optional package not installed; industrial sync will report unavailable at runtime'
}

# Section: Nuitka argument assembly
# Keep parser/runtime imports explicit here because the rc1 plugin/backend refactor
# introduced dynamic import paths that packagers may not infer reliably on their own.
$commonArgs = @(
    '-m', 'nuitka', $EntryPoint,
    "--windows-console-mode=$consoleMode",
    '--enable-plugin=pyqt6',
    '--include-package=modules',
    '--include-package=metroliza',
    '--include-package=hexafe_groupstats',
    '--include-package=hexafe_plotstats',
    '--include-distribution-metadata=hexafe-plotstats',
    '--include-module=metroliza.parsing.cmm_report_parser',
    '--include-module=metroliza.parsing.report_parser_factory',
    '--include-module=metroliza.parsing.header_ocr_backend',
    '--include-module=metroliza.parsing.header_ocr_geometry',
    '--include-module=metroliza.parsing.header_ocr_corrections',
    '--include-module=metroliza.reports.header_ocr_corrections',
    '--include-module=metroliza.reports.report_parser_factory',
    '--include-module=metroliza.parsing.pdf_backend',
    '--include-module=modules.cmm_report_parser',
    '--include-module=modules.header_ocr_backend',
    '--include-module=modules.header_ocr_geometry',
    '--include-module=modules.header_ocr_corrections',
    '--include-module=modules.report_parser_factory',
    '--include-module=modules.pdf_backend',
    '--include-package-data=pymupdf',
    '--include-package-data=fitz',
    "--windows-icon-from-ico=$IconPath",
    "--output-filename=$OutputName",
    '--assume-yes-for-downloads',
    '--remove-output',
    "--jobs=$jobs"
)

if ($isWindowsHost) {
    if ($compilerResolution.Selected.Name -eq 'gcc') {
        $commonArgs += '--mingw64'
    } elseif ($compilerResolution.Selected.Name -eq 'clang') {
        $commonArgs += '--clang'
    }
} elseif ($compilerResolution.Selected.Name -eq 'clang') {
    $commonArgs += '--clang'
}

if ($compilerResolution.Selected.NuitkaArgs) {
    $commonArgs += $compilerResolution.Selected.NuitkaArgs
}

if ($nativeModuleAvailable) {
    $commonArgs += '--include-module=_metroliza_cmm_native'
}

if ($chartNativeModuleAvailable) {
    $commonArgs += '--include-module=_metroliza_chart_native'
}

if ($groupStatsNativeModuleAvailable) {
    $commonArgs += '--include-module=_metroliza_group_stats_native'
}

if ($comparisonStatsNativeModuleAvailable) {
    $commonArgs += '--include-module=_metroliza_comparison_stats_native'
}

if ($distributionFitNativeModuleAvailable) {
    $commonArgs += '--include-module=_metroliza_distribution_fit_native'
}

if ($oznakPackageAvailable) {
    $commonArgs += '--include-package=oznak'
    $commonArgs += '--include-distribution-metadata=oznak'
}

if ($pdfBackendPackageAvailable) {
    $commonArgs += '--include-package=pymupdf'
    $commonArgs += '--include-package=fitz'

    $requiredPdfBackendModules = @(
        'pymupdf._mupdf',
        'pymupdf._extra',
        'pymupdf.extra',
        'pymupdf.mupdf',
        'pymupdf.table',
        'pymupdf.utils',
        'fitz.table',
        'fitz.utils'
    )
    foreach ($moduleName in $requiredPdfBackendModules) {
        $commonArgs += "--include-module=$moduleName"
    }
}

if ($headerOcrPackageAvailable -or -not $AllowMissingHeaderOcrBuild) {
    $headerOcrNuitkaArgs = @(
        '--include-package=rapidocr',
        '--include-package=onnxruntime',
        '--include-package=cv2',
        '--include-package=numpy',
        '--include-package-data=rapidocr',
        '--include-package-data=onnxruntime',
        '--include-package-data=cv2',
        '--include-package-data=numpy',
        '--include-distribution-metadata=rapidocr',
        '--include-distribution-metadata=onnxruntime',
        '--include-distribution-metadata=opencv-python',
        '--include-distribution-metadata=numpy'
    )
    if ($resolvedBuildFlavor -eq 'benchmark') {
        $headerOcrNuitkaArgs += @(
            '--include-package=openvino',
            '--include-package-data=openvino',
            '--include-distribution-metadata=openvino'
        )
    } else {
        # User builds: OpenVINO is dev/benchmark only, and the payload below is unused by the product.
        $headerOcrNuitkaArgs += @(
            '--nofollow-import-to=openvino',
            '--noinclude-dlls=*opencv_videoio_ffmpeg*.dll',
            '--noinclude-dlls=opengl32sw.dll',
            '--noinclude-data-files=cv2/data/*.xml',
            '--noinclude-data-files=rapidocr/models/*'
        )
    }
    $commonArgs += $headerOcrNuitkaArgs
}

$tokenExcludePatterns = @(
    'token.json',
    '*token.json',
    '**/token.json',
    '**/*token.json'
)
foreach ($pattern in $tokenExcludePatterns) {
    $commonArgs += "--noinclude-data-files=$pattern"
}

$plotlyAssetDirectory = 'metroliza/resources/html_dashboard_assets'
Invoke-CheckedPythonCommand -Arguments @((Join-Path $repoRoot 'scripts/vendored_plotly.py')) -FailureMessage 'Plotly distribution assets failed verification.'
foreach ($plotlyAsset in @('plotly-2.27.0.min.js', 'plotly.min.js.LICENSE.txt')) {
    $resolvedPlotlyDashboardAsset = Resolve-Path -LiteralPath (Join-Path $repoRoot "src/$plotlyAssetDirectory/$plotlyAsset") -ErrorAction Stop
    $commonArgs += "--include-data-files=$($resolvedPlotlyDashboardAsset.Path)=$plotlyAssetDirectory/$plotlyAsset"
}

$resolvedThirdPartyNotices = Resolve-Path -LiteralPath (Join-Path $repoRoot 'THIRD_PARTY_NOTICES.md') -ErrorAction SilentlyContinue
if ($resolvedThirdPartyNotices) {
    $commonArgs += "--include-data-files=$($resolvedThirdPartyNotices.Path)=THIRD_PARTY_NOTICES.md"
} else {
    throw 'THIRD_PARTY_NOTICES.md is required for release packaging.'
}

$rapidOcrModelDir = Join-Path $repoRoot 'src/metroliza/resources/ocr_models/rapidocr'
$rapidOcrModelFiles = @(
    'ch_PP-OCRv4_det_mobile.onnx',
    'ch_ppocr_mobile_v2.0_cls_mobile.onnx',
    'latin_PP-OCRv3_rec_mobile.onnx'
)
foreach ($modelFile in $rapidOcrModelFiles) {
    $resolvedModelPath = Resolve-Path -LiteralPath (Join-Path $rapidOcrModelDir $modelFile) -ErrorAction SilentlyContinue
    if ($resolvedModelPath) {
        $commonArgs += "--include-data-files=$($resolvedModelPath.Path)=metroliza/resources/ocr_models/rapidocr/$modelFile"
    }
}

if ($BundleCredentials) {
    $resolvedCredentialsPath = Resolve-Path -LiteralPath $CredentialsPath -ErrorAction SilentlyContinue
    if ($resolvedCredentialsPath) {
        $destinationName = [System.IO.Path]::GetFileName($resolvedCredentialsPath.Path)
        $commonArgs += "--include-data-files=$($resolvedCredentialsPath.Path)=$destinationName"
    } else {
        throw "Credential bundling was requested, but '$CredentialsPath' was not found."
    }
} else {
    Write-Host '      Credential bundling disabled; OAuth credentials must remain outside the packaged artifact.'
}

if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $repoRoot "build/nuitka/$([Guid]::NewGuid().ToString('N'))"
}
$attemptPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
$outputPath = Join-Path $attemptPath 'output'
$reportPath = Join-Path $attemptPath 'nuitka-build-report.xml'
$manifestPath = Join-Path $attemptPath 'build_provenance.json'
$commonArgs += @("--output-dir=$outputPath", "--report=$reportPath")

if ($Mode -eq 'onefile') {
    $commonArgs += '--onefile'
    $artifactPath = Join-Path $outputPath $OutputName
} else {
    $entryName = (Get-Item -LiteralPath $EntryPoint -ErrorAction Stop).Name
    $standaloneDirectory = [System.IO.Path]::GetFileNameWithoutExtension($entryName) + '.dist'
    $commonArgs += '--standalone'
    $commonArgs += "--output-folder-name=$standaloneDirectory"
    $artifactPath = Join-Path (Join-Path $outputPath $standaloneDirectory) $OutputName
}
if ($isWindowsHost -and [System.IO.Path]::GetExtension($artifactPath) -ine '.exe') {
    $artifactPath += '.exe'
}

# Create a new directory without -Force so no attempt can adopt existing output.
New-Item -ItemType Directory -Path $attemptPath -ErrorAction Stop | Out-Null
$completed = $false
try {
    if ($Mode -eq 'onefile') {
        [void][System.IO.Directory]::CreateDirectory((Split-Path -Parent $artifactPath))
    }
    Invoke-CheckedPythonCommand -Arguments @(
        'scripts/build_provenance.py', 'generate', '--output', $manifestPath, '--packager', 'nuitka'
    ) -FailureMessage 'Failed to record Nuitka build provenance.'

    Write-Host '[5/6] Running Nuitka build'
    Invoke-CheckedPythonCommand -Arguments $commonArgs -FailureMessage "Nuitka build failed. See the compiler output above. Selected compiler: $($compilerResolution.Selected.Name)."

    $artifact = Get-Item -LiteralPath $artifactPath -ErrorAction SilentlyContinue
    if ($null -eq $artifact -or $artifact.PSIsContainer -or $artifact.Length -eq 0) {
        throw "Expected fresh Nuitka executable is missing or empty: $artifactPath"
    }

    Write-Host '[6/6] Validating packaged PDF parser dependencies'
    $validationArgs = @('scripts/validate_packaged_pdf_parser.py', '--report', $reportPath)
    if ($AllowBrokenPdfParserBuild) {
        $validationArgs += '--allow-broken-pdf-parser-build'
    }
    if ($AllowMissingHeaderOcrBuild) {
        $validationArgs += '--allow-missing-header-ocr-build'
    } else {
        $validationArgs += '--require-header-ocr'
    }
    Invoke-CheckedPythonCommand -Arguments $validationArgs -FailureMessage 'Packaged PDF parser dependency validation failed. See the validation output above.'
    Invoke-CheckedPythonCommand -Arguments @(
        'scripts/build_provenance.py', 'stage-nuitka', '--manifest', $manifestPath,
        '--report', $reportPath, '--artifact', $artifactPath, '--mode', $Mode
    ) -FailureMessage 'Failed to stage exact Nuitka artifact provenance.'
    Invoke-CheckedPythonCommand -Arguments @(
        'scripts/stage_release_notices.py', '--dist-dir', $attemptPath, '--artifact', $artifactPath
    ) -FailureMessage 'Failed to stage third-party notice sidecars.'
    $completed = $true
} finally {
    if (-not $completed) {
        Remove-Item -LiteralPath $attemptPath -Recurse -Force -ErrorAction Continue
    }
}

Write-Host 'Done'
Write-Host "Build output path: $artifactPath"
Write-Host "Dependency report: $reportPath"
Write-Host 'Note: this build path intentionally avoids MSVC/Visual Studio Build Tools and prefers MinGW-w64 GCC, with Clang as the non-MSVC fallback.'
