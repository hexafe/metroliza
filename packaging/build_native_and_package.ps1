[CmdletBinding()]
param(
    [ValidateSet('none', 'nuitka', 'pyinstaller')]
    [string]$Packager = 'nuitka',

    [ValidateSet('all', 'cmm', 'chart', 'group-stats', 'comparison-stats', 'distribution-fit')]
    [string[]]$NativeTargets = @('all'),

    [switch]$SkipBuildRequirementsInstall,
    [switch]$SkipPipUpgrade,
    [switch]$SkipBackendVerification,
    [switch]$DryRun,

    [ValidateSet('onefile', 'onedir', 'both')]
    [string]$PyInstallerMode = 'onefile',
    [string]$PyInstallerSpecPath = "$PSScriptRoot/metroliza_onefile.spec",
    [string]$PyInstallerOnedirSpecPath = "$PSScriptRoot/metroliza_onedir.spec",
    [string]$EntryPoint = 'packaging/metroliza_package_entry.py',
    [string]$OutputName,
    [string]$IconPath = "$PSScriptRoot/metroliza_icon2.ico",
    [switch]$BundleCredentials,
    [string]$CredentialsPath = '',

    [switch]$FastDev,
    [switch]$RequireNative,
    [switch]$EnableConsole,
    [switch]$AllowBrokenPdfParserBuild,
    [switch]$AllowMissingOznakBuild,

    [ValidateSet('auto', 'gcc', 'clang')]
    [string]$CompilerStrategy = 'auto',

    [switch]$AutoInstallCompiler,
    [switch]$OpenInstallHelp
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$originalBuildProvenancePath = $env:METROLIZA_BUILD_PROVENANCE_PATH
$originalBuildTimestamp = $env:METROLIZA_BUILD_TIMESTAMP_UTC
$originalNativeProductVersion = $env:METROLIZA_NATIVE_PRODUCT_VERSION

$invocationBoundParameters = @{}
foreach ($entry in $PSBoundParameters.GetEnumerator()) {
    $invocationBoundParameters[$entry.Key] = $entry.Value
}

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$nuitkaScriptPath = Join-Path $PSScriptRoot 'build_nuitka.ps1'
$srcRoot = Join-Path $repoRoot 'src'
$pathSeparator = [System.IO.Path]::PathSeparator
if ([string]::IsNullOrWhiteSpace($env:PYTHONPATH)) {
    $env:PYTHONPATH = "$srcRoot$pathSeparator$repoRoot"
} elseif (-not ($env:PYTHONPATH -split [regex]::Escape($pathSeparator) | Where-Object { $_ -eq $srcRoot })) {
    $env:PYTHONPATH = "$srcRoot$pathSeparator$repoRoot$pathSeparator$env:PYTHONPATH"
}

$nativeTargetCatalog = @(
    [pscustomobject]@{
        Name = 'cmm'
        ModuleName = '_metroliza_cmm_native'
        ManifestPath = 'src/metroliza/native/cmm_parser/Cargo.toml'
        VerifyCommand = 'from metroliza.native_bridges.cmm_native_parser import native_backend_available; import modules.cmm_native_parser as legacy; import metroliza.native_bridges.cmm_native_parser as canonical; import sys; sys.exit(0 if legacy is canonical and native_backend_available() else 1)'
    }
    [pscustomobject]@{
        Name = 'chart'
        ModuleName = '_metroliza_chart_native'
        ManifestPath = 'src/metroliza/native/chart_renderer/Cargo.toml'
        VerifyCommand = 'from metroliza.charts.chart_renderer import native_chart_backend_available; import modules.chart_renderer as legacy; import metroliza.charts.chart_renderer as canonical; import sys; sys.exit(0 if legacy is canonical and native_chart_backend_available() else 1)'
    }
    [pscustomobject]@{
        Name = 'group-stats'
        ModuleName = '_metroliza_group_stats_native'
        ManifestPath = 'src/metroliza/native/group_stats_coercion/Cargo.toml'
        VerifyCommand = 'from metroliza.native_bridges.group_stats_native import native_backend_available; import modules.group_stats_native as legacy; import metroliza.native_bridges.group_stats_native as canonical; import sys; sys.exit(0 if legacy is canonical and native_backend_available() else 1)'
    }
    [pscustomobject]@{
        Name = 'comparison-stats'
        ModuleName = '_metroliza_comparison_stats_native'
        ManifestPath = 'src/metroliza/native/comparison_stats_bootstrap/Cargo.toml'
        VerifyCommand = 'from metroliza.native_bridges.comparison_stats_native import native_backend_available; import modules.comparison_stats_native as legacy; import metroliza.native_bridges.comparison_stats_native as canonical; import sys; sys.exit(0 if legacy is canonical and native_backend_available() else 1)'
    }
    [pscustomobject]@{
        Name = 'distribution-fit'
        ModuleName = '_metroliza_distribution_fit_native'
        ManifestPath = 'src/metroliza/native/distribution_fit_ad/Cargo.toml'
        VerifyCommand = 'from metroliza.native_bridges.distribution_fit_native import native_backend_available; import modules.distribution_fit_native as legacy; import metroliza.native_bridges.distribution_fit_native as canonical; import sys; sys.exit(0 if legacy is canonical and native_backend_available() else 1)'
    }
)

function Format-CommandForDisplay {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,

        [AllowEmptyCollection()]
        [string[]]$Arguments = @()
    )

    $parts = @($Executable) + @($Arguments | Where-Object { $null -ne $_ -and $_ -ne '' })
    return ($parts | ForEach-Object {
        if ($_ -match '\s') {
            '"' + $_.Replace('"', '\"') + '"'
        }
        else {
            $_
        }
    }) -join ' '
}

