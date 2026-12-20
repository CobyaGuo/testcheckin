@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================
echo  desk-tools 一键依赖安装（Windows）
echo ============================================
echo.

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PY=python"
    ) else (
        echo [错误] 未找到 Python，请先安装 Python 3.10+ 并勾选 Add Python to PATH
        exit /b 1
    )
)

echo [1/4] 升级 pip ...
%PY% -m pip install --upgrade pip
if %errorlevel% neq 0 (
    echo [错误] pip 升级失败
    exit /b 1
)

echo [2/4] 安装运行依赖（requirements.txt）...
%PY% -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo [错误] 依赖安装失败
    exit /b 1
)

echo [3/4] 校验依赖 ...
%PY% -c "import webview, paramiko, PySide6, clr; print('  pywebview', webview.__version__); print('  paramiko', paramiko.__version__); print('  PySide6  OK'); print('  pythonnet OK')"
if %errorlevel% neq 0 (
    echo [错误] 依赖校验失败
    exit /b 1
)

echo [4/4] 检查 WebView2 Runtime ...
reg query "HKLM\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" /v pv >nul 2>nul
if %errorlevel% neq 0 (
    reg query "HKCU\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" /v pv >nul 2>nul
)
if %errorlevel% neq 0 (
    echo [警告] 未检测到 WebView2 Runtime，三款工具均无法启动。
    echo         请到 aka.ms/webview2 下载安装 Evergreen Runtime。
) else (
    echo.   WebView2 Runtime 已安装
)

echo.
echo 完成。在上级目录（desk-tools）运行 FileMap.pyw / CommandMap.pyw / SSHMap.pyw 启动工具。
echo 回归测试：在仓库根目录运行 py -3 .workbuddy\run_regression.py
endlocal
