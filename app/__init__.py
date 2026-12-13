"""
Flask Application Factory
Creates and configures the Flask application instance
"""

import os
import sys
import logging
from urllib.parse import urlparse
from flask import Flask, jsonify
from flask.logging import default_handler
from flask_cors import CORS
from werkzeug.middleware.proxy_fix import ProxyFix
from config import config, normalize_database_url, build_engine_options
from app.extensions import (
    db,
    migrate,
    login_manager,
    jwt,
    limiter,
    is_valid_redis_url,
)
from app.routes import register_routes


def _resolve_cors_origins(app, config_name):
    """Build normalized explicit CORS origin allowlist from configuration/env."""
    if config_name == 'production':
        raw_origins = os.environ.get('CORS_ORIGINS') or ''
        frontend_url = os.environ.get('FRONTEND_URL') or ''
    else:
        raw_origins = os.environ.get('CORS_ORIGINS') or app.config.get('CORS_ORIGINS') or ''
        frontend_url = os.environ.get('FRONTEND_URL') or app.config.get('FRONTEND_URL') or ''

    origins = []
    for item in raw_origins.split(','):
        cleaned = item.strip().rstrip('/')
        if not cleaned or cleaned == '*':
            continue
        if cleaned not in origins:
            origins.append(cleaned)

    if frontend_url:
        parsed = urlparse(frontend_url.strip())
        if parsed.scheme and parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in origins:
                origins.append(origin)
        else:
            cleaned_url = frontend_url.strip().rstrip('/')
            if cleaned_url and cleaned_url != '*' and cleaned_url not in origins:
                origins.append(cleaned_url)

    return origins


