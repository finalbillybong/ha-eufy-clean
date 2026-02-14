"""Protobuf encode/decode utilities for Eufy Clean communication.

Ported from martijnpoppen/eufy-clean src/lib/utils.ts.
Provides a lightweight runtime protobuf encoder/decoder that reads .proto
files directly without requiring the protoc compiler.
"""

from __future__ import annotations

import base64
import logging
import os
import struct
from typing import Any

_LOGGER = logging.getLogger(__name__)

PROTO_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "proto")


# ---------------------------------------------------------------------------
# Minimal .proto file parser
# ---------------------------------------------------------------------------

def _parse_proto_file(filename: str) -> str:
    """Read a .proto file from the proto directory."""
    filepath = os.path.join(PROTO_DIR, filename)
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read()


def _strip_comments(text: str) -> str:
    """Strip C-style and line comments."""
    result: list[str] = []
    i = 0
    in_string = False
    while i < len(text):
        if text[i] == '"' and (i == 0 or text[i - 1] != "\\"):
            in_string = not in_string
            result.append(text[i])
            i += 1
        elif not in_string and text[i : i + 2] == "//":
            while i < len(text) and text[i] != "\n":
                i += 1
        elif not in_string and text[i : i + 2] == "/*":
            i += 2
            while i < len(text) - 1 and text[i : i + 2] != "*/":
                i += 1
            i += 2
        else:
            result.append(text[i])
            i += 1
    return "".join(result)


