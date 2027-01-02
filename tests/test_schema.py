from msgspec.json import encode, schema_components
from pydantic import TypeAdapter

from tapehead import AssistantMessage, Delta, Frame, TextDelta, ToolCallDelta, UsageDelta
from tapehead.event import Generated
from tapehead.message import ToolCall
from tapehead.schema import DeltaSchema, FrameSchema


def test_the_schema_describes_what_is_encoded() -> None:
    """字段与 msgspec 自己给出的一致, 并且全是必填, 前端不必防备一个总会出现的字段"""

    described = TypeAdapter(FrameSchema | DeltaSchema).json_schema(mode="serialization")["$defs"]
    _, components = schema_components([Frame, Delta])

    for name, component in components.items():
        assert described[name]["properties"].keys() == component["properties"].keys()
        assert set(described[name]["required"]) == component["properties"].keys()


def test_frames_and_deltas_are_sent_as_they_are_on_the_tape() -> None:
    """经 pydantic 送出的与 msgspec 编码的逐字节相同"""

    delta = ToolCallDelta(id="a", name="weather", chunk="{}")
    message = AssistantMessage(content="", tool_calls=[ToolCall(id="a", name="weather", arguments="{}")])
    frame = Frame(
        recorded_at=1.0, event=Generated(stream=[delta, UsageDelta(input_tokens=1, output_tokens=2)], message=message)
    )
    adapter = TypeAdapter(FrameSchema | DeltaSchema)

    for item in (frame, delta, TextDelta(chunk="你")):
        assert adapter.dump_json(adapter.validate_python(item)) == encode(item)
