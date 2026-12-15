"""
Health check and monitoring routes for dhan-gateway.

/health, /ready and /liveness are unauthenticated (for container probes): they
are read-only and say nothing about the token or account. Token detail is
behind the API key in /metrics and /api/v1/auth/status.
"""

import logging
import time

from flask import Blueprint, Response, jsonify
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from dhan_gateway import __version__
from dhan_gateway.cache_manager import cache_manager
from dhan_gateway.config import get_config
from dhan_gateway.database import get_database_stats, test_database_connection
from dhan_gateway.ratelimit import limiters
from dhan_gateway.token_manager import token_manager

# Setup logging
logger = logging.getLogger(__name__)

# Configuration
config = get_config()

# Create blueprint
health_bp = Blueprint('health', __name__)


@health_bp.route('/health', methods=['GET'])
def health_check():
    """
    Basic health check endpoint.

    Returns:
        JSON response with service health status
    """
    try:
        # Test database connection
        db_healthy = test_database_connection()

        # Test cache system
        cache_health = cache_manager.health_check()

        # Overall health determination
        overall_healthy = db_healthy and cache_health.get("available", False)

        status_code = 200 if overall_healthy else 503

        response = {
            "status": "healthy" if overall_healthy else "unhealthy",
            "service": config.SERVICE_NAME,
            "version": __version__,
            "timestamp": time.time(),
            "components": {
                "database": {
                    "status": "healthy" if db_healthy else "unhealthy",
                    "available": db_healthy
                },
                "cache": {
                    "status": "healthy" if cache_health.get("available", False) else "unhealthy",
                    "backend": cache_health.get("backend")
                }
            }
        }

        return jsonify(response), status_code

    except Exception as e:
        logger.error(f"Health check failed ({type(e).__name__})")
        return jsonify({
            "status": "unhealthy",
            "service": config.SERVICE_NAME,
            "error": "Health check failed",
            "timestamp": time.time()
        }), 503


@health_bp.route('/metrics', methods=['GET'])
def get_metrics():
    """
    Get detailed service metrics and statistics.

    Returns:
        JSON response with comprehensive service metrics
    """
    try:
        # Database statistics
        db_stats = get_database_stats()

        # Cache statistics
        cache_stats = cache_manager.get_cache_stats()

        # Token status
        token_status = token_manager.get_status()

        # System information
        system_info = {
            "service_name": config.SERVICE_NAME,
            "rate_limit_seconds": config.RATE_LIMIT_OPTION_CHAIN_SECONDS,
            "cache_ttl_config": {
                "option_chain": config.CACHE_OPTION_CHAIN_TTL,
                "ohlc": config.CACHE_OHLC_TTL,
                "expiry_dates": config.CACHE_EXPIRY_TTL,
                "underlying_price": config.CACHE_UNDERLYING_PRICE_TTL
            }
        }

        response = {
            "service": system_info,
            "database": db_stats,
            "cache": cache_stats,
            "rate_limits": {name: limiter.stats() for name, limiter in limiters.items()},
            "authentication": {
                "has_valid_token": token_status.get("is_valid", False),
                "token_expires_at": token_status.get("expires_at"),
                "minutes_until_expiry": token_status.get("minutes_until_expiry"),
                "requires_refresh": token_status.get("requires_refresh", True),
                "auth_method": token_status.get("auth_method", "unknown"),
                "oauth_configured": token_status.get("oauth_configured", False)
            },
            "timestamp": time.time()
        }

        return jsonify(response), 200

    except Exception as e:
        logger.error(f"Metrics collection failed ({type(e).__name__})")
        return jsonify({
            "error": "Failed to collect metrics",
            "timestamp": time.time()
        }), 500


@health_bp.route('/metrics/prometheus', methods=['GET'])
def get_prometheus_metrics():
    """Service metrics in the Prometheus text format (see dhan_gateway.metrics)."""
    return Response(generate_latest(), content_type=CONTENT_TYPE_LATEST)


@health_bp.route('/ready', methods=['GET'])
def readiness_check():
    """
    Readiness check endpoint for container orchestration.

    Returns:
        JSON response indicating if service is ready to serve requests
    """
    try:
        # Check if essential components are ready
        db_ready = test_database_connection()

        # Service is ready if database is accessible
        # Cache is nice to have but not essential for readiness
        ready = db_ready

        status_code = 200 if ready else 503

        response = {
            "ready": ready,
            "service": config.SERVICE_NAME,
            "checks": {
                "database": db_ready
            },
            "timestamp": time.time()
        }

        return jsonify(response), status_code

    except Exception as e:
        logger.error(f"Readiness check failed ({type(e).__name__})")
        return jsonify({
            "ready": False,
            "service": config.SERVICE_NAME,
            "error": "Readiness check failed",
            "timestamp": time.time()
        }), 503


@health_bp.route('/liveness', methods=['GET'])
def liveness_check():
    """
    Liveness check endpoint for container orchestration.

    Returns:
        Simple response indicating the service is alive
    """
    return jsonify({
        "alive": True,
        "service": config.SERVICE_NAME,
        "timestamp": time.time()
    }), 200
