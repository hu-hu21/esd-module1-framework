@echo off
setlocal EnableExtensions
title 模块一 - 双专家矿山评审
cd /d "%~dp0"

if exist "ESD Module1 Framework.exe" (
  start "" "ESD Module1 Framework.exe"
  exit /b 0
)
if exist "dist\win-unpacked\ESD Module1 Framework.exe" (
  start "" "dist\win-unpacked\ESD Module1 Framework.exe"
  exit /b 0
)
if not exist "node_modules\electron" (
  echo [提示] 尚未安装依赖，请先运行 安装模块一.bat。
  pause
  exit /b 1
)
call npx electron .
