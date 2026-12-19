@echo off
setlocal EnableExtensions
title 模块一 - 安装依赖
cd /d "%~dp0"

echo ============================================
echo   模块一 · 双专家矿山评审（框架版）
echo   安装后端与前端依赖
echo ============================================
echo.

call scripts\install_backend.bat
if errorlevel 1 goto fail

call scripts\install_node.bat
if errorlevel 1 goto fail

echo.
echo [完成] 依赖安装完成。
echo        运行 启动模块一.bat 启动开发版；
echo        运行 scripts\build.bat 打包 Windows 安装包。
pause
exit /b 0

:fail
echo.
echo [失败] 依赖安装未完成，请查看上方错误信息。
pause
exit /b 1
