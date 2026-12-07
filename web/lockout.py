"""
Sign-in protection: after too many wrong passwords for one username,
that username is blocked for a few minutes, even with the right
password. Uses Django's cache (one server process is enough for a
single pub; use a shared cache such as Redis if you run several).
"""

from django.core.cache import cache

MAX_ATTEMPTS = 5
WINDOW_SECONDS = 10 * 60
LOCK_SECONDS = 5 * 60


def _norm(username):
    return (username or '').strip().lower()[:150]


def _fails(username):
    return f'login-fails:{_norm(username)}'


def _lock(username):
    return f'login-lock:{_norm(username)}'


def is_locked(username):
    return bool(cache.get(_lock(username)))


def register_failure(username):
    key = _fails(username)
    cache.add(key, 0, WINDOW_SECONDS)
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW_SECONDS)
        count = 1
    if count >= MAX_ATTEMPTS:
        cache.set(_lock(username), True, LOCK_SECONDS)
        cache.delete(key)


def clear(username):
    cache.delete(_fails(username))
    cache.delete(_lock(username))
