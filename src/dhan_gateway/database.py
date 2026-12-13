"""
Database module for dhan-gateway.

Token storage and request logs via SQLAlchemy. Works on SQLite (default) and
PostgreSQL; tables are created on startup with `create_all`.
"""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Generator, Optional

from sqlalchemy import JSON, Boolean, Column, DateTime, Integer, String, Text, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.types import TypeDecorator

from dhan_gateway.config import get_config

# Setup logging
logger = logging.getLogger(__name__)

config = get_config()


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetime that round-trips on SQLite (which drops tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value, dialect):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _create_engine(database_url: str):
    url = make_url(database_url)
    if url.get_backend_name() == 'sqlite':
        if url.database and url.database != ':memory:':
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)
        # The gunicorn worker serves requests from several threads
        return create_engine(url, connect_args={"check_same_thread": False}, hide_parameters=True)
    # hide_parameters keeps bound values (i.e. the access token) out of logs and error strings
    return create_engine(
        url, pool_size=10, max_overflow=20, pool_pre_ping=True, pool_recycle=300, hide_parameters=True
    )


engine = _create_engine(config.DATABASE_URL)

# expire_on_commit=False: rows are read after their session is closed
SessionLocal = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
Base = declarative_base()


# Database Models
class DhanHQToken(Base):
    """Model for DhanHQ authentication tokens."""
    __tablename__ = 'dhanhq_tokens'

    id = Column(Integer, primary_key=True, index=True)
    access_token = Column(Text, nullable=False)
    client_id = Column(String(50))
    client_name = Column(String(100))
    expires_at = Column(UTCDateTime, nullable=False)
    is_active = Column(Boolean, default=True)
    auth_method = Column(String(50), default='manual')
    last_used = Column(UTCDateTime)
    created_at = Column(UTCDateTime, default=_utcnow)
    updated_at = Column(UTCDateTime, default=_utcnow, onupdate=_utcnow)
    last_renewed_at = Column(UTCDateTime, nullable=True)
    renewal_count = Column(Integer, default=0)
    last_renewal_result = Column(String(20), nullable=True)


class DhanHQAPILog(Base):
    """Model for logging API requests and responses."""
    __tablename__ = 'dhanhq_api_logs'

    id = Column(Integer, primary_key=True, index=True)
    endpoint = Column(String(255), nullable=False)
    method = Column(String(10), default='GET')
    request_params = Column(JSON)
    response_status = Column(Integer)
    response_time_ms = Column(Integer)
    cache_hit = Column(Boolean, default=False)
    error_message = Column(Text)
    dhanhq_api_call = Column(Boolean, default=False)
    created_at = Column(UTCDateTime, default=_utcnow)


