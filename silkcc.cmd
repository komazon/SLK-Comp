@echo off
setlocal
if not defined SILK_C_COMP_HOME set "SILK_C_COMP_HOME=%~dp0"
set "SILKCC_HOME=%SILK_C_COMP_HOME%"
if not exist "%SILKCC_HOME%\silkcc.py" (
  echo error: SILK_C_COMP_HOME does not contain silkcc.py: "%SILKCC_HOME%" 1>&2
  exit /b 2
)
if /i "%~1"=="make" goto run_make
set "HAS_TARGET="
for %%A in (%*) do if /i "%%~A"=="--target" set "HAS_TARGET=1"
if defined HAS_TARGET goto run_compile
if defined SILKCC_TARGET (
  python "%SILKCC_HOME%\silkcc.py" --target "%SILKCC_TARGET%" %*
) else (
  python "%SILKCC_HOME%\silkcc.py" --target silk-os %*
)
exit /b %ERRORLEVEL%

:run_compile
python "%SILKCC_HOME%\silkcc.py" %*
exit /b %ERRORLEVEL%

:run_make
python "%SILKCC_HOME%\silkcc_make.py" %*
exit /b %ERRORLEVEL%