class _MessageSchema:
    """Schema for a protobuf message type."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.fields: dict[str, dict[str, Any]] = {}  # name -> {type, number, repeated}
        self.enums: dict[str, dict[str, int]] = {}  # enum_name -> {value_name: int}
        self.messages: dict[str, _MessageSchema] = {}  # nested message schemas
        self.oneofs: dict[str, list[str]] = {}  # oneof_name -> [field_names]

    def get_field_by_number(self, num: int) -> tuple[str, dict[str, Any]] | None:
        """Look up a field by its number."""
        for fname, fdef in self.fields.items():
            if fdef["number"] == num:
                return fname, fdef
        return None


def _parse_messages(content: str) -> tuple[dict[str, _MessageSchema], dict[str, dict[str, int]], list[str]]:
    """Parse proto content into message schemas, top-level enums, and imports."""
    content = _strip_comments(content)

    imports: list[str] = []
    top_enums: dict[str, dict[str, int]] = {}

    # Extract imports
    for line in content.split("\n"):
        line = line.strip()
        if line.startswith("import"):
            parts = line.split('"')
            if len(parts) >= 2:
                imports.append(parts[1])

    schemas: dict[str, _MessageSchema] = {}
    _parse_block(content, schemas, top_enums, "")
    return schemas, top_enums, imports


def _parse_block(
    content: str,
    schemas: dict[str, _MessageSchema],
    top_enums: dict[str, dict[str, int]],
    prefix: str,
) -> None:
    """Recursively parse message and enum blocks."""
    pos = 0
    while pos < len(content):
        # Find next message or enum keyword at current nesting level
        msg_idx = _find_keyword(content, "message ", pos)
        enum_idx = _find_keyword(content, "enum ", pos)

        next_idx = min(
            msg_idx if msg_idx >= 0 else len(content),
            enum_idx if enum_idx >= 0 else len(content),
        )

        if next_idx >= len(content):
            break

        if next_idx == msg_idx and msg_idx >= 0:
            # Parse message
            keyword_end = msg_idx + len("message ")
            name_end = content.index("{", keyword_end)
            name = content[keyword_end:name_end].strip()

            brace_start = name_end
            brace_end = _find_matching_brace(content, brace_start)
            if brace_end < 0:
                break

            inner = content[brace_start + 1 : brace_end]
            schema = _MessageSchema(name)

            # Parse fields from inner content (non-nested parts)
            _parse_fields(inner, schema)

            # Recursively parse nested messages and enums
            nested_schemas: dict[str, _MessageSchema] = {}
            nested_enums: dict[str, dict[str, int]] = {}
            _parse_block(inner, nested_schemas, nested_enums, prefix + name + ".")

            schema.messages = nested_schemas
            schema.enums.update(nested_enums)

            schemas[name] = schema
            pos = brace_end + 1

        elif next_idx == enum_idx and enum_idx >= 0:
            keyword_end = enum_idx + len("enum ")
            name_end = content.index("{", keyword_end)
            name = content[keyword_end:name_end].strip()

            brace_start = name_end
            brace_end = _find_matching_brace(content, brace_start)
            if brace_end < 0:
                break

            inner = content[brace_start + 1 : brace_end]
            enum_values: dict[str, int] = {}
            for line in inner.split(";"):
                line = line.strip()
                if "=" in line:
                    parts = line.split("=")
                    ename = parts[0].strip()
                    try:
                        eval_ = int(parts[1].strip())
                        enum_values[ename] = eval_
                    except (ValueError, IndexError):
                        pass
            top_enums[name] = enum_values
            pos = brace_end + 1
        else:
            break


def _find_keyword(content: str, keyword: str, start: int) -> int:
    """Find a keyword at the current nesting level (not inside braces)."""
    depth = 0
    pos = start
    while pos < len(content) - len(keyword):
        if content[pos] == "{":
            depth += 1
        elif content[pos] == "}":
            depth -= 1
        elif depth == 0 and content[pos : pos + len(keyword)] == keyword:
            # Make sure it's not inside a string
            return pos
        pos += 1
    return -1


def _find_matching_brace(content: str, start: int) -> int:
    """Find the matching closing brace for an opening brace at start."""
    if content[start] != "{":
        return -1
    depth = 1
    pos = start + 1
    while pos < len(content) and depth > 0:
        if content[pos] == "{":
            depth += 1
        elif content[pos] == "}":
            depth -= 1
        pos += 1
    return pos - 1 if depth == 0 else -1


def _parse_fields(content: str, schema: _MessageSchema) -> None:
    """Parse field definitions from message content (top level only)."""
    depth = 0
    current_oneof: str | None = None

    for line in content.split(";"):
        # Track brace depth to skip nested messages/enums
        for ch in line:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth < 0:
                    depth = 0

        if depth > 0:
            continue

        line = line.strip()
        if not line or line.startswith("message ") or line.startswith("enum "):
            continue

        # Handle oneof blocks (simplified - just parse the fields inside)
        if "oneof " in line:
            parts = line.split("oneof ")
            if len(parts) > 1:
                oneof_name = parts[1].split("{")[0].strip()
                current_oneof = oneof_name
                schema.oneofs[oneof_name] = []
                # The rest after { might contain a field
                if "{" in line:
                    line = line.split("{", 1)[1].strip()
                else:
                    continue

        if "}" in line and current_oneof:
            line = line.split("}")[0].strip()
            if not line:
                current_oneof = None
                continue

        # Parse field: [repeated] type name = number
        if "=" not in line:
            continue

        parts = line.split("=")
        if len(parts) != 2:
            continue

        try:
            field_num = int(parts[1].strip().rstrip("}").strip())
        except ValueError:
            continue

        field_def_str = parts[0].strip()
        tokens = field_def_str.split()

        if len(tokens) < 2:
            continue

        repeated = False
        if tokens[0] == "repeated":
            repeated = True
            tokens = tokens[1:]

        if len(tokens) < 2:
            continue

        field_type = tokens[0]
        field_name = tokens[1]

        schema.fields[field_name] = {
            "type": field_type,
            "number": field_num,
            "repeated": repeated,
        }

        if current_oneof:
            schema.oneofs[current_oneof].append(field_name)


# ---------------------------------------------------------------------------
# Protobuf wire format encoder/decoder
# ---------------------------------------------------------------------------

def _encode_varint(value: int) -> bytes:
    """Encode an unsigned integer as a protobuf varint."""
    if value < 0:
        value = value & 0xFFFFFFFFFFFFFFFF
    parts = bytearray()
    while value > 0x7F:
        parts.append((value & 0x7F) | 0x80)
        value >>= 7
    parts.append(value & 0x7F)
    return bytes(parts)


def _decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    """Decode a varint. Returns (value, new_position)."""
    result = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        result |= (byte & 0x7F) << shift
        pos += 1
        if not (byte & 0x80):
            break
        shift += 7
    return result, pos


def _zigzag_encode(value: int) -> int:
    """Zigzag-encode a signed integer."""
    return (value << 1) ^ (value >> 31)


def _zigzag_decode(value: int) -> int:
    """Zigzag-decode to a signed integer."""
    return (value >> 1) ^ -(value & 1)


class ProtoCodec:
    """Lightweight runtime protobuf encoder/decoder.

    Reads .proto files directly and provides encode/decode without protoc.
    """

    def __init__(self) -> None:
        self._schemas: dict[str, _MessageSchema] = {}
        self._loaded_files: set[str] = set()

    def load_proto(self, filename: str) -> None:
        """Load and parse a .proto file into the schema registry."""
        if filename in self._loaded_files:
            return

        content = _parse_proto_file(filename)
        schemas, top_enums, imports = _parse_messages(content)

        # Load imports first
        for imp in imports:
            imp_file = imp.split("/")[-1] if "/" in imp else imp
            self.load_proto(imp_file)

        # Merge schemas
        for name, schema in schemas.items():
            self._schemas[name] = schema

        self._loaded_files.add(filename)

    def _resolve_schema(
        self, type_name: str, parent: _MessageSchema | None = None
    ) -> _MessageSchema | None:
        """Resolve a type name to a schema, checking nested types first."""
        if parent:
            nested = parent.messages.get(type_name)
            if nested:
                return nested
        return self._schemas.get(type_name)

    def _resolve_enum(
        self, type_name: str, parent: _MessageSchema | None = None
    ) -> dict[str, int] | None:
        """Resolve a type name to an enum definition."""
        if parent:
            enum_def = parent.enums.get(type_name)
            if enum_def:
                return enum_def
        # Check all schemas for the enum
        for schema in self._schemas.values():
            if type_name in schema.enums:
                return schema.enums[type_name]
        return None

    # -- Encoding --

    def encode(
        self, message_type: str, obj: dict[str, Any], delimited: bool = True
    ) -> str:
        """Encode a dict to base64 protobuf string."""
        schema = self._schemas.get(message_type)
        if not schema:
            _LOGGER.warning("Unknown message type for encode: %s", message_type)
            return ""

        msg_bytes = self._encode_msg(schema, obj)

        if delimited:
            msg_bytes = _encode_varint(len(msg_bytes)) + msg_bytes

        return base64.b64encode(msg_bytes).decode("ascii")

    def _encode_msg(self, schema: _MessageSchema, obj: dict[str, Any]) -> bytes:
        """Encode a dict into protobuf bytes for a given schema."""
        parts: list[bytes] = []

        for field_name, value in obj.items():
            fdef = schema.fields.get(field_name)
            if fdef is None:
                continue

            fnum = fdef["number"]
            ftype = fdef["type"]
            is_repeated = fdef.get("repeated", False)

            values = value if (is_repeated and isinstance(value, list)) else [value]
            for v in values:
                encoded = self._encode_value(fnum, ftype, v, schema)
                if encoded:
                    parts.append(encoded)

        return b"".join(parts)

    def _encode_value(
        self, field_num: int, field_type: str, value: Any, parent: _MessageSchema
    ) -> bytes:
        """Encode a single field value with its tag."""
        # Check enum
        enum_def = self._resolve_enum(field_type, parent)
        if enum_def is not None:
            if isinstance(value, str):
                value = enum_def.get(value, 0)
            tag = _encode_varint((field_num << 3) | 0)
            return tag + _encode_varint(int(value))

        # Primitive types
        if field_type in ("uint32", "uint64", "int32", "int64"):
            tag = _encode_varint((field_num << 3) | 0)
            return tag + _encode_varint(int(value))

        if field_type in ("sint32", "sint64"):
            tag = _encode_varint((field_num << 3) | 0)
            return tag + _encode_varint(_zigzag_encode(int(value)))

        if field_type == "bool":
            tag = _encode_varint((field_num << 3) | 0)
            return tag + _encode_varint(1 if value else 0)

        if field_type == "string":
            encoded = str(value).encode("utf-8")
            tag = _encode_varint((field_num << 3) | 2)
            return tag + _encode_varint(len(encoded)) + encoded

        if field_type == "bytes":
            if isinstance(value, str):
                raw = base64.b64decode(value)
            else:
                raw = bytes(value)
            tag = _encode_varint((field_num << 3) | 2)
            return tag + _encode_varint(len(raw)) + raw

        if field_type == "double":
            tag = _encode_varint((field_num << 3) | 1)
            return tag + struct.pack("<d", float(value))

        if field_type == "float":
            tag = _encode_varint((field_num << 3) | 5)
            return tag + struct.pack("<f", float(value))

        if field_type in ("fixed32", "sfixed32"):
            tag = _encode_varint((field_num << 3) | 5)
            return tag + struct.pack("<I" if field_type == "fixed32" else "<i", int(value))

        if field_type in ("fixed64", "sfixed64"):
            tag = _encode_varint((field_num << 3) | 1)
            return tag + struct.pack("<Q" if field_type == "fixed64" else "<q", int(value))

        # Nested message
        sub_schema = self._resolve_schema(field_type, parent)
        if sub_schema is not None and isinstance(value, dict):
            sub_bytes = self._encode_msg(sub_schema, value)
            tag = _encode_varint((field_num << 3) | 2)
            return tag + _encode_varint(len(sub_bytes)) + sub_bytes

        # Unknown type with int value
        if isinstance(value, (int, bool)):
            tag = _encode_varint((field_num << 3) | 0)
            return tag + _encode_varint(int(value))

        _LOGGER.debug("Cannot encode field %d type %s value %s", field_num, field_type, value)
        return b""

    # -- Decoding --

    def decode(
        self, message_type: str, base64_value: str, delimited: bool = True
    ) -> dict[str, Any]:
        """Decode a base64 protobuf string to a dict."""
        try:
            data = base64.b64decode(base64_value)
        except Exception:
            _LOGGER.warning("Failed to base64-decode for %s", message_type)
            return {}

        schema = self._schemas.get(message_type)
        if not schema:
            _LOGGER.debug("Unknown message type for decode: %s", message_type)
            return {}

        pos = 0
        if delimited and len(data) > 0:
            _length, pos = _decode_varint(data, 0)

        return self._decode_msg(schema, data, pos, len(data))

    def _decode_msg(
        self, schema: _MessageSchema, data: bytes, start: int, end: int
    ) -> dict[str, Any]:
        """Decode protobuf bytes into a dict using a schema."""
        result: dict[str, Any] = {}
        pos = start

        while pos < end and pos < len(data):
            tag, pos = _decode_varint(data, pos)
            field_number = tag >> 3
            wire_type = tag & 0x07

            field_info = schema.get_field_by_number(field_number)

            if wire_type == 0:  # Varint
                value, pos = _decode_varint(data, pos)
                if field_info:
                    fname, fdef = field_info
                    value = self._coerce_varint(value, fdef["type"], schema)
                    if fdef.get("repeated"):
                        result.setdefault(fname, []).append(value)
                    else:
                        result[fname] = value

            elif wire_type == 2:  # Length-delimited
                length, pos = _decode_varint(data, pos)
                chunk = data[pos : pos + length]
                pos += length

                if field_info:
                    fname, fdef = field_info
                    ftype = fdef["type"]
                    decoded = self._decode_length_delimited(ftype, chunk, schema)
                    if fdef.get("repeated"):
                        result.setdefault(fname, []).append(decoded)
                    else:
                        result[fname] = decoded

            elif wire_type == 1:  # 64-bit
                if pos + 8 <= len(data):
                    if field_info:
                        fname, fdef = field_info
                        if fdef["type"] == "double":
                            result[fname] = struct.unpack_from("<d", data, pos)[0]
                        else:
                            result[fname] = struct.unpack_from("<Q", data, pos)[0]
                pos += 8

            elif wire_type == 5:  # 32-bit
                if pos + 4 <= len(data):
                    if field_info:
                        fname, fdef = field_info
                        if fdef["type"] == "float":
                            result[fname] = struct.unpack_from("<f", data, pos)[0]
                        else:
                            result[fname] = struct.unpack_from("<I", data, pos)[0]
                pos += 4

            else:
                _LOGGER.debug("Unknown wire type %d at pos %d", wire_type, pos)
                break

        return result

    def _coerce_varint(
        self, value: int, field_type: str, parent: _MessageSchema
    ) -> Any:
        """Coerce a raw varint into the appropriate Python type."""
        if field_type in ("sint32", "sint64"):
            return _zigzag_decode(value)
        if field_type == "bool":
            return bool(value)

        # Check if enum
        enum_def = self._resolve_enum(field_type, parent)
        if enum_def:
            for ename, eval_ in enum_def.items():
                if eval_ == value:
                    return ename
            return value

        return value

    def _decode_length_delimited(
        self, field_type: str, chunk: bytes, parent: _MessageSchema
    ) -> Any:
        """Decode a length-delimited field."""
        if field_type == "string":
            return chunk.decode("utf-8", errors="replace")
        if field_type == "bytes":
            return base64.b64encode(chunk).decode("ascii")

        # Try as sub-message
        sub_schema = self._resolve_schema(field_type, parent)
        if sub_schema:
            return self._decode_msg(sub_schema, chunk, 0, len(chunk))

        # Fallback: return as base64
        return base64.b64encode(chunk).decode("ascii")


# ---------------------------------------------------------------------------
# Module-level API
# ---------------------------------------------------------------------------

_codec: ProtoCodec | None = None


def get_codec() -> ProtoCodec:
    """Get the global ProtoCodec, loading all proto files on first access."""
    global _codec
    if _codec is None:
        _codec = ProtoCodec()
        for proto_file in [
            "common.proto",
            "clean_param.proto",
            "control.proto",
            "work_status.proto",
            "error_code.proto",
            "clean_statistics.proto",
            "consumable.proto",
        ]:
            try:
                _codec.load_proto(proto_file)
            except Exception:
                _LOGGER.exception("Failed to load %s", proto_file)
    return _codec


def proto_encode(message_type: str, obj: dict[str, Any], delimited: bool = True) -> str:
    """Encode a dict to a base64 protobuf string.

    Args:
        message_type: e.g. "ModeCtrlRequest"
        obj: dict matching the proto message structure
        delimited: prepend length varint (matches JS SDK's encodeDelimited)

    Returns:
        Base64-encoded string
    """
    return get_codec().encode(message_type, obj, delimited)


def proto_decode(message_type: str, base64_value: str, delimited: bool = True) -> dict[str, Any]:
    """Decode a base64 protobuf string to a dict.

    Args:
        message_type: e.g. "WorkStatus"
        base64_value: base64-encoded protobuf data
        delimited: data has a length-varint prefix (matches JS SDK's decodeDelimited)

    Returns:
        Decoded dict
    """
    return get_codec().decode(message_type, base64_value, delimited)
