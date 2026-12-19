@echo off
setlocal EnableExtensions
title 模块一框架 - 打包
cd /d "%~dp0.."

call scripts\install_backend.bat
if errorlevel 1 exit /b 1
call scripts\install_node.bat
if errorlevel 1 exit /b 1

echo [打包] electron-builder ...
call npm run dist
if errorlevel 1 (
  echo [错误] 打包失败。
  exit /b 1
)
echo [完成] 产物在 dist\ 目录
exit /b 0