def create_app(config_name=None):
    """
    Application factory pattern
    Creates and configures Flask app with all extensions
    """
    if config_name is None:
        config_name = os.environ.get('FLASK_ENV', 'development')
    
    # Create Flask instance
    app = Flask(__name__)
    
    # Load configuration
    app.config.from_object(config[config_name])
    
    # Validate required production settings before initializing extensions
    if config_name == 'production':
        secret_key = os.environ.get('SECRET_KEY')
        jwt_secret_key = os.environ.get('JWT_SECRET_KEY')
        ratelimit_uri = (os.environ.get('RATELIMIT_STORAGE_URI') or '').strip()

        insecure_defaults = {
            'dev-secret-key-change-in-production',
            'dev-jwt-secret-key',
            'test-secret-key-only',
            'test-jwt-secret-key-only',
            'test-secret-key-minimum-32-bytes-long',
            'test-jwt-secret-key-minimum-32-bytes',
            'changeme',
            'secret',
            'replace-with-strong-random-flask-secret-key',
            'replace-with-strong-random-jwt-secret-key',
        }

        missing_or_invalid = []
        if not secret_key or not secret_key.strip() or secret_key.strip() in insecure_defaults:
            missing_or_invalid.append('SECRET_KEY')
        if not jwt_secret_key or not jwt_secret_key.strip() or jwt_secret_key.strip() in insecure_defaults:
            missing_or_invalid.append('JWT_SECRET_KEY')
        if not is_valid_redis_url(ratelimit_uri):
            missing_or_invalid.append('RATELIMIT_STORAGE_URI')

        if missing_or_invalid:
            raise RuntimeError(
                f"Production startup aborted: missing or invalid required configuration: "
                f"{', '.join(missing_or_invalid)}."
            )

        app.config['SECRET_KEY'] = secret_key
        app.config['JWT_SECRET_KEY'] = jwt_secret_key
        app.config['RATELIMIT_STORAGE_URI'] = ratelimit_uri

        if os.environ.get('FRONTEND_URL'):
            app.config['FRONTEND_URL'] = os.environ.get('FRONTEND_URL').strip().rstrip('/')
    else:
        # Resolve optional overrides dynamically for non-production environments
        if os.environ.get('RATELIMIT_STORAGE_URI'):
            app.config['RATELIMIT_STORAGE_URI'] = os.environ.get('RATELIMIT_STORAGE_URI')

    for rl_key in (
        'RATELIMIT_SIGNUP',
        'RATELIMIT_LOGIN',
        'RATELIMIT_ANALYZE',
        'RATELIMIT_CHAT',
    ):
        if os.environ.get(rl_key):
            app.config[rl_key] = os.environ.get(rl_key)

    # Resolve DATABASE_URL dynamically for non-testing environments without exposing credentials
    if not app.config.get('TESTING'):
        env_db_url = os.environ.get('DATABASE_URL')
        if env_db_url:
            app.config['SQLALCHEMY_DATABASE_URI'] = normalize_database_url(
                env_db_url,
                require_ssl=(config_name == 'production')
            )
    else:
        app.config['SQLALCHEMY_DATABASE_URI'] = normalize_database_url(
            app.config.get('SQLALCHEMY_DATABASE_URI'),
            require_ssl=False
        )
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = build_engine_options(
        app.config.get('SQLALCHEMY_DATABASE_URI')
    )

    # Configure production logging to stdout before initialization warnings
    if not app.debug and not app.testing:
        if default_handler in app.logger.handlers:
            app.logger.removeHandler(default_handler)

        if not any(getattr(h, '_is_prod_stdout', False) for h in app.logger.handlers):
            stream_handler = logging.StreamHandler(sys.stdout)
            stream_handler._is_prod_stdout = True
            stream_handler.setFormatter(logging.Formatter(
                '%(asctime)s %(levelname)s [%(name)s]: %(message)s [in %(pathname)s:%(lineno)d]'
            ))
            stream_handler.setLevel(logging.INFO)
            app.logger.addHandler(stream_handler)

        app.logger.setLevel(logging.INFO)
        limiter_logger = logging.getLogger('flask-limiter')
        if not any(getattr(h, '_is_prod_stdout', False) for h in limiter_logger.handlers):
            lim_handler = logging.StreamHandler(sys.stdout)
            lim_handler._is_prod_stdout = True
            lim_handler.setFormatter(logging.Formatter(
                '%(asctime)s %(levelname)s [%(name)s]: %(message)s'
            ))
            lim_handler.setLevel(logging.WARNING)
            limiter_logger.addHandler(lim_handler)
            limiter_logger.setLevel(logging.WARNING)

    # Apply ProxyFix for Render / reverse proxy forwarded headers
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=app.config.get('PROXY_FIX_X_FOR', 1),
        x_proto=app.config.get('PROXY_FIX_X_PROTO', 1),
        x_host=app.config.get('PROXY_FIX_X_HOST', 1),
    )

    # Enable environment-driven CORS for JWT Bearer API requests
    cors_origins = _resolve_cors_origins(app, config_name)
    CORS(
        app,
        origins=cors_origins,
        methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
        allow_headers=['Content-Type', 'Authorization'],
        supports_credentials=False,
    )
    
    # Initialize extensions
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    jwt.init_app(app)
    limiter.init_app(app)

    # Consistent JSON error responses for JWT failures
    @jwt.unauthorized_loader
    def jwt_unauthorized(reason):
        return jsonify({
            'success': False,
            'message': 'Authentication required',
            'error': 'Authentication required'
        }), 401

    @jwt.expired_token_loader
    def jwt_expired(jwt_header, jwt_payload):
        return jsonify({
            'success': False,
            'message': 'Session expired. Please log in again.',
            'error': 'Token expired'
        }), 401

    @jwt.invalid_token_loader
    def jwt_invalid(reason):
        return jsonify({
            'success': False,
            'message': 'Invalid authentication token.',
            'error': 'Invalid token'
        }), 401

    @jwt.revoked_token_loader
    def jwt_revoked(jwt_header, jwt_payload):
        return jsonify({
            'success': False,
            'message': 'Token has been revoked.',
            'error': 'Token revoked'
        }), 401

    @jwt.user_lookup_error_loader
    def jwt_user_lookup_error(jwt_header, jwt_data):
        return jsonify({
            'success': False,
            'message': 'User not found.',
            'error': 'User not found'
        }), 401
    
    # User loader for Flask-Login
    @login_manager.user_loader
    def load_user(user_id):
        from app.models import User
        return User.query.get(int(user_id))
    
    # Clear any decorated route limits from prior factory calls before registering routes
    limiter.limit_manager._decorated_limits.clear()
    limiter._marked_for_limiting.clear()

    # Register routes
    register_routes(app)
    
    # Emit production startup diagnostics without exposing secrets or creating ephemeral log files
    if not app.debug and not app.testing:
        app.logger.info('AI Code Review Assistant startup')
        storage_uri = app.config.get('RATELIMIT_STORAGE_URI', 'memory://')
        if storage_uri.startswith('memory://'):
            app.logger.warning(
                'RATELIMIT_STORAGE_URI is using in-memory storage; configure a shared Redis URI in production.'
            )
        if not cors_origins:
            app.logger.warning('No CORS_ORIGINS or FRONTEND_URL configured in production; cross-origin requests will be rejected.')
    
    return app