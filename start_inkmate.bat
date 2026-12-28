@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==================================================
echo   墨伴 InkMate V1.5 本地工作台启动器
echo ==================================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.11 或以上版本并勾选添加到 PATH。
    echo.
    pause
    exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 (
    echo [错误] 缺少后端运行依赖（fastapi / uvicorn）。
    echo 请先在本目录打开终端并执行以下命令安装依赖：
    echo     python -m pip install -r backend/requirements.txt
    echo.
    pause
    exit /b 1
)

echo [提示] 正在启动本地服务（监听 0.0.0.0:18000），2 秒后将自动打开浏览器：
echo        电脑工作台：http://127.0.0.1:18000
echo        手机传图：与电脑连接同一 Wi-Fi 后，点击页面右上角「手机传图」扫码即可秒传照片
echo        （若 Windows 防火墙首次弹窗，请勾选「专用网络」允许访问）
echo [提示] 使用完毕后，在此窗口按 Ctrl+C 或直接关闭窗口即可停止服务。
echo.

start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:18000"
python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 18000

if errorlevel 1 (
    echo.
    echo [提示] 服务异常退出，请查看上方日志信息。
    pause
)
