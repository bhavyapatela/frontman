from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import TracebackType

from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from frontman.core.errors import ConfigurationError, DatabaseError


@dataclass(frozen=True, slots=True)
class DatabaseIdentity:
    """Credential-free PostgreSQL target identity."""

    drivername: str
    host: str
    port: int
    database: str

    def as_tuple(self) -> tuple[str, int, str]:
        """Return normalized (host, port, database) tuple for isolation checks."""
        return (self.host, self.port, self.database)

    def __str__(self) -> str:
        return f"{self.drivername}://{self.host}:{self.port}/{self.database}"


def get_db_identity(database_url: SecretStr | str) -> DatabaseIdentity:
    """Extract normalized host/port/database identity without exposing credentials."""
    raw = database_url.get_secret_value() if isinstance(database_url, SecretStr) else database_url
    try:
        parsed = make_url(raw)
    except Exception as exc:
        raise DatabaseError(
            "Invalid database URL format.",
            code="INVALID_DATABASE_URL",
            recoverable=False,
        ) from exc

    return DatabaseIdentity(
        drivername=parsed.drivername or "postgresql",
        host=(parsed.host or "localhost").lower(),
        port=parsed.port or 5432,
        database=parsed.database or "",
    )


def create_db_engine(
    database_url: SecretStr,
    *,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> Engine:
    return create_engine(
        database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def session_scope(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_db_connection(engine: Engine) -> bool:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


def ping_database(engine: Engine) -> bool:
    """Return True if database responds to SELECT 1, False on SQLAlchemyError."""
    try:
        return check_db_connection(engine)
    except SQLAlchemyError:
        return False


class DatabaseSessionManager:
    """Managed SQLAlchemy engine and session factory lifecycle wrapper."""

    def __init__(
        self,
        database_url: SecretStr | None = None,
        *,
        engine: Engine | None = None,
        pool_size: int = 5,
        max_overflow: int = 10,
    ) -> None:
        if database_url is None and engine is None:
            raise ConfigurationError(
                "Either database_url or engine must be provided to DatabaseSessionManager.",
                code="MISSING_DATABASE_CONFIG",
            )
        self._database_url = database_url
        self._owns_engine = engine is None
        if engine is not None:
            self._engine = engine
        else:
            assert database_url is not None
            self._engine = create_db_engine(
                database_url,
                pool_size=pool_size,
                max_overflow=max_overflow,
            )
        self._session_factory = create_session_factory(self._engine)

    @property
    def engine(self) -> Engine:
        return self._engine

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    @contextmanager
    def session(self) -> Iterator[Session]:
        with session_scope(self._session_factory) as session:
            yield session

    def ping(self) -> bool:
        return ping_database(self._engine)

    def identity(self) -> DatabaseIdentity:
        if self._database_url is not None:
            return get_db_identity(self._database_url)
        url = self._engine.url
        return DatabaseIdentity(
            drivername=url.drivername or "postgresql",
            host=(url.host or "localhost").lower(),
            port=url.port or 5432,
            database=url.database or "",
        )

    def dispose(self) -> None:
        self._engine.dispose()

    def __enter__(self) -> "DatabaseSessionManager":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self._owns_engine:
            self.dispose()
