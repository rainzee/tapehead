from functools import cache, reduce
from operator import or_
from types import UnionType
from typing import Annotated, Any, Literal, TypeAliasType, TypedDict, get_args, get_origin

from msgspec import Struct, convert, structs, to_builtins
from pydantic import PlainSerializer, PlainValidator

from tapehead.delta import Delta
from tapehead.tape import Frame


@cache
def shape(annotation: Any) -> Any:
    """把类型里的 Struct 都换成描述其编码结果的 TypedDict, 编码总会写出默认值, 所以字段全是必填"""

    if isinstance(annotation, TypeAliasType):
        return TypeAliasType(annotation.__name__, shape(annotation.__value__))  # ty: ignore[invalid-type-alias-type]

    if isinstance(annotation, type) and issubclass(annotation, Struct):
        config = annotation.__struct_config__
        fields: dict[str, Any] = {}
        if config.tag is not None:
            fields[config.tag_field] = Literal[config.tag]  # ty: ignore[invalid-type-form]
        fields |= {field.encode_name: shape(field.type) for field in structs.fields(annotation)}
        described = TypedDict(annotation.__name__, fields)  # ty: ignore[invalid-argument-type, mismatched-typeddict-name]
        described.__doc__ = annotation.__doc__
        described.__module__ = annotation.__module__
        return described

    origin = get_origin(annotation)
    if origin is None or origin is Literal:
        return annotation

    arguments = tuple(shape(argument) for argument in get_args(annotation))

    return reduce(or_, arguments) if origin is UnionType else origin[arguments]


FrameSchema = Annotated[
    Frame,
    PlainValidator(lambda value: convert(value, Frame), json_schema_input_type=shape(Frame)),
    PlainSerializer(to_builtins, return_type=shape(Frame)),
]
"""pydantic 认得的 Frame, 只用来标注类型, 值仍是 Frame"""

DeltaSchema = Annotated[
    Delta,
    PlainValidator(lambda value: convert(value, Delta), json_schema_input_type=shape(Delta)),
    PlainSerializer(to_builtins, return_type=shape(Delta)),
]
"""pydantic 认得的 Delta, 只用来标注类型, 值仍是 Delta"""
