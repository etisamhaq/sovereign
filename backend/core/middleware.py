"""
Custom middleware for the AI Writing Platform
"""
import ipaddress
import time
import json
import uuid
from django.core.cache import cache
from django.http import JsonResponse
from django.conf import settings
from django.utils.deprecation import MiddlewareMixin
from django.contrib.auth.models import AnonymousUser
import logging

logger = logging.getLogger(__name__)


class RequestIDMiddleware(MiddlewareMixin):
    """Attach a unique request ID for log correlation."""

    def process_request(self, request):
        request.request_id = request.headers.get('X-Request-ID', str(uuid.uuid4()))
        return None

    def process_response(self, request, response):
        rid = getattr(request, 'request_id', '')
        if rid:
            response['X-Request-ID'] = rid
        return response


class ClientIPMiddleware(MiddlewareMixin):
    """Make ``REMOTE_ADDR`` the visitor's real address.

    ``X-Forwarded-For`` can be written by anyone, so it is dropped. The address
    comes from ``settings.CLIENT_IP_HEADER``, a header our own proxy overwrites
    on every request (Railway and our nginx config both set ``X-Real-IP``).
    Leave the setting empty when there is no proxy in front.
    """

    def process_request(self, request):
        request.META.pop('HTTP_X_FORWARDED_FOR', None)
        header = getattr(settings, 'CLIENT_IP_HEADER', '')
        value = request.META.get(header, '').strip() if header else ''
        try:
            request.META['REMOTE_ADDR'] = str(ipaddress.ip_address(value))
        except ValueError:
            pass  # missing or malformed: keep the connection's own address
        return None


class RateLimitMiddleware(MiddlewareMixin):
    """
    Rate limiting middleware to prevent API abuse.

    Each group of pages has its own counter, so browsing can't use up the
    sign-in allowance.
    """

    def process_request(self, request):
        # Skip rate limiting for static files, admin pages and health checks
        if request.path.startswith(('/static/', '/admin/', '/health')) and request.path != '/admin/login/':
            return None

        # Get client identifier
        if request.user.is_authenticated:
            client_id = f"user_{request.user.id}"
            # Pro users get higher limits
            rate_limit = settings.RATE_LIMIT_PRO if getattr(request.user, 'is_pro', False) else settings.RATE_LIMIT_FREE
        else:
            client_id = f"ip_{request.META.get('REMOTE_ADDR')}"
            rate_limit = settings.RATE_LIMIT_ANONYMOUS

        # Define rate limits for different endpoints
        endpoint_limits = {
            '/api/auth/login/': {'requests': 20, 'window': 300},  # 20 requests per 5 minutes
            '/admin/login/': {'requests': 20, 'window': 300},
            '/api/auth/register/': {'requests': 10, 'window': 3600},  # 10 requests per hour
            '/api/agents/compliance/audit/': {'requests': 30, 'window': 3600},  # each one costs AI usage
            '/api/agents/compliance/extract/': {'requests': 60, 'window': 3600},
            '/api/contact/': {'requests': 5, 'window': 3600},  # each one is stored
            '/api/tools/': rate_limit,
            '/api/payments/': {'requests': 20, 'window': 60},  # 20 requests per minute
        }

        group, limit_config = 'default', {'requests': 100, 'window': 60}
        for endpoint, config in endpoint_limits.items():
            if request.path.startswith(endpoint):
                group, limit_config = endpoint, config
                break

        # The window starts at the first request and is not extended by later ones.
        cache_key = f"rate_limit:{group}:{client_id}"
        if cache.add(cache_key, 1, limit_config['window']):
            request_count = 1
        else:
            try:
                request_count = cache.incr(cache_key)
            except ValueError:  # expired in between
                cache.set(cache_key, 1, limit_config['window'])
                request_count = 1

        if request_count > limit_config['requests']:
            logger.warning(f"Rate limit exceeded for {client_id} on {request.path}")
            return JsonResponse({
                'error': 'Rate limit exceeded',
                'message': f"You have exceeded the rate limit of {limit_config['requests']} requests per {limit_config['window']} seconds",
                'retry_after': limit_config['window']
            }, status=429)

        return None


