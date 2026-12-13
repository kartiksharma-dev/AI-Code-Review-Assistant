"""
Application Layer - Routes
HTTP request handlers and view controllers
"""

from flask import render_template, request, jsonify, flash, redirect, url_for, current_app
from flask_login import login_user, logout_user, current_user, login_required
from werkzeug.utils import secure_filename
from flask_jwt_extended import (
    create_access_token,
    jwt_required,
    get_jwt_identity,
    verify_jwt_in_request,
)
from email_validator import validate_email, EmailNotValidError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from app.services import CodeAnalysisService, CodeValidationService
from app.models import User, CodeSubmission, ReviewHistory
from app.extensions import (
    db,
    limiter,
)
from config import Config
from datetime import datetime, timedelta


def register_routes(app):
    """
    Register all application routes
    Called from app factory
    """
    
    @app.route('/')
    def index():
        """
        Home page - Redirects to configured React Frontend when available
        """
        frontend_url = app.config.get('FRONTEND_URL')
        if frontend_url:
            return redirect(frontend_url)
        return jsonify({
            'service': 'AI Code Review Assistant API',
            'status': 'running'
        })
    
    # ==================== AUTHENTICATION ROUTES ====================
    
    # LEGACY FLASK HTML FRONTEND HAS BEEN REMOVED
    # All users must now access the new React app at http://localhost:5173
    
    # ==================== API AUTHENTICATION ROUTES ====================
    
    def normalize_email(raw_email):
        if not isinstance(raw_email, str):
            return None
        normalized = raw_email.strip().lower()
        return normalized or None

    def _login_storage():
        return getattr(limiter, 'storage', None)

    def _is_login_locked(email, user=None):
        now = datetime.utcnow()
        if user is not None:
            if user.login_locked_until:
                if user.login_locked_until > now:
                    return True
                user.login_locked_until = None
                user.failed_login_attempts = 0
                db.session.commit()
            return False
        storage = _login_storage()
        if not storage:
            return False
        try:
            return (storage.get(f"login_lock:{email}") or 0) > 0
        except Exception as e:
            app.logger.warning(f"Login lockout storage read error: {type(e).__name__}: {e}")
            return False

    def _record_failed_login(email, user):
        max_attempts = int(app.config.get('LOGIN_MAX_ATTEMPTS', 5))
        lockout_seconds = int(app.config.get('LOGIN_LOCKOUT_SECONDS', 900))
        now = datetime.utcnow()
        if user is not None:
            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
            locked = user.failed_login_attempts >= max_attempts
            if locked:
                user.login_locked_until = now + timedelta(seconds=lockout_seconds)
            db.session.commit()
            return locked
        storage = _login_storage()
        if not storage:
            return False
        try:
            fail_key = f"login_fail:{email}"
            lock_key = f"login_lock:{email}"
            fail_count = storage.incr(fail_key, lockout_seconds)
            if fail_count >= max_attempts:
                storage.incr(lock_key, lockout_seconds)
                storage.clear(fail_key)
                return True
        except Exception as e:
            app.logger.warning(f"Login lockout storage write error: {type(e).__name__}: {e}")
        return False

    def _reset_login_failures(email, user=None):
        if user is not None:
            if (user.failed_login_attempts or 0) != 0 or user.login_locked_until is not None:
                user.failed_login_attempts = 0
                user.login_locked_until = None
        storage = _login_storage()
        if storage:
            try:
                storage.clear(f"login_fail:{email}")
                storage.clear(f"login_lock:{email}")
            except Exception as e:
                app.logger.warning(f"Login lockout storage clear error: {type(e).__name__}: {e}")

    def _get_authenticated_user():
        try:
            user_id = int(get_jwt_identity())
        except (TypeError, ValueError):
            return None
        user = User.query.get(user_id)
        if not user:
            return None
        return user

    @app.route('/api/signup', methods=['POST'])
    @limiter.limit(lambda: current_app.config.get('RATELIMIT_SIGNUP', '5 per minute'))
    def api_signup():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'message': 'Missing JSON data'}), 400
            
        email = normalize_email(data.get('email'))
        password = data.get('password')
        
        if not email or not isinstance(password, str) or not password.strip():
            return jsonify({'success': False, 'message': 'Email and password are required'}), 400

        if len(password) < 8:
            return jsonify({'success': False, 'message': 'Password must be at least 8 characters long'}), 400
            
        # Validate email syntax without live DNS lookups
        try:
            valid = validate_email(email, check_deliverability=False)
            email = valid.normalized.lower()
        except EmailNotValidError as e:
            return jsonify({'success': False, 'message': str(e)}), 400

        try:
            if User.query.filter(
                (db.func.lower(User.email) == email) | (db.func.lower(User.username) == email)
            ).first():
                # Prevent enumeration - generic error
                return jsonify({'success': False, 'message': 'Email already registered or invalid'}), 400

            user = User(
                username=email,
                email=email,
                full_name=email.split('@')[0],
                is_verified=True,
                otp_attempts=0,
            )
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return jsonify({'success': False, 'message': 'Email already registered or invalid'}), 400
        except SQLAlchemyError as db_e:
            db.session.rollback()
            app.logger.error(f"Signup failed: {type(db_e).__name__}")
            return jsonify({'success': False, 'message': 'Unable to create account right now. Please try again.'}), 503

        login_user(user, remember=True)
        user.update_last_login()
        token = create_access_token(identity=str(user.id))

        return jsonify({
            'success': True,
            'token': token,
            'user': {'id': user.id, 'email': user.email, 'username': user.username},
            'message': 'Account created successfully'
        }), 201

    @app.route('/api/login', methods=['POST'])
    @limiter.limit(lambda: current_app.config.get('RATELIMIT_LOGIN', '10 per minute'))
    def api_login():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'message': 'Missing JSON data'}), 400
            
        email = normalize_email(data.get('email'))
        password = data.get('password')
        
        if not email or not isinstance(password, str) or not password:
            return jsonify({'success': False, 'message': 'Invalid credentials'}), 401
            
        user = User.query.filter(db.func.lower(User.email) == email).first()

        if _is_login_locked(email, user):
            return jsonify({
                'success': False,
                'message': 'Too many failed login attempts. Please try again later.'
            }), 429
        
        if user is None or not user.check_password(password):
            locked = _record_failed_login(email, user)
            if locked:
                return jsonify({
                    'success': False,
                    'message': 'Too many failed login attempts. Please try again later.'
                }), 429
            return jsonify({'success': False, 'message': 'Invalid credentials'}), 401
            
        if not user.is_verified:
            user.is_verified = True
            
        # Reset failed attempts on success
        _reset_login_failures(email, user)
        login_user(user, remember=True)
        user.update_last_login()
        
        token = create_access_token(identity=str(user.id))
        
        return jsonify({
            'success': True,
            'token': token,
            'user': {'id': user.id, 'email': user.email, 'username': user.username}
        })
        
    @app.route('/api/logout', methods=['POST'])
    def api_logout():
        logout_user()
        return jsonify({'success': True, 'message': 'Logged out'})
        
    @app.route('/api/session', methods=['GET'])
    def api_session():
        try:
            verify_jwt_in_request(optional=True)
            identity = get_jwt_identity()
            if identity is not None:
                user = User.query.get(int(identity))
                if user:
                    return jsonify({
                        'authenticated': True,
                        'user': {'id': user.id, 'email': user.email, 'username': user.username}
                    }), 200
        except Exception:
            pass
        return jsonify({'authenticated': False}), 200
    
    @app.route('/api/history', methods=['GET'])
    @jwt_required()
    def api_history():
        """
        REST API endpoint to fetch user's review history
        """
        user = _get_authenticated_user()
        if not user:
            return jsonify({'success': False, 'message': 'Authentication required'}), 401

        # Get user's reviews
        reviews = ReviewHistory.query.filter_by(user_id=user.id)\
            .order_by(ReviewHistory.created_at.desc()).all()
            
        history_data = []
        for review in reviews:
            submission = CodeSubmission.query.filter_by(
                id=review.code_submission_id,
                user_id=user.id
            ).first()
            code_snippet = ""
            if submission and submission.code_text:
                code_snippet = submission.code_text
            
            # Format score dynamically
            score_val = 10.0
            if review.issues_found:
                score_val = max(1.0, 10.0 - (review.issues_found * 0.5))
                
            history_data.append({
                'id': str(review.id),
                'language': review.language or 'python',
                'score': f"{score_val:.1f}",
                'codeSnippet': code_snippet,
                'date': review.created_at.isoformat() + 'Z'
            })
            
        return jsonify({
            'success': True,
            'history': history_data
        })
        
    @app.route('/api/history/<int:review_id>', methods=['DELETE'])
    @jwt_required()
    def delete_history(review_id):
        user = _get_authenticated_user()
        if not user:
            return jsonify({'success': False, 'message': 'Authentication required'}), 401

        review = ReviewHistory.query.filter_by(id=review_id, user_id=user.id).first()
        if not review:
            return jsonify({'success': False, 'message': 'History not found or unauthorized'}), 404
            
        try:
            db.session.delete(review)
            db.session.commit()
            return jsonify({'success': True, 'message': 'History deleted'})
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Failed to delete history item {review_id}: {type(e).__name__}: {e}")
            return jsonify({'success': False, 'message': 'Failed to delete history item'}), 500
    
    # ==================== ANALYSIS ROUTES ====================
    

    
    # ==================== UTILITY ROUTES ====================
    
    @app.route('/api/chat', methods=['POST'])
    @jwt_required()
    @limiter.limit(lambda: current_app.config.get('RATELIMIT_CHAT', '20 per minute'))
    def api_chat():
        """
        REST API endpoint for AI Chatbox routing engine
        """
        user = _get_authenticated_user()
        if not user:
            return jsonify({'error': 'Authentication required', 'message': 'Authentication required'}), 401

        data = request.get_json(silent=True)
        if not isinstance(data, dict) or 'prompt' not in data or not isinstance(data.get('prompt'), str):
            return jsonify({'error': 'Missing prompt parameter'}), 400
            
        import hashlib
        import uuid
        
        # 1. Immutable Context Snapshot creation
        request_id = str(uuid.uuid4())
        snapshot_id = f"snap_{uuid.uuid4().hex[:8]}"
        code_baseline = data.get("code", "")
        if not isinstance(code_baseline, str):
            return jsonify({'error': 'Invalid code parameter'}), 400
        baseline_hash = hashlib.sha256(code_baseline.encode('utf-8')).hexdigest()
        
        data["metadata"] = {
            "request_id": request_id,
            "snapshot_id": snapshot_id,
            "baseline_hash": baseline_hash,
            "semantic_engine_version": "v1.4.2",
            "policy_version": "v2.3.0",
            "prompt_template_version": "v3.1",
            "token_budget_profile": "strict-fractional-v1"
        }
            
        from app.analyzer.chat_engine import ChatEngine
        engine = ChatEngine()
        
        # We use standard JSON response since SSE generation with strict schema is complex 
        # for a first iteration. Wait for completion and return final response.
        try:
            response = engine.generate_chat_response(data)
            # Inject metadata back to frontend
            response["_metadata"] = data["metadata"]
            return jsonify(response)
        except ValueError as e:
            app.logger.warning(f"Chat Engine Validation/Policy Error [{request_id}]: {e}")
            if "PROMPT_SECURITY_POLICY_VIOLATION" in str(e):
                return jsonify({'error': 'Request blocked by security policy.', 'request_id': request_id}), 400
            return jsonify({'error': 'Unable to process chat request.', 'request_id': request_id}), 500
        except Exception as e:
            app.logger.error(f"Chat Engine Error [{request_id}]: {type(e).__name__}: {e}")
            return jsonify({'error': 'An internal error occurred while processing the chat request.', 'request_id': request_id}), 500

    @app.route('/api/analyze', methods=['POST'])
    @jwt_required()
    @limiter.limit(lambda: current_app.config.get('RATELIMIT_ANALYZE', '30 per minute'))
    def api_analyze():
        """
        REST API endpoint for code analysis
        Returns JSON response
        """
        user = _get_authenticated_user()
        if not user:
            return jsonify({
                'success': False,
                'error': 'Authentication required',
                'message': 'Authentication required',
                'time_complexity': 'O(1)',
                'space_complexity': 'O(1)'
            }), 401

        data = request.get_json(silent=True)
        
        if not isinstance(data, dict) or 'code' not in data or not isinstance(data.get('code'), str):
            return jsonify({
                'success': False,
                'error': 'Missing code parameter',
                'time_complexity': 'O(1)',
                'space_complexity': 'O(1)'
            }), 400
        
        code = data['code']
        language = data.get('language', 'python')
        
        # Validate
        validation = CodeValidationService.validate_code(code, Config.MAX_CODE_LENGTH)
        if not validation['valid']:
            return jsonify({
                'success': False,
                'error': {
                    'message': validation['error'],
                    'code': 'VALIDATION_FAILURE',
                    'recoverable': False,
                    'severity': 'info'
                },
                'time_complexity': 'O(1)',
                'space_complexity': 'O(1)'
            }), 400
        
        # Analyze
        service = CodeAnalysisService(code, language)
        results = service.analyze()
        
        if not results['success']:
            status_code = 400 if results.get('stage') == 'parsing' else 500
            return jsonify(results), status_code
        
        # Save to database associated with authenticated JWT user
        try:
            submission = service.save_to_database(user_id=user.id)
            submission.status = 'reviewed'
            results['submission_id'] = submission.id
            
            issues_count = len(results.get('issues', []))
            ai_text = results.get('ai_suggestions', '')
            import json
            if isinstance(ai_text, dict):
                ai_text = json.dumps(ai_text)
            elif isinstance(ai_text, list):
                ai_text = '\n'.join(ai_text)
            
            review = ReviewHistory(
                user_id=user.id,
                code_submission_id=submission.id,
                review_result=ai_text,
                language=language,
                issues_found=issues_count,
                complexity_score=str(submission.complexity_score) if submission.complexity_score else 'N/A'
            )
            db.session.add(review)
            db.session.commit()
        except Exception as e:
            app.logger.error(f"Database save failed: {e}")
            db.session.rollback()
        
        return jsonify(results)
    
    # ==================== UTILITY ROUTES ====================
    
    @app.route('/health')
    def health():
        """
        Health check endpoint
        """
        return jsonify({
            'status': 'healthy',
            'service': 'AI Code Review Assistant'
        })
    
    @app.errorhandler(404)
    def not_found(error):
        """404 error handler"""
        return jsonify({'success': False, 'message': 'Route not found'}), 404

    @app.errorhandler(429)
    def ratelimit_exceeded(error):
        """429 rate limit exceeded handler"""
        return jsonify({
            'success': False,
            'error': 'Too many requests. Please slow down and try again later.',
            'message': 'Too many requests. Please slow down and try again later.'
        }), 429
    
    @app.errorhandler(500)
    def server_error(error):
        """500 error handler"""
        app.logger.error(f"Server error: {error}")
        return jsonify({'success': False, 'message': 'Internal server error'}), 500