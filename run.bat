@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem 优先使用 py -3.12，其次使用固定安装路径，最后回退到 PATH 中的 python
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
    echo [错误] 未找到 Python。请先安装 Python 3.12 并加入 PATH。
    pause
    exit /b 1
)

%PYTHON% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [错误] StockFloat 需要 Python 3.10 以上版本，推荐 Python 3.12。
    %PYTHON% --version
    pause
    exit /b 1
)

%PYTHON% -c "import PySide6" >nul 2>nul
if errorlevel 1 (
    echo 缺少依赖，正在安装 requirements.txt ...
    %PYTHON% -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查 Python 版本与网络连接。
        pause
        exit /b 1
    )
)

echo 正在启动 StockFloat ...
%PYTHON% main.py
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [错误] StockFloat 退出，代码 %RC%。
    echo 日志目录：%LOCALAPPDATA%\StockFloat\logs
    pause
)
endlocal
