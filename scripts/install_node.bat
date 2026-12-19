@echo off
setlocal EnableExtensions
title 模块一框架 - 安装前端依赖
cd /d "%~dp0.."

where npm >nul 2>&1
if errorlevel 1 (
  echo [错误] 未找到 Node.js / npm，请先安装 Node.js 20 及以上版本。
  exit /b 1
)

rem 国内网络使用 Electron 镜像；如需官方源，启动前自行清空该变量
set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
call npm install
if errorlevel 1 (
  echo [错误] npm install 失败，请检查网络或 npm 源。
  exit /b 1
)
echo [完成] 前端依赖已安装
exit /b 0
