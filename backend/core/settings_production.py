"""
Production settings for deployment
"""
from .settings import *
import dj_database_url

# Security
DEBUG = False
ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', '.vercel.app,.railway.app,.herokuapp.com').split(',')

# Add your frontend URL
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOWED_ORIGINS = [
    o for o in os.getenv(
        'CORS_ALLOWED_ORIGINS',
        'https://sovereign-compliance.vercel.app'
    ).split(',') if o
]
# Allow any Vercel deployment of this app (preview + production URLs are *.vercel.app).
CORS_ALLOWED_ORIGIN_REGEXES = [r'^https://.*\.vercel\.app$']
# JWT (Bearer) auth is CSRF-exempt, but keep admin/session-safe origins trusted too.
CSRF_TRUSTED_ORIGINS = [
    o for o in os.getenv('CSRF_TRUSTED_ORIGINS', 'https://*.vercel.app').split(',') if o
]

# Railway and our nginx config both overwrite X-Real-IP on every request.
CLIENT_IP_HEADER = os.getenv('CLIENT_IP_HEADER', 'HTTP_X_REAL_IP')

# Database - Use DATABASE_URL from environment
DATABASES = {
    'default': dj_database_url.config(
        default=os.getenv('DATABASE_URL'),
        conn_max_age=600,
        conn_health_checks=True,
    )
}

# Static files
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

# Logging — console/stdout only in production. Containers are ephemeral and the
# runtime user can't write the file-handler path, so drop the file handler.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {'format': '{levelname} {asctime} {module} {message}', 'style': '{'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'verbose'},
    },
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {
        name: {'handlers': ['console'], 'level': 'INFO', 'propagate': False}
        for name in ('django', 'agents', 'tools', 'solutions', 'celery')
    },
}

# Security settings.
# Railway terminates TLS at its edge and upgrades HTTP→HTTPS there, so Django's
# own SSL redirect is redundant AND breaks the platform's internal HTTP
# healthcheck (it would 301 the /health probe). Default it OFF; opt back in via
# env if serving without an HTTPS-terminating proxy. /health is always exempt.
SECURE_SSL_REDIRECT = os.getenv('SECURE_SSL_REDIRECT', 'False') == 'True'
SECURE_REDIRECT_EXEMPT = [r'^health$']
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'

# HSTS settings
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Email backend for production
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.sendgrid.net')
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', 'apikey')
EMAIL_HOST_PASSWORD = os.getenv('SENDGRID_API_KEY')
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@example.com')

# Sentry for error tracking
if os.getenv('SENTRY_DSN'):
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    
    sentry_sdk.init(
        dsn=os.getenv('SENTRY_DSN'),
        integrations=[DjangoIntegration()],
        traces_sample_rate=0.1,
        send_default_pii=False,
    )