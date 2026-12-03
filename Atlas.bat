@echo off
REM Run Atlas from source (needs Python 3.11+ from python.org or the Microsoft Store).
cd /d "%~dp0"
start "" pythonw -m atlas %*