class UsageTrackingMiddleware(MiddlewareMixin):
    """
    Track API usage for analytics and monitoring
    """

    def process_request(self, request):
        request._start_time = time.time()
        return None

    def process_response(self, request, response):
        # Skip tracking for static files
        if request.path.startswith('/static/') or request.path.startswith('/admin/'):
            return response

        # Calculate processing time
        if hasattr(request, '_start_time'):
            processing_time = time.time() - request._start_time
        else:
            processing_time = 0

        # Track API usage
        if request.path.startswith('/api/'):
            try:
                # Create usage record
                usage_data = {
                    'timestamp': time.time(),
                    'path': request.path,
                    'method': request.method,
                    'user_id': str(request.user.id) if request.user.is_authenticated else None,
                    'ip_address': self.get_client_ip(request),
                    'status_code': response.status_code,
                    'processing_time': processing_time,
                    'user_agent': request.META.get('HTTP_USER_AGENT', ''),
                }

                # Store in cache for batch processing
                cache_key = f"api_usage:{int(time.time())}:{str(request.user.id) if request.user.is_authenticated else 'anonymous'}"
                cache.set(cache_key, json.dumps(usage_data), 3600)  # Keep for 1 hour

                # Update daily statistics
                if request.user.is_authenticated:
                    daily_key = f"daily_usage:{str(request.user.id)}:{time.strftime('%Y-%m-%d')}"
                    daily_count = cache.get(daily_key, 0)
                    cache.set(daily_key, daily_count + 1, 86400)  # Keep for 24 hours

            except Exception as e:
                logger.error(f"Error tracking API usage: {e}")

        # Add rate limit headers to response
        if hasattr(request, '_rate_limit_remaining'):
            response['X-RateLimit-Limit'] = request._rate_limit_limit
            response['X-RateLimit-Remaining'] = request._rate_limit_remaining
            response['X-RateLimit-Reset'] = request._rate_limit_reset

        return response

    def get_client_ip(self, request):
        """Get client IP address"""
        return request.META.get('REMOTE_ADDR')  # set by ClientIPMiddleware


class SecurityHeadersMiddleware(MiddlewareMixin):
    """
    Add security headers to responses
    """

    def process_response(self, request, response):
        # Security headers
        response['X-Content-Type-Options'] = 'nosniff'
        response['X-Frame-Options'] = 'DENY'
        response['X-XSS-Protection'] = '1; mode=block'
        response['Referrer-Policy'] = 'strict-origin-when-cross-origin'

        # Content Security Policy
        if not settings.DEBUG:
            response['Content-Security-Policy'] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "img-src 'self' data: https:; "
                "connect-src 'self' https://api.polar.sh wss:; "
                "frame-src https://polar.sh; "
            )
            response['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'

        return response


class APILoggingMiddleware(MiddlewareMixin):
    """
    Log API requests and responses with request ID correlation.
    """

    def process_request(self, request):
        if request.path.startswith('/api/'):
            rid = getattr(request, 'request_id', '-')
            logger.info(f"[{rid}] {request.method} {request.path} user={request.user}")
        return None

    def process_response(self, request, response):
        if request.path.startswith('/api/'):
            rid = getattr(request, 'request_id', '-')
            duration = ''
            if hasattr(request, '_start_time'):
                duration = f' {(time.time() - request._start_time) * 1000:.0f}ms'
            logger.info(f"[{rid}] {request.method} {request.path} -> {response.status_code}{duration}")
        return response

    def process_exception(self, request, exception):
        if request.path.startswith('/api/'):
            rid = getattr(request, 'request_id', '-')
            logger.error(f"[{rid}] {request.method} {request.path} EXCEPTION: {exception}", exc_info=True)
        return None