# Database connection and session management
def get_db() -> Generator[Session, None, None]:
    """Get database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_db_session() -> Session:
    """Get database session (direct)."""
    return SessionLocal()


def init_database():
    """Initialize database tables."""
    try:
        # Create all tables
        Base.metadata.create_all(bind=engine)
        logger.info("Database tables initialized successfully")
        return True
    except Exception as e:
        logger.error(f"Failed to initialize database: {str(e)}")
        return False


def test_database_connection() -> bool:
    """Test database connectivity."""
    try:
        db = get_db_session()
        # Use SQLAlchemy text() construct for compatibility with SQLAlchemy 2.x
        result = db.execute(text("SELECT 1")).fetchone()
        db.close()
        if result:
            logger.info("Database connection test successful")
            return True
        return False
    except Exception as e:
        logger.error(f"Database connection test failed: {str(e)}")
        return False


# Token Management Functions
def save_token(access_token: str, client_id: str, client_name: str = None,
               expires_at: datetime = None, auth_method: str = 'manual') -> DhanHQToken:
    """
    Save new token to database and deactivate old tokens.

    Args:
        access_token: DhanHQ JWT access token
        client_id: DhanHQ client ID
        client_name: Client name from DhanHQ response
        expires_at: Token expiry time (defaults to 24 hours from now)
        auth_method: How token was obtained ('manual', 'oauth', 'auto_renewed')

    Returns:
        DhanHQToken: Saved token record
    """
    db = get_db_session()
    try:
        # Default expiry to 24 hours from now if not provided
        if not expires_at:
            expires_at = datetime.now(timezone.utc).replace(microsecond=0) + \
                        timedelta(hours=24)

        # Deactivate all existing tokens
        db.query(DhanHQToken).update({"is_active": False})

        # Create new token record
        new_token = DhanHQToken(
            access_token=access_token,
            client_id=client_id,
            client_name=client_name,
            expires_at=expires_at,
            is_active=True,
            auth_method=auth_method
        )

        db.add(new_token)
        db.commit()
        db.refresh(new_token)

        logger.info(f"Token saved successfully. ID: {new_token.id}, Expires: {expires_at}")
        return new_token

    except Exception as e:
        db.rollback()
        logger.error(f"Failed to save token: {str(e)}")
        raise
    finally:
        db.close()


def get_active_token() -> Optional[DhanHQToken]:
    """
    Get currently active token that hasn't expired.

    Returns:
        DhanHQToken or None: Active token if available
    """
    db = get_db_session()
    try:
        current_time = datetime.now(timezone.utc)

        token = db.query(DhanHQToken).filter(
            DhanHQToken.is_active.is_(True),
            DhanHQToken.expires_at > current_time
        ).order_by(DhanHQToken.created_at.desc()).first()

        if token:
            # Update last_used timestamp
            token.last_used = current_time
            db.commit()
            logger.debug(f"Active token found. ID: {token.id}")
        else:
            logger.warning("No active token found")

        return token

    except Exception as e:
        logger.error(f"Failed to get active token: {str(e)}")
        return None
    finally:
        db.close()


def get_token_status() -> Dict[str, Any]:
    """
    Get current token status information.

    Returns:
        Dict with token status details including renewal tracking
    """
    token = get_active_token()

    if not token:
        return {
            "has_token": False,
            "is_valid": False,
            "expires_at": None,
            "minutes_until_expiry": None,
            "requires_refresh": True,
            "last_renewed_at": None,
            "renewal_count": 0,
            "last_renewal_result": None,
        }

    current_time = datetime.now(timezone.utc)
    minutes_until_expiry = (token.expires_at - current_time).total_seconds() / 60
    requires_refresh = minutes_until_expiry < config.TOKEN_REFRESH_BUFFER_MINUTES

    return {
        "has_token": True,
        "is_valid": token.expires_at > current_time,
        "expires_at": token.expires_at.isoformat(),
        "minutes_until_expiry": int(minutes_until_expiry),
        "requires_refresh": requires_refresh,
        "auth_method": token.auth_method,
        "client_id": token.client_id,
        "last_renewed_at": token.last_renewed_at.isoformat() if token.last_renewed_at else None,
        "renewal_count": token.renewal_count or 0,
        "last_renewal_result": token.last_renewal_result,
    }


def update_token_renewal(
    new_access_token: str,
    new_expires_at: datetime,
    result: str = 'success',
) -> bool:
    """
    Update the active token row in place after a successful renewal.

    Args:
        new_access_token: Fresh JWT token from generateAccessToken
        new_expires_at: New expiry timestamp from generateAccessToken
        result: 'success' or 'failed'

    Returns:
        bool: True if update succeeded
    """
    db = get_db_session()
    try:
        current_time = datetime.now(timezone.utc)
        token = db.query(DhanHQToken).filter(DhanHQToken.is_active.is_(True)).first()

        if not token:
            if result != 'success':
                return False
            # First token ever generated (cold start): nothing to update in place
            token = DhanHQToken(client_id=config.DHANHQ_CLIENT_ID, is_active=True)
            db.add(token)

        if result == 'success':
            token.access_token = new_access_token
            token.expires_at = new_expires_at
            token.renewal_count = (token.renewal_count or 0) + 1
            token.auth_method = 'auto_renewed'

        token.last_renewed_at = current_time
        token.last_renewal_result = result

        db.commit()
        logger.info(
            f"Token renewal recorded: result={result}, "
            f"new_expiry={new_expires_at if result == 'success' else 'unchanged'}, "
            f"renewal_count={token.renewal_count}"
        )
        return True

    except Exception as e:
        db.rollback()
        logger.error(f"Failed to update token renewal: {str(e)}")
        return False
    finally:
        db.close()


def mark_renewal_failed() -> bool:
    """Mark the active token's last renewal attempt as failed."""
    db = get_db_session()
    try:
        current_time = datetime.now(timezone.utc)
        token = db.query(DhanHQToken).filter(DhanHQToken.is_active.is_(True)).first()
        if not token:
            return False
        token.last_renewed_at = current_time
        token.last_renewal_result = 'failed'
        db.commit()
        return True
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to mark renewal failed: {str(e)}")
        return False
    finally:
        db.close()


# API Logging Functions
def log_api_request(endpoint: str, method: str = 'GET', request_params: Dict = None,
                   response_status: int = None, response_time_ms: int = None,
                   cache_hit: bool = False, error_message: str = None,
                   dhanhq_api_call: bool = False) -> bool:
    """
    Log API request details.

    Args:
        endpoint: API endpoint called
        method: HTTP method
        request_params: Request parameters
        response_status: HTTP response status
        response_time_ms: Response time in milliseconds
        cache_hit: Whether response came from cache
        error_message: Error message if any
        dhanhq_api_call: Whether this made actual DhanHQ API call

    Returns:
        bool: Success status
    """
    db = get_db_session()
    try:
        log_entry = DhanHQAPILog(
            endpoint=endpoint,
            method=method,
            request_params=request_params,
            response_status=response_status,
            response_time_ms=response_time_ms,
            cache_hit=cache_hit,
            error_message=error_message,
            dhanhq_api_call=dhanhq_api_call
        )

        db.add(log_entry)
        db.commit()
        return True

    except Exception as e:
        db.rollback()
        logger.error(f"Failed to log API request: {str(e)}")
        return False
    finally:
        db.close()


# Utility functions
def get_database_stats() -> Dict[str, Any]:
    """Get database statistics."""
    db = get_db_session()
    try:
        stats = {}

        # Token stats
        token_count = db.query(DhanHQToken).count()
        active_token_count = db.query(DhanHQToken).filter(DhanHQToken.is_active.is_(True)).count()

        # API log stats
        api_log_count = db.query(DhanHQAPILog).count()

        stats = {
            "tokens": {
                "total": token_count,
                "active": active_token_count
            },
            "api_logs": {
                "total": api_log_count
            }
        }

        return stats

    except Exception as e:
        logger.error(f"Failed to get database stats: {str(e)}")
        return {}
    finally:
        db.close()
