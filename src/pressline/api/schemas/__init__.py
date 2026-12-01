"""Pydantic v2 request and response models of the JSON API, one module per area.

Response models are built from domain objects with ``Model.model_validate(obj)``
(``from_attributes``) or an explicit ``of(...)`` constructor where the shape
differs. Datetimes serialise as ISO 8601 in UTC.
"""
