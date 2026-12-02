@echo off
chcp 936 >nul
cd /d "%~dp0"
echo [安装] 用清华镜像安装 requirements.txt ...
python -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo [安装] 清华源失败，改用阿里云 ...
  python -m pip install --disable-pip-version-check -r "%~dp0requirements.txt" -i https://mirrors.aliyun.com/pypi/simple
)
if errorlevel 1 (
  echo [错误] 安装失败，请检查网络。
  pause
  exit /b 1
)
echo [完成] 依赖已安装。
pause
