"""
Unit tests for custom middleware classes.
"""
import pytest
from unittest.mock import patch, MagicMock, PropertyMock
from django.core.cache import cache
from django.test import RequestFactory, override_settings
from django.http import JsonResponse, HttpResponse
from django.contrib.auth.models import AnonymousUser

from core.middleware import (
    ClientIPMiddleware,
    RateLimitMiddleware,
    UsageTrackingMiddleware,
    SecurityHeadersMiddleware,
    APILoggingMiddleware,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def rf():
    """Django RequestFactory."""
    return RequestFactory()


@pytest.fixture
def get_response():
    """A simple get_response callable that returns 200."""
    def _get_response(request):
        return HttpResponse("OK", status=200)
    return _get_response


# ── SecurityHeadersMiddleware ──────────────────────────────────────

class TestSecurityHeadersMiddleware:
    def test_adds_security_headers(self, rf, get_response):
        middleware = SecurityHeadersMiddleware(get_response)
        request = rf.get("/api/tools/")
        response = middleware(request)

        assert response["X-Content-Type-Options"] == "nosniff"
        assert response["X-Frame-Options"] == "DENY"
        assert response["X-XSS-Protection"] == "1; mode=block"
        assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"

    @override_settings(DEBUG=True)
    def test_no_csp_in_debug(self, rf, get_response):
        middleware = SecurityHeadersMiddleware(get_response)
        request = rf.get("/api/tools/")
        response = middleware(request)
        assert "Content-Security-Policy" not in response

    @override_settings(DEBUG=False)
    def test_csp_in_production(self, rf, get_response):
        middleware = SecurityHeadersMiddleware(get_response)
        request = rf.get("/api/tools/")
        response = middleware(request)
        assert "Content-Security-Policy" in response
        csp = response["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "connect-src" in csp

    def test_headers_on_static_paths(self, rf, get_response):
        middleware = SecurityHeadersMiddleware(get_response)
        request = rf.get("/static/style.css")
        response = middleware(request)
        # Security headers should still be present
        assert response["X-Content-Type-Options"] == "nosniff"

    def test_headers_on_non_api_paths(self, rf, get_response):
        middleware = SecurityHeadersMiddleware(get_response)
        request = rf.get("/some/page/")
        response = middleware(request)
        assert response["X-Frame-Options"] == "DENY"


# ── APILoggingMiddleware ───────────────────────────────────────────

class TestAPILoggingMiddleware:
    def test_logs_api_request(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = AnonymousUser()

        with patch("core.middleware.logger") as mock_logger:
            middleware.process_request(request)
            mock_logger.info.assert_called_once()
            call_args = mock_logger.info.call_args[0][0]
            assert "GET" in call_args
            assert "/api/tools/" in call_args

    def test_does_not_log_non_api(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/static/style.css")
        request.user = AnonymousUser()

        with patch("core.middleware.logger") as mock_logger:
            result = middleware.process_request(request)
            mock_logger.info.assert_not_called()
            assert result is None

    def test_logs_api_response(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = AnonymousUser()
        response = HttpResponse("OK", status=200)

        with patch("core.middleware.logger") as mock_logger:
            result = middleware.process_response(request, response)
            mock_logger.info.assert_called_once()
            call_args = mock_logger.info.call_args[0][0]
            assert "200" in call_args

    def test_does_not_log_non_api_response(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/static/style.css")
        request.user = AnonymousUser()
        response = HttpResponse("OK")

        with patch("core.middleware.logger") as mock_logger:
            middleware.process_response(request, response)
            mock_logger.info.assert_not_called()

    def test_logs_api_exception(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = AnonymousUser()
        exception = ValueError("Something went wrong")

        with patch("core.middleware.logger") as mock_logger:
            result = middleware.process_exception(request, exception)
            assert result is None  # process_exception returns None
            mock_logger.error.assert_called_once()
            call_args = mock_logger.error.call_args[0][0]
            assert "Something went wrong" in call_args

    def test_does_not_log_non_api_exception(self, rf, get_response):
        middleware = APILoggingMiddleware(get_response)
        request = rf.get("/admin/login/")
        request.user = AnonymousUser()
        exception = ValueError("Oops")

        with patch("core.middleware.logger") as mock_logger:
            result = middleware.process_exception(request, exception)
            assert result is None
            mock_logger.error.assert_not_called()


# ── ClientIPMiddleware ─────────────────────────────────────────────

class TestClientIPMiddleware:
    def _ip(self, rf, get_response, **headers):
        request = rf.get("/api/tools/", REMOTE_ADDR="100.64.0.7", **headers)
        ClientIPMiddleware(get_response).process_request(request)
        assert "HTTP_X_FORWARDED_FOR" not in request.META
        return request.META["REMOTE_ADDR"]

    @override_settings(CLIENT_IP_HEADER="HTTP_X_REAL_IP")
    def test_uses_the_header_our_proxy_sets(self, rf, get_response):
        assert self._ip(rf, get_response, HTTP_X_REAL_IP="203.0.113.9", HTTP_X_FORWARDED_FOR="1.2.3.4") == "203.0.113.9"

    @override_settings(CLIENT_IP_HEADER="HTTP_X_REAL_IP")
    def test_ignores_a_malformed_address(self, rf, get_response):
        assert self._ip(rf, get_response, HTTP_X_REAL_IP="not-an-ip") == "100.64.0.7"

    @override_settings(CLIENT_IP_HEADER="")
    def test_trusts_no_header_without_a_proxy(self, rf, get_response):
        assert self._ip(rf, get_response, HTTP_X_REAL_IP="1.2.3.4", HTTP_X_FORWARDED_FOR="1.2.3.4") == "100.64.0.7"


# ── RateLimitMiddleware ────────────────────────────────────────────

class TestRateLimitMiddleware:
    @pytest.fixture(autouse=True)
    def _limits(self, settings):
        settings.RATE_LIMIT_FREE = {"requests": 5, "window": 60}
        settings.RATE_LIMIT_PRO = {"requests": 200, "window": 60}
        settings.RATE_LIMIT_ANONYMOUS = {"requests": 3, "window": 60}
        cache.clear()
        yield
        cache.clear()

    def _hit(self, rf, get_response, path, user=None, ip="192.168.1.1", times=1):
        """Send requests and return the last result (None means allowed)."""
        for _ in range(times):
            request = rf.get(path, REMOTE_ADDR=ip)
            request.user = user or AnonymousUser()
            result = RateLimitMiddleware(get_response).process_request(request)
        return result

    def test_allows_up_to_the_limit_then_blocks(self, rf, get_response, user):
        assert self._hit(rf, get_response, "/api/tools/", user, times=5) is None
        blocked = self._hit(rf, get_response, "/api/tools/", user)
        assert isinstance(blocked, JsonResponse)
        assert blocked.status_code == 429

    def test_browsing_does_not_use_up_the_sign_in_allowance(self, rf, get_response):
        assert self._hit(rf, get_response, "/api/community/posts/", times=60) is None
        assert self._hit(rf, get_response, "/api/auth/login/") is None

    def test_sign_in_has_its_own_limit(self, rf, get_response):
        assert self._hit(rf, get_response, "/api/auth/login/", times=20) is None
        assert self._hit(rf, get_response, "/api/auth/login/").status_code == 429

    def test_audits_are_limited(self, rf, get_response, user):
        assert self._hit(rf, get_response, "/api/agents/compliance/audit/", user, times=30) is None
        assert self._hit(rf, get_response, "/api/agents/compliance/audit/", user).status_code == 429

    def test_visitors_are_counted_separately(self, rf, get_response):
        assert self._hit(rf, get_response, "/api/tools/", ip="10.0.0.1", times=4).status_code == 429
        assert self._hit(rf, get_response, "/api/tools/", ip="10.0.0.2") is None

    def test_later_requests_do_not_extend_the_window(self, rf, get_response):
        with patch("core.middleware.cache") as mock_cache:
            mock_cache.add.return_value = False
            mock_cache.incr.return_value = 2
            assert self._hit(rf, get_response, "/api/tools/") is None
            mock_cache.set.assert_not_called()

    @pytest.mark.parametrize("path", ["/static/app.js", "/admin/", "/health"])
    def test_skips_static_admin_and_health(self, rf, get_response, path):
        assert self._hit(rf, get_response, path, times=150) is None


# ── UsageTrackingMiddleware ────────────────────────────────────────

class TestUsageTrackingMiddleware:
    def test_sets_start_time_on_request(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = AnonymousUser()

        middleware.process_request(request)
        assert hasattr(request, "_start_time")

    def test_tracks_api_usage(self, rf, get_response, user):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = user
        request._start_time = 1000.0
        response = HttpResponse("OK", status=200)

        with patch("core.middleware.cache") as mock_cache, \
             patch("core.middleware.time") as mock_time:
            mock_time.time.return_value = 1001.0
            mock_time.strftime.return_value = "2026-02-27"
            mock_cache.get.return_value = 0

            result = middleware.process_response(request, response)
            assert result == response
            # Should have called cache.set at least once for usage data
            assert mock_cache.set.called

    def test_skips_static_files(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/static/style.css")
        request.user = AnonymousUser()
        response = HttpResponse("OK")

        with patch("core.middleware.cache") as mock_cache:
            result = middleware.process_response(request, response)
            assert result == response
            mock_cache.set.assert_not_called()

    def test_skips_admin_paths(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/admin/login/")
        request.user = AnonymousUser()
        response = HttpResponse("OK")

        with patch("core.middleware.cache") as mock_cache:
            result = middleware.process_response(request, response)
            assert result == response
            mock_cache.set.assert_not_called()

    def test_get_client_ip_from_remote_addr(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.META["REMOTE_ADDR"] = "192.168.1.100"

        ip = middleware.get_client_ip(request)
        assert ip == "192.168.1.100"

    def test_handles_missing_start_time(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = AnonymousUser()
        # Don't set _start_time
        response = HttpResponse("OK")

        with patch("core.middleware.cache"):
            result = middleware.process_response(request, response)
            assert result == response

    def test_adds_rate_limit_headers(self, rf, get_response):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/some/path/")
        request.user = AnonymousUser()
        request._rate_limit_remaining = 45
        request._rate_limit_limit = 50
        request._rate_limit_reset = 1234567890
        response = HttpResponse("OK")

        result = middleware.process_response(request, response)
        # HTTP headers are stored as strings
        assert result["X-RateLimit-Limit"] == "50"
        assert result["X-RateLimit-Remaining"] == "45"
        assert result["X-RateLimit-Reset"] == "1234567890"

    def test_handles_tracking_error_gracefully(self, rf, get_response, user):
        middleware = UsageTrackingMiddleware(get_response)
        request = rf.get("/api/tools/")
        request.user = user
        request._start_time = 1000.0
        response = HttpResponse("OK", status=200)

        with patch("core.middleware.cache") as mock_cache, \
             patch("core.middleware.time") as mock_time:
            mock_time.time.return_value = 1001.0
            mock_time.strftime.return_value = "2026-02-27"
            mock_cache.set.side_effect = Exception("Cache error")

            # Should not raise, just log the error
            result = middleware.process_response(request, response)
            assert result == response