function Invoke-CheckedCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,

        [AllowEmptyCollection()]
        [string[]]$Arguments = @(),

        [Parameter(Mandatory = $true)]
        [string]$FailureMessage
    )

    $safeArguments = @($Arguments | Where-Object { $null -ne $_ -and $_ -ne '' })
    $display = Format-CommandForDisplay -Executable $Executable -Arguments $safeArguments
    Write-Host "      $display"

    if ($DryRun) {
        return
    }

    $commandExitCode = $null
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'

    $hadNativePreference = Test-Path -LiteralPath 'variable:PSNativeCommandUseErrorActionPreference'
    if ($hadNativePreference) {
        $previousNativePreference = $PSNativeCommandUseErrorActionPreference
        $PSNativeCommandUseErrorActionPreference = $false
    }

    try {
        & $Executable @safeArguments
        $commandExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        if ($hadNativePreference) {
            $PSNativeCommandUseErrorActionPreference = $previousNativePreference
        }
    }

    if ($commandExitCode -ne 0) {
        throw $FailureMessage
    }
}

function Get-CheckedCommandOutput {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Executable,

        [AllowEmptyCollection()]
        [string[]]$Arguments = @(),

        [Parameter(Mandatory = $true)]
        [string]$FailureMessage
    )

    $safeArguments = @($Arguments | Where-Object { $null -ne $_ -and $_ -ne '' })
    $display = Format-CommandForDisplay -Executable $Executable -Arguments $safeArguments
    Write-Host "      $display"

    if ($DryRun) {
        return $null
    }

    $commandExitCode = $null
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'

    $hadNativePreference = Test-Path -LiteralPath 'variable:PSNativeCommandUseErrorActionPreference'
    if ($hadNativePreference) {
        $previousNativePreference = $PSNativeCommandUseErrorActionPreference
        $PSNativeCommandUseErrorActionPreference = $false
    }

    try {
        $output = & $Executable @safeArguments 2>&1
        $commandExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
        if ($hadNativePreference) {
            $PSNativeCommandUseErrorActionPreference = $previousNativePreference
        }
    }

    if ($commandExitCode -ne 0) {
        throw $FailureMessage
    }

    return (($output | Out-String).Trim())
}

function Invoke-CheckedPythonCommand {
    param(
        [AllowEmptyCollection()]
        [string[]]$Arguments = @(),

        [Parameter(Mandatory = $true)]
        [string]$FailureMessage
    )

    $safeArguments = @($Arguments | Where-Object { $null -ne $_ -and $_ -ne '' })
    if ($safeArguments.Count -eq 0) {
        throw "Internal packaging error: Python command received no arguments. $FailureMessage"
    }

    Invoke-CheckedCommand -Executable 'python' -Arguments $safeArguments -FailureMessage $FailureMessage
}

