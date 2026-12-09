@echo off
cd /d "%~dp0"
where python >nul 2>nul || (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo During setup tick "Add python.exe to PATH", then run this file again.
  pause
  exit /b 1
)
where ffmpeg >nul 2>nul || (
  echo ffmpeg is not installed. Installing it with winget...
  winget install -e --id Gyan.FFmpeg
  echo Close this window and run this file again so Windows finds ffmpeg.
  pause
  exit /b 1
)
python -c "import flask, yt_dlp, edge_tts, PIL, requests, anthropic" 2>nul || (
  echo Installing required packages...
  python -m pip install -r requirements.txt
)
python -m pip install -q -U yt-dlp
python app.py --network
pause
