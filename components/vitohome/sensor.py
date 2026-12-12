import esphome.codegen as cg
from esphome.components import sensor
import esphome.config_validation as cv
from esphome.const import CONF_ADDRESS, CONF_NAME, CONF_UPDATE_INTERVAL

from . import (
    ACCESS_GFA,
    ACCESS_RPC,
    BIT_MASK_SCHEMA,
    CONF_ACCESS,
    CONF_BIT_MASK,
    CONF_BYTE_LENGTH,
    CONF_BYTE_OFFSET,
    CONF_CONVERTER,
    CONF_FACTOR,
    CONF_LENGTH,
    CONF_PARTS,
    CONF_PREFIX,
    CONF_SIGNED,
    CONF_VITOHOME_ID,
    CONVERTERS,
    MAX_P300_READ_LENGTH,
    RPC_PREFIX_SCHEMA,
    VitoHomeComponent,
    converter_big_endian,
    datapoint_expression,
    emit_access,
    emit_bit_mask,
    emit_poll_interval,
    poll_update_interval,
    pop_poll_interval,
    read_access,
    resolve_signed,
    scale_literal,
    validate_bit_field,
    validate_converter_length,
    vitohome_ns,
)

DEPENDENCIES = ["vitohome"]


VitoSensor = vitohome_ns.class_("VitoSensor", sensor.Sensor, cg.Component)
VitoPartsSensor = vitohome_ns.class_("VitoPartsSensor", sensor.Sensor, cg.Component)
# PartsSequence::MAX_PARTS (parts_read.h).
PARTS_MAX = 4
CONF_STATUS_OFFSET = "status_offset"


def _validate_byte_offset(config):
    # With byte_offset, `length` is the BLOCK read (bytes fetched from the
    # wire, read at the block base so P300 gets an aligned read); the decoded
    # value is the FIELD of byte_length bytes (default 1) starting at
    # byte_offset. The whole field must lie inside the fetched block, and the
    # block read must stay within the single-telegram cap so it does not NAK
    # on P300.
    if CONF_BYTE_LENGTH in config and CONF_BYTE_OFFSET not in config:
        raise cv.Invalid("byte_length requires byte_offset", path=[CONF_BYTE_LENGTH])
    if CONF_BYTE_OFFSET not in config:
        return config
    field_width = config.get(CONF_BYTE_LENGTH, 1)
    if config[CONF_BYTE_OFFSET] + field_width > config[CONF_LENGTH]:
        raise cv.Invalid(
            f"byte_offset ({config[CONF_BYTE_OFFSET]}) + byte_length ({field_width}) "
            f"must be <= length ({config[CONF_LENGTH]})",
            path=[CONF_BYTE_OFFSET],
        )
    return config


def _validate_status_offset(config):
    # The status byte is part of the block, outside the value.
    if CONF_STATUS_OFFSET not in config:
        return config
    if CONF_BYTE_OFFSET not in config:
        raise cv.Invalid("status_offset requires byte_offset", path=[CONF_STATUS_OFFSET])
    status, start = config[CONF_STATUS_OFFSET], config[CONF_BYTE_OFFSET]
    if status >= config[CONF_LENGTH]:
        raise cv.Invalid(f"status_offset ({status}) must be < length ({config[CONF_LENGTH]})", path=[CONF_STATUS_OFFSET])
    if start <= status < start + config.get(CONF_BYTE_LENGTH, 1):
        raise cv.Invalid(f"status_offset ({status}) lies inside the value", path=[CONF_STATUS_OFFSET])
    return config


