"""
WSGI Production Entry Point
Initializes the Flask application for Gunicorn and WSGI servers.
"""

import os
from dotenv import load_dotenv

load_dotenv()

from app import create_app

app = create_app(os.environ.get('FLASK_ENV', 'production'))
