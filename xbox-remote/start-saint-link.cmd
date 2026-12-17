@echo off
rem Saint Link: start the Xbox stream for Saint on MARK-1.
rem First run only: run "npm install" and "npm run build", then "npm run auth" and enter the code it shows.
cd /d "%~dp0"
if not exist node_modules ( call npm install --no-audit --no-fund || exit /b 1 )
if not exist dist\bin\saint.js ( call npm run build || exit /b 1 )
if not exist saint.config.json copy saint.config.example.json saint.config.json >nul
if not exist .xbox.tokens.json (
  echo No Xbox sign-in yet. A code will appear below: open the link on any device and enter it.
  call node dist\bin\saint.js auth || exit /b 1
)
node dist\bin\saint.js
