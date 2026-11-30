"""Custom column types.

SQLite has no exact NUMERIC storage (it coerces to REAL/float), which is unacceptable for
money. `ExactDecimal` stores canonical decimal *text* on SQLite and NUMERIC(18,4) on
PostgreSQL, and always returns `decimal.Decimal` to Python. Floats are refused outright so a
float can never silently enter a financial calculation.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import Numeric, String
from sqlalchemy.types import TypeDecorator


class ExactDecimal(TypeDecorator):
    impl = String(40)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Numeric(18, 4))
        return dialect.type_descriptor(String(40))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, float):
            raise TypeError("Floats are not allowed for money/quantity columns; use Decimal or str")
        try:
            d = value if isinstance(value, Decimal) else Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError(f"Not a valid decimal: {value!r}") from exc
        if not d.is_finite():
            raise ValueError(f"Non-finite decimal not allowed: {value!r}")
        if dialect.name == "postgresql":
            return d
        return format(d, "f")

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value if isinstance(value, Decimal) else Decimal(str(value))


Money = ExactDecimal
Quantity = ExactDecimal
