from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .schema_repair import SchemaRepairer


@dataclass(frozen=True)
class ObjectSchemaConfig:
    properties: dict[str, Any]
    pattern_properties: dict[str, Any]
    additional_properties: object | None
    required: set[str]


@dataclass(frozen=True)
class ArraySchemaConfig:
    items_schema: object | None
    additional_items: object | None


def tuple_item_schema(config: ArraySchemaConfig, index: int) -> tuple[object | None, bool]:
    """Return the schema at a tuple position and whether it belongs to the tail.

    Returns:
        The item schema and whether the position belongs to the tail.
    """
    assert isinstance(config.items_schema, list)
    if index < len(config.items_schema):
        return config.items_schema[index], False
    return config.additional_items, True


def resolve_parser_schema(
    repairer: SchemaRepairer | None,
    schema: dict[str, Any] | bool | None,
) -> tuple[SchemaRepairer | None, dict[str, Any] | bool | None]:
    if repairer is None or schema is None or schema is True:
        return None, schema
    schema = repairer.resolve_schema(schema)
    if schema is False:
        raise ValueError("Schema does not allow any values.")
    return (None if schema is True else repairer), schema


def resolve_parser_object_schema(
    repairer: SchemaRepairer | None,
    schema: dict[str, Any] | bool | None,
) -> tuple[SchemaRepairer | None, dict[str, Any] | bool | None, ObjectSchemaConfig | None]:
    repairer, schema = resolve_parser_schema(repairer, schema)
    if repairer is None or not isinstance(schema, dict) or not repairer.is_object_schema(schema):
        return None, schema, None
    return repairer, schema, object_schema_config(schema)


def resolve_parser_array_schema(
    repairer: SchemaRepairer | None,
    schema: dict[str, Any] | bool | None,
) -> tuple[SchemaRepairer | None, dict[str, Any] | bool | None, ArraySchemaConfig | None]:
    repairer, schema = resolve_parser_schema(repairer, schema)
    if repairer is None or not isinstance(schema, dict) or not repairer.is_array_schema(schema):
        return None, schema, None
    return repairer, schema, array_schema_config(schema)


def object_schema_config(schema: dict[str, Any]) -> ObjectSchemaConfig:
    raw_properties = schema.get("properties")
    properties: dict[str, Any] = raw_properties if isinstance(raw_properties, dict) else {}
    raw_pattern_properties = schema.get("patternProperties")
    pattern_properties: dict[str, Any] = raw_pattern_properties if isinstance(raw_pattern_properties, dict) else {}
    return ObjectSchemaConfig(
        properties=properties,
        pattern_properties=pattern_properties,
        additional_properties=schema.get("additionalProperties"),
        required=set(schema.get("required", [])),
    )


def array_schema_config(schema: dict[str, Any]) -> ArraySchemaConfig:
    if isinstance(schema.get("prefixItems"), list):
        return ArraySchemaConfig(
            items_schema=schema["prefixItems"],
            additional_items=schema.get("items"),
        )
    return ArraySchemaConfig(
        items_schema=schema.get("items"),
        additional_items=schema.get("additionalItems"),
    )
