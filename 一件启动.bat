@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

echo ==========================================
echo    学习通答题台 - 启动
echo ==========================================

where python >nul 2>nul
if errorlevel 1 (
  echo [提示] 没找到 Python，需要 3.8 或更高版本。
  echo.
  choice /c YN /t 20 /d Y /m "要自动下载并安装 Python 3.8.10 吗"
  if errorlevel 2 (
    echo [错误] 没有 Python 无法启动，请手动安装并勾选 "Add Python to PATH"。
    pause
    exit /b 1
  )
  echo [安装] 正在下载 Python 3.8.10（华为镜像，失败自动换官网）...
  set "PYEXE=%TEMP%\python-3.8.10-amd64.exe"
  if exist "%PYEXE%" del /f /q "%PYEXE%"
  curl -L --fail -o "%PYEXE%" https://mirrors.huaweicloud.com/python/3.8.10/python-3.8.10-amd64.exe
  if not exist "%PYEXE%" (
    echo [安装] 华为镜像失败，改用 python.org ...
    curl -L --fail -o "%PYEXE%" https://www.python.org/ftp/python/3.8.10/python-3.8.10-amd64.exe
  )
  if not exist "%PYEXE%" (
    echo [错误] 下载 Python 安装包失败，请检查网络，或手动安装 Python 3.8+。
    pause
    exit /b 1
  )
  echo [安装] 正在静默安装（1-2 分钟，请稍等）...
  "%PYEXE%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1
  set "PATH=%LOCALAPPDATA%\Programs\Python\Python38;%LOCALAPPDATA%\Programs\Python\Python38\Scripts;%PATH%"
  where python >nul 2>nul
  if errorlevel 1 (
    echo [错误] 安装完成但仍找不到 python，请手动安装并勾选 "Add Python to PATH"。
    pause
    exit /b 1
  )
  echo [安装] Python 安装完成。
)

echo [检查] 正在检查依赖库...
python -c "import flask, DrissionPage, lxml, PIL, numpy, requests" >nul 2>nul
if not errorlevel 1 (
  echo [检查] 依赖已齐全，跳过安装。
  goto env_ok
)

echo [安装] 缺少依赖，开始用镜像安装（清华源，稍等）...
set "MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple"
python -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" -i %MIRROR%
if errorlevel 1 (
  echo [安装] 清华源失败，改用阿里云...
  set "MIRROR=https://mirrors.aliyun.com/pypi/simple"
  python -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" -i %MIRROR%
)
if errorlevel 1 (
  echo [安装] 普通安装失败，尝试只装到当前用户...
  python -m pip install --user --disable-pip-version-check -r "%~dp0requirements.txt" -i %MIRROR%
)
if errorlevel 1 (
  echo.
  echo [错误] 依赖安装失败，请检查网络后重试，或手动运行：
  echo        python -m pip install -r requirements.txt
  pause
  exit /b 1
)

python -c "import flask, DrissionPage, lxml, PIL, numpy, requests" >nul 2>nul
if errorlevel 1 (
  echo [错误] 装完还是导入失败，请检查 Python 环境（是否装到了别的解释器）。
  pause
  exit /b 1
)
echo [安装] 依赖安装完成。

:env_ok
if /i "%~1"=="/check" (
  echo [检查] 环境检查通过。
  exit /b 0
)

netstat -ano | findstr ":8000" | findstr "LISTENING" >nul 2>nul
if not errorlevel 1 (
  echo.
  echo [提示] 8000 端口已经有程序在跑，多半是旧版还没关。
  echo        改过代码的话，先关掉那个命令行窗口再启动，否则看到的还是旧界面。
  echo        已有服务: http://127.0.0.1:8000
  start "" http://127.0.0.1:8000
  pause
  exit /b 0
)

echo [启动] 正在启动，稍等会自动打开浏览器...
python "%~dp0run.py"
echo.
echo [退出] 程序已退出。
pause
