@echo off
setlocal EnableExtensions
title 模块一框架 - 开发模式
cd /d "%~dp0.."

if not exist ".deps\fastapi" (
  call scripts\install_backend.bat
  if errorlevel 1 exit /b 1
)
if not exist "node_modules\electron" (
  call scripts\install_node.bat
  if errorlevel 1 exit /b 1
)
call npm start
