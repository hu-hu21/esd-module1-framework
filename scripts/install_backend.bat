@echo off
setlocal EnableExtensions
title 模块一框架 - 安装后端依赖
cd /d "%~dp0.."

set "PY="
where py >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  where python >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  echo [错误] 未找到 Python 3.11 及以上版本。
  echo        请安装 Python，或把便携版 python-embed 放到项目根目录。
  exit /b 1
)

if exist "python-embed\python.exe" (
  python-embed\python.exe -m pip --version >nul 2>&1
  if not errorlevel 1 set "PY=python-embed\python.exe"
)

echo [1/2] 升级 pip ...
%PY% -m pip install --upgrade pip
echo [2/2] 安装后端依赖到 .deps ...
%PY% -m pip install --target .deps -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo [提示] 镜像源安装失败，改用默认源重试 ...
  %PY% -m pip install --target .deps -r requirements.txt
)
if errorlevel 1 (
  echo [错误] 后端依赖安装失败，请检查网络后重试。
  exit /b 1
)
echo [完成] 后端依赖已安装到 .deps
exit /b 0
