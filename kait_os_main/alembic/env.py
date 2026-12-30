import os
import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import engine_from_config, pool

from alembic import context

# Add project root (KAIT/) to path so we can import kait_os_main package
try:
    # app_paths를 찾기 위해 잠시 현재 파일 기준으로 sys.path에 추가
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from kait_os_main.services.system import app_paths

    # 실제 프로젝트 루트 (kait_os_main의 부모) 추가
    project_root = app_paths.get_package_root().parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
except ImportError:
    # Fallback if app_paths cannot be imported
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    # Alembic runs inside the already-configured API process during startup.
    # The logging.config default disables every pre-existing non-root logger,
    # which hides the application/Uvicorn diagnostics that explain a failed
    # migration and the ensuing lifespan rollback.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# add your model's MetaData object here
# for 'autogenerate' support
import kait_os_main.db_models.chat_memory  # noqa: F401
import kait_os_main.db_models.chat_session  # noqa: F401
import kait_os_main.db_models.corpus  # noqa: F401
import kait_os_main.db_models.feedback  # noqa: F401
import kait_os_main.db_models.portfolio  # noqa: F401
import kait_os_main.db_models.models  # noqa: F401  # This includes AIInstance, ProcessorUnit, etc.
import kait_os_main.db_models.session_image  # noqa: F401
import kait_os_main.db_models.user  # noqa: F401
import kait_os_main.db_models.world_session  # noqa: F401
from kait_os_main.db_models.database import Base

target_metadata = Base.metadata


def get_url() -> str:
    # Try to import from kait_os_main.core.config first
    try:
        from kait_os_main.core.config import config

        return config.get_database_url(async_mode=False)
    except ImportError:
        # Fall back to environment variables
        from kait_os_main.config.bootstrap import load_env

        load_env()
        DB_HOST = os.getenv("DB_HOST", "localhost")
        DB_PORT = os.getenv("DB_PORT", "5432")
        DB_NAME = os.getenv("DB_NAME", "kait_os_main_db")
        DB_USER = os.getenv("DB_USER", "postgres")
        DB_PASSWORD = os.getenv("DB_PASSWORD", "")
        return f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"


def run_migrations_offline():
    url = get_url()
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, compare_type=True)

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    configuration = config.get_section(config.config_ini_section)
    configuration["sqlalchemy.url"] = get_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
