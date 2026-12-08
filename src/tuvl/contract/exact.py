"""The ``numeric`` model field: a ``Decimal`` on the row, exact in Postgres, a number everywhere else.

Dumped (JSON or not) it is an ``int`` or a ``float``, as it was before the column was exact, so a workflow's
context, its journal and a resumed run hold the same values and TEL compares them as before."""

from decimal import Decimal
from typing import Annotated, Any

from pydantic import PlainSerializer, WithJsonSchema


def _to_json(value: Any) -> Any:
    # A table row is not validated: its attribute may still be the float or string it was set to.
    if isinstance(value, str):
        try:
            value = Decimal(value)
        except ArithmeticError:
            return value
    if not isinstance(value, Decimal) or not value.is_finite():
        return value
    # A whole value stays exact at any size; a fraction is a JSON number, which every client reads as a
    # double (15 significant digits survive the trip).
    return int(value) if value == value.to_integral_value() else float(value)


JsonDecimal = Annotated[
    Decimal,
    PlainSerializer(_to_json, return_type=int | float, when_used="always"),
    WithJsonSchema({"type": "number"}),
]
