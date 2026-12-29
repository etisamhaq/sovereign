# Load the Celery app with Django, so tasks use the broker from settings.
# Without this, .delay() looks for a RabbitMQ server on localhost.
from .celery import app as celery_app

__all__ = ('celery_app',)
