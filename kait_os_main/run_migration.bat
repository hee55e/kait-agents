@echo off
REM ============================================================================
REM KAIT Database Migration Script
REM
REM IMPORTANT: ONLY use Alembic for database migrations!
REM The old migrations/ folder has been archived to _archive_migrations/
REM
REM Usage:
REM   run_migration.bat           - Apply all pending migrations
REM   python -m alembic current   - Check current migration version
REM   python -m alembic history   - View migration history
REM ============================================================================

echo.
echo ========================================
echo KAIT Database Migration (Alembic)
echo ========================================
echo.

call venv\Scripts\activate

echo Checking current migration status...
python -m alembic current
echo.

echo Applying pending migrations...
python -m alembic upgrade head

if %ERRORLEVEL% EQU 0 (
    echo.
    echo ========================================
    echo ✓ Migrations completed successfully!
    echo ========================================
) else (
    echo.
    echo ========================================
    echo × Migration failed! Check errors above.
    echo ========================================
)

echo.
pause