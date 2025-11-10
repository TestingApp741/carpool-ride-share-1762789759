import os
import logging
import logging.config
from logging.handlers import RotatingFileHandler
from typing import Optional, Dict, Any
import psycopg2
from psycopg2 import pool, OperationalError, sql
from dotenv import load_dotenv
import requests
from requests.exceptions import RequestException


# Load environment variables from .env file if present
def load_environment_variables(env_path: Optional[str] = None) -> None:
    """
    Load environment variables from a .env file into the process environment.

    Args:
        env_path (Optional[str]): Path to the .env file. Defaults to None, which loads from the current directory.
    """
    try:
        load_dotenv(dotenv_path=env_path, override=False)
    except Exception as e:
        logging.error(f"Failed to load environment variables from {env_path or '.env'}: {e}")


# Singleton Database Connection Pool
class DatabaseConnectionPool:
    """
    Singleton class managing a PostgreSQL connection pool.
    """

    _instance = None
    _pool: Optional[pool.ThreadedConnectionPool] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(DatabaseConnectionPool, cls).__new__(cls)
        return cls._instance

    def initialize_pool(
        self,
        minconn: int = 1,
        maxconn: int = 10,
        *,
        dbname: Optional[str] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
    ) -> None:
        """
        Initialize the connection pool with database credentials.

        Args:
            minconn (int): Minimum number of connections in the pool.
            maxconn (int): Maximum number of connections in the pool.
            dbname (Optional[str]): Database name.
            user (Optional[str]): Database user.
            password (Optional[str]): Database password.
            host (Optional[str]): Database host.
            port (Optional[int]): Database port.
        """
        if self._pool is not None:
            logging.warning("Database connection pool is already initialized.")
            return

        try:
            dbname = dbname or os.getenv("DB_NAME")
            user = user or os.getenv("DB_USER")
            password = password or os.getenv("DB_PASSWORD")
            host = host or os.getenv("DB_HOST", "localhost")
            port = port or int(os.getenv("DB_PORT", 5432))

            if not all([dbname, user, password]):
                raise ValueError("Database credentials are not fully set in environment variables.")

            self._pool = pool.ThreadedConnectionPool(
                minconn,
                maxconn,
                dbname=dbname,
                user=user,
                password=password,
                host=host,
                port=port,
            )
            logging.info("Database connection pool initialized successfully.")
        except (OperationalError, ValueError) as e:
            logging.error(f"Failed to initialize database connection pool: {e}")
            raise

    def get_connection(self):
        """
        Acquire a connection from the pool.

        Returns:
            psycopg2.extensions.connection: A database connection.

        Raises:
            psycopg2.OperationalError: If no connection is available.
        """
        if self._pool is None:
            raise RuntimeError("Connection pool is not initialized.")
        try:
            conn = self._pool.getconn()
            if conn.closed:
                # Connection is closed, discard and get a new one
                self._pool.putconn(conn, close=True)
                conn = self._pool.getconn()
            return conn
        except OperationalError as e:
            logging.error(f"Error acquiring database connection: {e}")
            raise

    def release_connection(self, conn) -> None:
        """
        Release a connection back to the pool.

        Args:
            conn: The connection to release.
        """
        if self._pool is None:
            logging.warning("Connection pool is not initialized; cannot release connection.")
            return
        try:
            self._pool.putconn(conn)
        except Exception as e:
            logging.error(f"Error releasing database connection: {e}")

    def close_all(self) -> None:
        """
        Close all connections in the pool.
        """
        if self._pool:
            self._pool.closeall()
            logging.info("All database connections closed.")


# Logger Factory
def create_logger(
    name: str,
    level: int = logging.INFO,
    log_file: Optional[str] = None,
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 5,
    fmt: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
) -> logging.Logger:
    """
    Create and configure a logger instance.

    Args:
        name (str): Logger name.
        level (int): Logging level.
        log_file (Optional[str]): Path to a log file. If None, logs only to console.
        max_bytes (int): Max size in bytes before rotating log file.
        backup_count (int): Number of backup files to keep.
        fmt (str): Log message format.

    Returns:
        logging.Logger: Configured logger instance.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)
    if logger.hasHandlers():
        logger.handlers.clear()

    formatter = logging.Formatter(fmt)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(level)
    ch.setFormatter(formatter)
    logger.addHandler(ch)

    # File handler with rotation
    if log_file:
        try:
            fh = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
            fh.setLevel(level)
            fh.setFormatter(formatter)
            logger.addHandler(fh)
        except Exception as e:
            logger.error(f"Failed to set up file logging at {log_file}: {e}")

    # Avoid logging sensitive environment variables
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    return logger


# Error Handling Helpers
class AppError(Exception):
    """
    Base class for application-specific errors.
    """

    def __init__(self, message: str, status_code: int = 500, payload: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.payload = payload or {}

    def to_dict(self) -> Dict[str, Any]:
        rv = dict(self.payload)
        rv["error"] = self.message
        return rv


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found"):
        super().__init__(message, status_code=404)


class UnauthorizedError(AppError):
    def __init__(self, message: str = "Unauthorized access"):
        super().__init__(message, status_code=401)


class BadRequestError(AppError):
    def __init__(self, message: str = "Bad request"):
        super().__init__(message, status_code=400)


def handle_app_error(error: AppError) -> Dict[str, Any]:
    """
    Format an AppError for API response.

    Args:
        error (AppError): The error instance.

    Returns:
        Dict[str, Any]: Dictionary with error details.
    """
    return error.to_dict()


# External API Wrappers
class ExternalAPIClient:
    """
    Facade for external API interactions.
    """

    def __init__(self, base_url: str, headers: Optional[Dict[str, str]] = None, timeout: int = 10):
        self.base_url = base_url.rstrip("/")
        self.headers = headers or {}
        self.timeout = timeout

    def _build_url(self, endpoint: str) -> str:
        return f"{self.base_url}/{endpoint.lstrip('/')}"

    def get(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self._build_url(endpoint)
        try:
            response = requests.get(url, headers=self.headers, params=params, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except RequestException as e:
            logging.error(f"GET request to {url} failed: {e}")
            raise

    def post(self, endpoint: str, data: Optional[Dict[str, Any]] = None, json_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = self._build_url(endpoint)
        try:
            response = requests.post(url, headers=self.headers, data=data, json=json_data, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except RequestException as e:
            logging.error(f"POST request to {url} failed: {e}")
            raise


class OpenAIAPIClient(ExternalAPIClient):
    """
    Wrapper for OpenAI API interactions.
    """

    def __init__(self):
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY environment variable is not set.")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        super().__init__(base_url="https://api.openai.com/v1", headers=headers)

    def create_completion(self, prompt: str, model: str = "text-davinci-003", max_tokens: int = 150) -> Dict[str, Any]:
        payload = {
            "model": model,
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": 0.7,
        }
        return self.post("/completions", json_data=payload)


# Utility functions
def safe_get_env(key: str, default: Optional[str] = None, required: bool = False) -> Optional[str]:
    """
    Safely get an environment variable.

    Args:
        key (str): Environment variable key.
        default (Optional[str]): Default value if key is not found.
        required (bool): If True, raise an error if key is missing.

    Returns:
        Optional[str]: The environment variable value or default.

    Raises:
        RuntimeError: If required is True and key is missing.
    """
    value = os.getenv(key, default)
    if required and value is None:
        raise RuntimeError(f"Required environment variable '{key}' is not set.")
    return value