function Test-CommandAvailable {
    param(
        [Parameter(Mandatory = $true)]
        [string]$CommandName
    )

    return $null -ne (Get-Command $CommandName -ErrorAction SilentlyContinue)
}

function Resolve-NativeTargets {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$RequestedTargets
    )

    if ($RequestedTargets -contains 'all') {
        return $nativeTargetCatalog
    }

    $requestedLookup = @{}
    foreach ($name in $RequestedTargets) {
        $requestedLookup[$name] = $true
    }

    return @($nativeTargetCatalog | Where-Object { $requestedLookup.ContainsKey($_.Name) })
}

function Add-SwitchArgumentIfNeeded {
    param(
        [Parameter(Mandatory = $true)]
        [AllowEmptyCollection()]
        [System.Collections.Generic.List[string]]$Arguments,
        [Parameter(Mandatory = $true)]
        [bool]$Enabled,
        [Parameter(Mandatory = $true)]
        [string]$SwitchName
    )

    if ($Enabled) {
        [void]$Arguments.Add($SwitchName)
    }
}

function Add-ValueArgumentIfBound {
    param(
        [Parameter(Mandatory = $true)]
        [AllowEmptyCollection()]
        [System.Collections.Generic.List[string]]$Arguments,
        [Parameter(Mandatory = $true)]
        [hashtable]$BoundParameters,
        [Parameter(Mandatory = $true)]
        [string]$ParameterName,
        [Parameter(Mandatory = $true)]
        [string]$SwitchName
    )

    if ($BoundParameters.ContainsKey($ParameterName)) {
        [void]$Arguments.Add($SwitchName)
        [void]$Arguments.Add([string]$BoundParameters[$ParameterName])
    }
}

function Get-PyInstallerSpecPathsForMode {
    $specPaths = @()
    if ($PyInstallerMode -in @('onefile', 'both')) {
        $specPaths += $PyInstallerSpecPath
    }
    if ($PyInstallerMode -in @('onedir', 'both')) {
        $specPaths += $PyInstallerOnedirSpecPath
    }
    return $specPaths
}