def _validate_length(config):
    # length is a plain field width (<=4, checked against the converter) UNLESS
    # byte_offset is set -- then it is a block read that may be as wide as the
    # P300 single-telegram cap so a byte deep inside a coding block is
    # reachable with an aligned read.
    length = config[CONF_LENGTH]
    if CONF_BYTE_OFFSET in config:
        if not 1 <= length <= MAX_P300_READ_LENGTH:
            raise cv.Invalid(
                f"with byte_offset, length is a block read and must be 1..{MAX_P300_READ_LENGTH} (got {length})",
                path=[CONF_LENGTH],
            )
    elif not 1 <= length <= 4:
        raise cv.Invalid(f"length must be between 1 and 4 bytes (got {length})", path=[CONF_LENGTH])
    return config


def _validate_converter_length_effective(config):
    # When extracting one byte, the converter decodes a length-1 value; check
    # the converter against 1, not the block read. Otherwise defer to the
    # normal converter-vs-length check.
    if CONF_BYTE_OFFSET in config:
        name = config[CONF_CONVERTER]
        # The block-extraction path (vito_sensor.cpp) decodes the field
        # little-endian only; a big-endian converter (rotatebytes) would be
        # silently mis-decoded. Enforce the LE-only invariant that path relies on
        # rather than letting the combination through to produce a wrong value.
        if converter_big_endian(name):
            raise cv.Invalid(
                f"converter '{name}' is big-endian and cannot be combined with "
                "byte_offset: the extracted field is decoded little-endian only",
                path=[CONF_CONVERTER],
            )
        allowed = CONVERTERS[name].lengths
        field_width = config.get(CONF_BYTE_LENGTH, 1)
        if field_width not in allowed:
            allowed_str = ", ".join(str(x) for x in allowed)
            raise cv.Invalid(
                f"converter '{name}' cannot decode a {field_width}-byte extracted field (supports length {allowed_str})",
                path=[CONF_CONVERTER],
            )
        return config
    return validate_converter_length(config)


_SINGLE_SCHEMA = cv.All(
    sensor.sensor_schema(VitoSensor)
    .extend(
        {
            cv.GenerateID(CONF_VITOHOME_ID): cv.use_id(VitoHomeComponent),
            cv.Required(CONF_ADDRESS): cv.hex_uint16_t,
            cv.Required(CONF_LENGTH): cv.positive_int,
            cv.Optional(CONF_CONVERTER, default="noconv"): cv.enum(CONVERTERS, lower=True),
            cv.Optional(CONF_SIGNED): cv.boolean,
            cv.Optional(CONF_BYTE_OFFSET): cv.int_range(min=0, max=MAX_P300_READ_LENGTH - 1),
            cv.Optional(CONF_BYTE_LENGTH): cv.int_range(min=1, max=4),
            # A heat pump's sensor status byte: unknown unless its low nibble is 0.
            cv.Optional(CONF_STATUS_OFFSET): cv.int_range(min=0, max=MAX_P300_READ_LENGTH - 1),
            # A field of one byte (decode.h, "bit fields"): extracted, then
            # scaled by the converter. Read-only here, so any 1-byte shape.
            cv.Optional(CONF_BIT_MASK): BIT_MASK_SCHEMA,
            cv.Optional(CONF_UPDATE_INTERVAL): poll_update_interval,
            # A GWG access mode (GWG only), selecting the TYPE byte per
            # GWGAccessMode (optolink_codec_gwg.h), `rpc` (P300 only) or `gfa` (KW and
            # P300); all checked in _final_validate (__init__.py). Default
            # omitted here, so a sensor that never sets this reads as before.
            cv.Optional(CONF_ACCESS): read_access,
            # The parameter of an `access: rpc` read (P300); see ACCESS_RPC in __init__.py.
            cv.Optional(CONF_PREFIX): RPC_PREFIX_SCHEMA,
        }
    )
    .extend(cv.COMPONENT_SCHEMA),
    _validate_length,
    _validate_converter_length_effective,
    _validate_byte_offset,
    _validate_status_offset,
    validate_bit_field(writable=False),
)


