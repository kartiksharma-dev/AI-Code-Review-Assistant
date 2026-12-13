"""
Application Configuration
Centralized configuration for the AI Code Review Assistant
"""

import os
from datetime import timedelta
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse


def normalize_database_url(database_url, require_ssl=False):
    """Normalize postgres:// URLs for SQLAlchemy 2.0 and support PostgreSQL SSL."""
    if not database_url:
        return None
    url = database_url.strip()
    if not url:
        return None
    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]
    if url.startswith(('postgresql://', 'postgresql+')):
        parsed = urlparse(url)
        is_local = (parsed.hostname or '').lower() in {'localhost', '127.0.0.1', '::1'}
        query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        if (require_ssl or not is_local) and 'sslmode' not in query_params:
            query_params['sslmode'] = os.environ.get('DB_SSLMODE', 'require')
            url = urlunparse(parsed._replace(query=urlencode(query_params)))
    return url


def build_engine_options(database_url):
    """Build SQLAlchemy engine options appropriate for the active database dialect."""
    if database_url and database_url.startswith(('postgres://', 'postgresql://', 'postgresql+')):
        return {
            'pool_pre_ping': True,
            'pool_recycle': 300,
        }
    return {}


class Config:
    """Base configuration class"""
    
    # Flask Settings
    SECRET_KEY = os.environ.get('SECRET_KEY')
    
    # Database Settings
    SQLALCHEMY_DATABASE_URI = normalize_database_url(os.environ.get('DATABASE_URL')) or \
        'sqlite:///code_review.db'
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = build_engine_options(SQLALCHEMY_DATABASE_URI)
    
    # File Upload Settings
    MAX_CONTENT_LENGTH = 1 * 1024 * 1024  # 1MB max file size
    ALLOWED_EXTENSIONS = {'py', 'js', 'java', 'cpp', 'c', 'txt'}
    
    # Analysis Settings
    MAX_CODE_LENGTH = 50000  # Maximum characters in code submission
    COMPLEXITY_THRESHOLD = 10  # Cyclomatic complexity warning threshold
    
    # AI Settings (for future Anthropic API integration)
    ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY')
    AI_MAX_TOKENS = 1000
    
    # Session Settings
    PERMANENT_SESSION_LIFETIME = timedelta(hours=24)
    
    # JWT Settings
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY')
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(hours=24)
    
    # Frontend & CORS Settings
    FRONTEND_URL = os.environ.get('FRONTEND_URL')
    CORS_ORIGINS = os.environ.get('CORS_ORIGINS')
    
    # Proxy Settings (Render reverse proxy)
    PROXY_FIX_X_FOR = int(os.environ.get('PROXY_FIX_X_FOR') or 1)
    PROXY_FIX_X_PROTO = int(os.environ.get('PROXY_FIX_X_PROTO') or 1)
    PROXY_FIX_X_HOST = int(os.environ.get('PROXY_FIX_X_HOST') or 1)
    
    # Rate Limiting Settings
    RATELIMIT_STORAGE_URI = os.environ.get('RATELIMIT_STORAGE_URI') or 'memory://'
    RATELIMIT_HEADERS_ENABLED = True
    RATELIMIT_STRATEGY = 'fixed-window'
    RATELIMIT_IN_MEMORY_FALLBACK_ENABLED = True
    RATELIMIT_SIGNUP = os.environ.get('RATELIMIT_SIGNUP') or '5 per minute'
    RATELIMIT_LOGIN = os.environ.get('RATELIMIT_LOGIN') or '10 per minute'
    RATELIMIT_ANALYZE = os.environ.get('RATELIMIT_ANALYZE') or '30 per minute'
    RATELIMIT_CHAT = os.environ.get('RATELIMIT_CHAT') or '20 per minute'
    
    # Login Lockout Settings
    LOGIN_MAX_ATTEMPTS = int(os.environ.get('LOGIN_MAX_ATTEMPTS') or 5)
    LOGIN_LOCKOUT_SECONDS = int(os.environ.get('LOGIN_LOCKOUT_SECONDS') or 900)


class DevelopmentConfig(Config):
    """Development environment configuration"""
    DEBUG = True
    TESTING = False
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'dev-secret-key-change-in-production'
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY') or 'dev-jwt-secret-key'
    FRONTEND_URL = os.environ.get('FRONTEND_URL') or 'http://localhost:5173'
    CORS_ORIGINS = os.environ.get('CORS_ORIGINS') or 'http://localhost:5173,http://127.0.0.1:5173'


class ProductionConfig(Config):
    """Production environment configuration"""
    DEBUG = False
    TESTING = False
    SECRET_KEY = os.environ.get('SECRET_KEY')
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY')
    FRONTEND_URL = os.environ.get('FRONTEND_URL')
    CORS_ORIGINS = os.environ.get('CORS_ORIGINS')
    SQLALCHEMY_DATABASE_URI = normalize_database_url(
        os.environ.get('DATABASE_URL'),
        require_ssl=True
    ) or 'sqlite:///code_review.db'
    SQLALCHEMY_ENGINE_OPTIONS = build_engine_options(SQLALCHEMY_DATABASE_URI)


class TestingConfig(Config):
    """Testing environment configuration"""
    TESTING = True
    SQLALCHEMY_DATABASE_URI = 'sqlite:///test.db'
    SQLALCHEMY_ENGINE_OPTIONS = {}
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'test-secret-key-minimum-32-bytes-long'
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY') or 'test-jwt-secret-key-minimum-32-bytes'
    FRONTEND_URL = os.environ.get('FRONTEND_URL') or 'http://localhost:5173'
    CORS_ORIGINS = os.environ.get('CORS_ORIGINS') or 'http://localhost:5173,http://127.0.0.1:5173'


# Configuration dictionary
config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
    'default': DevelopmentConfig
}