Push-Location $repoRoot
try {
    Write-Host '[1/6] Validating toolchain'

    if (-not (Test-CommandAvailable -CommandName 'python')) {
        throw 'Python is required on PATH.'
    }

    if (-not (Test-CommandAvailable -CommandName 'cargo')) {
        throw "Rust toolchain (cargo) is required on PATH.`nInstall rustup before building native modules."
    }

    try {
        $pythonInfoRaw = Get-CheckedCommandOutput -Executable 'python' -Arguments @(
            '-c',
            'import json, platform, sys; print(json.dumps({"version": platform.python_version(), "platform": sys.platform, "executable": sys.executable, "major": sys.version_info[0], "minor": sys.version_info[1]}))'
        ) -FailureMessage 'Failed to inspect the active Python runtime.'

        if ($pythonInfoRaw) {
            $pythonInfoLine = @(
                $pythonInfoRaw -split [Environment]::NewLine |
                    ForEach-Object { $_.Trim() } |
                    Where-Object { $_ }
            ) |
                Where-Object { $_.StartsWith('{') -and $_.EndsWith('}') } |
                Select-Object -Last 1

            if (-not $pythonInfoLine) {
                throw 'Python runtime inspection did not return JSON output.'
            }

            $pythonInfo = $pythonInfoLine | ConvertFrom-Json
            Write-Host "      Active Python: $($pythonInfo.version) [$($pythonInfo.platform)]"
            Write-Host "      Python executable: $($pythonInfo.executable)"

            if ($pythonInfo.platform -eq 'win32' -and "$($pythonInfo.major).$($pythonInfo.minor)" -ne '3.11') {
                Write-Warning "Windows native packaging is validated primarily on CPython 3.11 x64. Current runtime is $($pythonInfo.version)."
            }
        }
    }
    catch {
        Write-Warning "Unable to inspect the active Python runtime details; continuing. $($_.Exception.Message)"
    }

    $cargoVersion = Get-CheckedCommandOutput -Executable 'cargo' -Arguments @('--version') -FailureMessage 'Failed to query cargo version.'
    if ($cargoVersion) {
        Write-Host "      Rust toolchain: $cargoVersion"
    }

    $selectedTargets = Resolve-NativeTargets -RequestedTargets $NativeTargets
    if (-not $selectedTargets -or $selectedTargets.Count -eq 0) {
        throw 'No native targets were selected for build.'
    }

    Write-Host "      Native targets: $($selectedTargets.Name -join ', ')"
    Write-Host "      Packager: $Packager"

    Write-Host '[2/6] Installing build and OCR requirements into the active Python environment'
    if ($SkipBuildRequirementsInstall) {
        Write-Host '      Skipping requirements-build.txt and requirements-ocr.txt installation by request.'
    }
    else {
        if (-not $SkipPipUpgrade) {
            Invoke-CheckedPythonCommand -Arguments @('-m', 'pip', 'install', '--upgrade', 'pip') -FailureMessage 'Failed to upgrade pip in the active build environment.'
        }
        else {
            Write-Host '      Skipping pip upgrade by request.'
        }

        Invoke-CheckedPythonCommand -Arguments @('-m', 'pip', 'install', '-r', 'requirements-build.txt') -FailureMessage 'Failed to install requirements-build.txt into the active build environment.'
        Invoke-CheckedPythonCommand -Arguments @('-m', 'pip', 'install', '-r', 'requirements-ocr.txt') -FailureMessage 'Failed to install requirements-ocr.txt into the active build environment.'
        if ($env:METROLIZA_BUILD_FLAVOR -and $env:METROLIZA_BUILD_FLAVOR.Trim().ToLowerInvariant() -eq 'benchmark') {
            Invoke-CheckedPythonCommand -Arguments @('-m', 'pip', 'install', '-r', 'requirements-ocr-benchmark.txt') -FailureMessage 'Failed to install requirements-ocr-benchmark.txt for the benchmark build flavor.'
        }
    }

    Write-Host '[3/6] Building native extensions in release mode'
    $writeNativeProductReceipt = $Packager -eq 'pyinstaller' -and $PyInstallerMode -eq 'onedir' -and
        [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT -and
        $selectedTargets.Count -eq $nativeTargetCatalog.Count
    $env:METROLIZA_NATIVE_PRODUCT_VERSION = $null
    if ($writeNativeProductReceipt) {
        $names = Get-CheckedCommandOutput -Executable 'python' -Arguments @('scripts/release_identity.py', 'names') `
            -FailureMessage 'Failed to resolve the canonical native product version.'
        if (-not $DryRun) {
            $env:METROLIZA_NATIVE_PRODUCT_VERSION = ($names | ConvertFrom-Json).version
        }
    }
    foreach ($target in $selectedTargets) {
        Write-Host "      Building $($target.Name) -> $($target.ModuleName)"
        Invoke-CheckedPythonCommand -Arguments @('-m', 'maturin', 'develop', '--locked', '--release', '--manifest-path', $target.ManifestPath) -FailureMessage "Failed to build/install $($target.ModuleName)."
    }
    $env:METROLIZA_NATIVE_PRODUCT_VERSION = $originalNativeProductVersion

    if ($SkipBackendVerification) {
        Write-Host '[4/6] Backend verification skipped by request'
    }
    else {
        Write-Host '[4/6] Verifying native backend availability in the same Python environment'
        foreach ($target in $selectedTargets) {
            Write-Host "      Verifying $($target.ModuleName)"
            Invoke-CheckedPythonCommand -Arguments @('-c', $target.VerifyCommand) -FailureMessage "Backend verification failed for $($target.ModuleName)."
        }

        Invoke-CheckedPythonCommand -Arguments @(
            '-c',
            'import json; from metroliza.exporting.backend_diagnostics import build_backend_diagnostic_summary; print(json.dumps(build_backend_diagnostic_summary(), indent=2, sort_keys=True))'
        ) -FailureMessage 'Backend diagnostics summary failed.'
        Invoke-CheckedPythonCommand -Arguments @('scripts/validate_packaged_pdf_parser.py', '--require-header-ocr') -FailureMessage 'Packaged PDF parser header OCR dependency validation failed.'
    }

    Write-Host '[5/6] Packaging'
    switch ($Packager) {
        'none' {
            Write-Host '      Packaging disabled; native modules are built and verified only.'
        }

        'nuitka' {
            if (-not (Test-Path -LiteralPath $nuitkaScriptPath)) {
                throw "Nuitka helper script not found: $nuitkaScriptPath"
            }

            $nuitkaArgs = [System.Collections.Generic.List[string]]::new()
            Add-ValueArgumentIfBound -Arguments $nuitkaArgs -BoundParameters $invocationBoundParameters -ParameterName 'EntryPoint' -SwitchName '-EntryPoint'
            Add-ValueArgumentIfBound -Arguments $nuitkaArgs -BoundParameters $invocationBoundParameters -ParameterName 'OutputName' -SwitchName '-OutputName'
            Add-ValueArgumentIfBound -Arguments $nuitkaArgs -BoundParameters $invocationBoundParameters -ParameterName 'IconPath' -SwitchName '-IconPath'
            Add-ValueArgumentIfBound -Arguments $nuitkaArgs -BoundParameters $invocationBoundParameters -ParameterName 'CredentialsPath' -SwitchName '-CredentialsPath'
            Add-ValueArgumentIfBound -Arguments $nuitkaArgs -BoundParameters $invocationBoundParameters -ParameterName 'CompilerStrategy' -SwitchName '-CompilerStrategy'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $BundleCredentials.IsPresent -SwitchName '-BundleCredentials'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $FastDev.IsPresent -SwitchName '-FastDev'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $EnableConsole.IsPresent -SwitchName '-EnableConsole'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $AllowBrokenPdfParserBuild.IsPresent -SwitchName '-AllowBrokenPdfParserBuild'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $AllowMissingOznakBuild.IsPresent -SwitchName '-AllowMissingOznakBuild'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $AutoInstallCompiler.IsPresent -SwitchName '-AutoInstallCompiler'
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $OpenInstallHelp.IsPresent -SwitchName '-OpenInstallHelp'

            $enforceNativePackaging = $RequireNative.IsPresent -or ($selectedTargets.Name -contains 'cmm')
            Add-SwitchArgumentIfNeeded -Arguments $nuitkaArgs -Enabled $enforceNativePackaging -SwitchName '-RequireNative'

            if ($nuitkaArgs.Count -gt 0) {
                $display = Format-CommandForDisplay -Executable $nuitkaScriptPath -Arguments $nuitkaArgs.ToArray()
            }
            else {
                $display = Format-CommandForDisplay -Executable $nuitkaScriptPath
            }
            Write-Host "      $display"
            if (-not $DryRun) {
                if ($nuitkaArgs.Count -gt 0) {
                    & $nuitkaScriptPath @($nuitkaArgs.ToArray())
                }
                else {
                    & $nuitkaScriptPath
                }
            }
        }

        'pyinstaller' {
            $provenanceManifestPath = $env:METROLIZA_BUILD_PROVENANCE_PATH
            if ([string]::IsNullOrWhiteSpace($provenanceManifestPath)) {
                $provenanceManifestPath = Join-Path $repoRoot 'build/provenance/build_provenance.json'
                $env:METROLIZA_BUILD_TIMESTAMP_UTC = [DateTime]::UtcNow.ToString('o')
                Invoke-CheckedPythonCommand -Arguments @(
                    'scripts/build_provenance.py',
                    'generate',
                    '--output',
                    $provenanceManifestPath,
                    '--packager',
                    'pyinstaller'
                ) -FailureMessage 'Failed to generate PyInstaller build provenance.'
                $env:METROLIZA_BUILD_PROVENANCE_PATH = $provenanceManifestPath
            }
            elseif (-not $DryRun -and -not (Test-Path -LiteralPath $provenanceManifestPath -PathType Leaf)) {
                throw "Configured build provenance manifest is missing: $provenanceManifestPath"
            }

            $expectedArtifacts = @()
            if (-not $DryRun) {
                $releaseLabel = Invoke-CheckedPythonCommand -Arguments @(
                    'scripts/build_provenance.py',
                    'validate',
                    '--manifest',
                    $provenanceManifestPath,
                    '--packager',
                    'pyinstaller'
                ) -FailureMessage 'Build provenance does not match this PyInstaller release.'
                if ([string]::IsNullOrWhiteSpace($releaseLabel)) {
                    throw 'Build provenance validation did not return a release label.'
                }

                $executableSuffix = if (
                    [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
                ) { '.exe' } else { '' }
                $outputBase = "metroliza_P_$($releaseLabel.Trim())"
                if ($PyInstallerMode -in @('onefile', 'both')) {
                    $expectedArtifacts += Join-Path $repoRoot "dist/$outputBase$executableSuffix"
                }
                if ($PyInstallerMode -in @('onedir', 'both')) {
                    $expectedArtifacts += Join-Path $repoRoot (
                        "dist/${outputBase}_onedir/metroliza$executableSuffix"
                    )
                }
                foreach ($artifact in $expectedArtifacts) {
                    if (Test-Path -LiteralPath $artifact -PathType Leaf) {
                        Remove-Item -LiteralPath $artifact -Force
                    }
                }
            }

            if ($DryRun) {
                Write-Host '      Dry run: provenance validation, artifact checks, and sidecar staging will run after a real build.'
            }

            $pyInstallerSpecPaths = @(Get-PyInstallerSpecPathsForMode)
            foreach ($specPath in $pyInstallerSpecPaths) {
                if (-not (Test-Path -LiteralPath $specPath)) {
                    throw "PyInstaller spec file not found: $specPath"
                }
            }

            foreach ($specPath in $pyInstallerSpecPaths) {
                Invoke-CheckedPythonCommand -Arguments @(
                    '-m',
                    'PyInstaller',
                    '--noconfirm',
                    $specPath
                ) -FailureMessage "PyInstaller packaging failed for spec: $specPath"
            }

            if ($DryRun) {
                break
            }

            foreach ($artifact in $expectedArtifacts) {
                if (-not (Test-Path -LiteralPath $artifact -PathType Leaf)) {
                    throw "Expected packaged artifact is missing: $artifact"
                }
            }

            if ($writeNativeProductReceipt) {
                $onedir = Split-Path -Parent ($expectedArtifacts[0])
                $receiptArguments = @('-m', 'scripts.build_native_component_receipt', '--onedir', $onedir)
                foreach ($target in $selectedTargets) {
                    $receiptArguments += @('--module', $target.ModuleName)
                }
                Invoke-CheckedPythonCommand -Arguments $receiptArguments -FailureMessage 'Packaged native component version verification failed.'
            }

            $noticeArguments = @(
                'scripts/stage_release_notices.py',
                '--dist-dir',
                'dist'
            )
            $provenanceArguments = @(
                'scripts/build_provenance.py',
                'stage',
                '--manifest',
                $provenanceManifestPath
            )
            foreach ($artifact in $expectedArtifacts) {
                $noticeArguments += @('--artifact', $artifact)
                $provenanceArguments += @('--artifact', $artifact)
            }
            Invoke-CheckedPythonCommand -Arguments $noticeArguments -FailureMessage 'Failed to stage third-party notice sidecars.'
            Invoke-CheckedPythonCommand -Arguments $provenanceArguments -FailureMessage 'Failed to stage exact artifact provenance sidecars.'
        }
    }

    Write-Host '[6/6] Done'
    Write-Host '      Native build/package helper completed successfully.'
}
finally {
    if ($null -eq $originalBuildProvenancePath) {
        Remove-Item Env:METROLIZA_BUILD_PROVENANCE_PATH -ErrorAction SilentlyContinue
    }
    else {
        $env:METROLIZA_BUILD_PROVENANCE_PATH = $originalBuildProvenancePath
    }
    $env:METROLIZA_BUILD_TIMESTAMP_UTC = $originalBuildTimestamp
    $env:METROLIZA_NATIVE_PRODUCT_VERSION = $originalNativeProductVersion
    Pop-Location
}