def _parts_access(value):
    """`access:` of a parts sensor: one read per part, so no procedure call."""
    value = read_access(value)
    if str(value) == ACCESS_RPC:
        raise cv.Invalid(f"'{ACCESS_RPC}' cannot read parts: use a GWG access mode or '{ACCESS_GFA}'")
    return value


_PART_SCHEMA = cv.Schema(
    {
        cv.Required(CONF_ADDRESS): cv.hex_uint16_t,
        cv.Optional(CONF_LENGTH, default=1): cv.int_range(min=1, max=4),
        cv.Optional(CONF_FACTOR, default=1): cv.int_range(min=1, max=0xFFFFFFFF),
    }
)


def _validate_parts(config):
    # parts_read.h checks each part below the first against the factor above
    # it, and the second reads assume the most significant part comes first.
    factors = [part[CONF_FACTOR] for part in config[CONF_PARTS]]
    for i in range(1, len(factors)):
        if factors[i] >= factors[i - 1]:
            raise cv.Invalid(
                f"part {i + 1}'s factor ({factors[i]}) must be below part {i}'s ({factors[i - 1]}): "
                "list the parts most significant first",
                path=[CONF_PARTS, i, CONF_FACTOR],
            )
    return config


_PARTS_SCHEMA = cv.All(
    sensor.sensor_schema(VitoPartsSensor)
    .extend(
        {
            cv.GenerateID(CONF_VITOHOME_ID): cv.use_id(VitoHomeComponent),
            cv.Required(CONF_PARTS): cv.All(cv.ensure_list(_PART_SCHEMA), cv.Length(min=2, max=PARTS_MAX)),
            cv.Optional(CONF_UPDATE_INTERVAL): poll_update_interval,
            cv.Optional(CONF_ACCESS): _parts_access,
        }
    )
    .extend(cv.COMPONENT_SCHEMA),
    _validate_parts,
)


def CONFIG_SCHEMA(config):  # noqa: N802 -- ESPHome looks the schema up by this name
    """`parts:` makes a VitoPartsSensor, otherwise a VitoSensor reads one datapoint."""
    if isinstance(config, dict) and CONF_PARTS in config:
        return _PARTS_SCHEMA(config)
    return _SINGLE_SCHEMA(config)


async def to_code(config):
    parent = await cg.get_variable(config[CONF_VITOHOME_ID])
    poll_ms = pop_poll_interval(config)
    var = await sensor.new_sensor(config)
    await cg.register_component(var, config)

    if CONF_PARTS in config:
        # Access first: add_part() gives each part the sensor's space.
        emit_access(var, config)
        for part in config[CONF_PARTS]:
            dp = datapoint_expression(config[CONF_NAME], part[CONF_ADDRESS], part[CONF_LENGTH])
            cg.add(var.add_part(parent, dp, part[CONF_FACTOR]))
        emit_poll_interval(var, poll_ms)
        cg.add(parent.register_entity(var))
        return

    cg.add(var.set_datapoint(datapoint_expression(config[CONF_NAME], config[CONF_ADDRESS], config[CONF_LENGTH])))
    # scale_literal emits a C++ *double* literal; passing the Python float here
    # would emit `0.1f`, quantizing the scale to float32 before the double math.
    cg.add(var.set_scale(scale_literal(config[CONF_CONVERTER])))
    cg.add(var.set_big_endian(converter_big_endian(config[CONF_CONVERTER])))
    cg.add(var.set_signed(resolve_signed(config)))
    if CONF_BYTE_OFFSET in config:
        cg.add(var.set_extract_byte(config[CONF_BYTE_OFFSET]))
        if CONF_BYTE_LENGTH in config:
            cg.add(var.set_extract_len(config[CONF_BYTE_LENGTH]))
    if CONF_STATUS_OFFSET in config:
        cg.add(var.set_status_offset(config[CONF_STATUS_OFFSET]))
    emit_bit_mask(var, config)
    emit_access(var, config)
    emit_poll_interval(var, poll_ms)

    cg.add(parent.register_entity(var))
