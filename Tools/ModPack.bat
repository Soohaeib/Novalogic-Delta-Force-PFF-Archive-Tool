@echo off
setlocal enabledelayedexpansion

:start
cls
echo ============================================
echo Novalogic Delta Force Pack PFF Archive Batch
echo ============================================
echo 1. Load/Create archive from script directory
echo 2. Copy and open archive from location
echo 3. Exit
echo ============================================
set /p choice="Please choose an option (1-3): "

if "%choice%"=="1" goto createpff
if "%choice%"=="2" goto openpff
if "%choice%"=="3" goto exit
echo.
echo Invalid choice. Please enter a valid option.
pause
goto start

:createpff
cls
set /p archive="Enter the archive name: "
set archive=%archive%
echo PFF Archive: %archive%
pause
goto menu

:openpff
cls
echo Opening a GUI window to select an existing .PFF archive...
for /f "usebackq tokens=*" %%A in (`powershell -command "[System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms') | Out-Null; $OpenFileDialog = New-Object System.Windows.Forms.OpenFileDialog; $OpenFileDialog.Filter = 'PFF Files (*.pff)|*.pff'; $OpenFileDialog.InitialDirectory = [System.Environment]::GetFolderPath('Desktop'); if($OpenFileDialog.ShowDialog() -eq 'OK') {$OpenFileDialog.FileName}"`) do (
    set selectedfile=%%A
)

if "%selectedfile%"=="" (
    echo No archive selected. Returning to menu.
    pause
    goto start
)

echo Selected file: %selectedfile%
for %%I in ("%selectedfile%") do set archive=%%~nxI

copy "%selectedfile%" .
echo %archive% is copied to the script's root directory.
pause
goto menu

:menu
cls
echo ============================================
echo Novalogic Delta Force Pack PFF Archive Batch
echo Archive in use: %archive%
echo ============================================
echo 1. Add/replace file(s) in the archive
echo 2. Remove file(s) from the archive
echo 3. Optimize the archive
echo 4. Exit
echo ============================================
set /p action="Please choose an option (1-4): "

if "%action%"=="1" goto addfiles
if "%action%"=="2" goto removefile
if "%action%"=="3" goto optimizefile
if "%action%"=="4" goto exit
echo.
echo Invalid choice. Please enter a valid option.
pause
goto menu

:addfiles
cls
echo Enter filenames to ADD (with extension), one per line.
echo The operation will execute IMMEDIATELY after each file is entered.
echo To finish and return to the menu, press ENTER on an empty line.
echo =========================================================

:add_loop_instant
set "filename="  :: **FIX: Clears the variable before getting new input**
set /p "filename=File to ADD (or ENTER to finish): "

if "%filename%"=="" goto menu 

:: Execute the command immediately for the single file
set Acommand=pack %archive% +%filename%
echo.
echo Executing: !Acommand!
!Acommand!

goto add_loop_instant

:removefile
cls
echo Enter filenames to REMOVE (with extension), one per line.
echo The operation will execute IMMEDIATELY after each file is entered.
echo To finish and return to the menu, press ENTER on an empty line.
echo =========================================================

:remove_loop_instant
set "filename="  :: **FIX: Clears the variable before getting new input**
set /p "filename=File to REMOVE (or ENTER to finish): "

if "%filename%"=="" goto menu

:: Execute the command immediately for the single file
set Rcommand=pack %archive% -%filename%
echo.
echo Executing: !Rcommand!
!Rcommand!

goto remove_loop_instant

:optimizefile
cls
set Ocommand=pack %archive% /opt
echo Executing: !Ocommand!
!Ocommand!
pause
goto menu

:exit
exit