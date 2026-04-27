@echo off
set FLASK_DEBUG=1
python -m pip install -r requirements.txt
python app.py
pause
