@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PYTHON="
where py >nul 2>nul
if not errorlevel 1 (
    py -3.12 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PYTHON=py -3.12"
)
if not defined PYTHON (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "PYTHON="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
    )
)
if not defined PYTHON (
    where python >nul 2>nul
    if not errorlevel 1 set "PYTHON=python"
)
if not defined PYTHON (
    echo [错误] 未找到 Python，请安装 Python 3.12。
    pause
    exit /b 1
)

echo [1/2] 安装/确认依赖 ...
%PYTHON% -m pip install -r requirements.txt
if errorlevel 1 (
    echo [错误] 依赖安装失败。
    pause
    exit /b 1
)

echo [2/2] 使用 PyInstaller 打包（无控制台窗口）...
if exist "dist\StockFloat" rmdir /s /q "dist\StockFloat"
%PYTHON% -m PyInstaller --noconfirm --clean --windowed --name StockFloat --add-data "config\default_settings.json;config" --collect-all pyqtgraph --collect-all eltdx main.py
if errorlevel 1 (
    echo [错误] 打包失败，请查看上方日志。
    pause
    exit /b 1
)

echo.
echo 打包完成：dist\StockFloat\StockFloat.exe
echo 首次运行会在 %LOCALAPPDATA%\StockFloat 下创建配置、缓存与日志。
pause
endlocal
