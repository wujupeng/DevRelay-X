"""Shared test fixtures: initialize global database for AuditLogger/MemoryStore."""

from drx.storage.database import create_database

try:
    create_database()
except Exception:
    pass