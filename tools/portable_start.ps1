param([switch]$PrepareOnly)

$ErrorActionPreference = 'Stop'
$root = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$runtime = Join-Path $root 'runtime'
$lock = $null
$transcribing = $false

# 诊断低完整性，不在便携启动时静默修改整棵目录的完整性标签。
# SDDL 的 SID 和 LW 别名不随系统语言变化；读取不了时不推断标签或白屏根因。
try {
    $sections = [System.Security.AccessControl.AccessControlSections]::All
    $sddl = (Get-Acl -LiteralPath $root -Audit).GetSecurityDescriptorSddlForm($sections)
    if ($sddl -match '\(ML;[^)]*;(?:LW|S-1-16-4096)\)') {
        Write-Warning '程序根目录带低完整性标签；如启动异常，建议把便携版放到普通用户目录再试。未修改权限。'
    }
} catch {
    Write-Verbose '无法读取完整性标签；未修改权限。'
}

function Test-PythonArchive($file) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) { return $false }
    $hash = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($file)
    try {
        $value = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
        return $value -eq '96694b50dcfde13d56e40346ddaa552a9cd650290e9b933cecf83c1d82226960'
    } finally {
        $stream.Dispose()
        $hash.Dispose()
    }
}

try {
    foreach ($name in @('runtime', 'runtime\tmp', 'runtime\python')) {
        $directory = Get-Item -LiteralPath (Join-Path $root $name) -ErrorAction SilentlyContinue
        if ($directory -and ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '运行目录需要保存在程序文件夹内。'
        }
    }
    $tmp = Join-Path $runtime 'tmp'
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    $env:TEMP = $env:TMP = $env:TMPDIR = $tmp
    $env:PYTHONNOUSERSITE = '1'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PIP_CONFIG_FILE = 'nul'
    $env:XDG_CACHE_HOME = Join-Path $runtime 'cache'
    $env:DOTNET_CLI_HOME = $runtime
    $env:DOTNET_BUNDLE_EXTRACT_BASE_DIR = Join-Path $runtime 'dotnet'
    Remove-Item Env:PYTHONHOME, Env:PYTHONPATH, Env:PIP_TARGET, Env:PIP_PREFIX, Env:PIP_USER -ErrorAction SilentlyContinue

    try {
        $lock = [IO.File]::Open((Join-Path $runtime 'prepare.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [IO.IOException] {
        exit 0
    }
    $log = Join-Path $runtime 'setup.log'
    $python = Join-Path $runtime 'python\python.exe'
    $pythonw = Join-Path $runtime 'python\pythonw.exe'
    if (!(Test-Path -LiteralPath (Join-Path $runtime 'deps_ok.json'))) {
        Start-Transcript -Path $log | Out-Null
        $transcribing = $true
    }
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        $archive = Join-Path $tmp 'python.tar.gz'
        $staging = Join-Path $tmp 'python-extract'
        $url = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261124/cpython-3.12.16%2B20261124-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
        if (!(Test-PythonArchive $archive)) {
            Write-Host '正在下载便携 Python 运行环境……'
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing -TimeoutSec 180
        }
        if (!(Test-PythonArchive $archive)) {
            throw 'Python 下载文件校验失败。'
        }
        New-Item -ItemType Directory -Force -Path $staging | Out-Null
        & (Join-Path $env:SystemRoot 'System32\tar.exe') -xf $archive -C $staging
        if ($LASTEXITCODE -ne 0) { throw '解压 Python 运行环境失败。' }
        Move-Item -LiteralPath (Join-Path $staging 'python') -Destination (Join-Path $runtime 'python')
        Remove-Item -LiteralPath $archive, $staging
    }
    $ErrorActionPreference = 'Continue'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    & $python -u (Join-Path $PSScriptRoot 'setup_env.py') 2>&1 | ForEach-Object { Write-Host $_ }
    $prepared = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($prepared -ne 0) { throw '运行环境准备失败。' }
    if (!$PrepareOnly) {
        Start-Process -FilePath $pythonw -ArgumentList ('"' + (Join-Path $PSScriptRoot 'gui.py') + '"') -WorkingDirectory $root -WindowStyle Hidden
    }
    exit 0
} catch {
    if ($lock -and !$transcribing) {
        Add-Content -LiteralPath (Join-Path $runtime 'setup.log') -Value $_ -Encoding UTF8
    }
    Write-Host $_ -ForegroundColor Red
    exit 1
} finally {
    if ($transcribing) { Stop-Transcript | Out-Null }
    if ($lock) { $lock.Dispose() }
}
