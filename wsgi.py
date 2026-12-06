"""Gunicorn entry point: gunicorn --bind 0.0.0.0:8080 wsgi:app"""
from ynabfx.web import create_app

app = create_app()
