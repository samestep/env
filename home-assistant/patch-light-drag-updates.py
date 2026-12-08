"""Enable live drag updates for individual Zigbee2MQTT lights."""

import gzip
from hashlib import sha256
from pathlib import Path
import re
import subprocess
import sys


DRAG_UPDATE = re.compile(
    rb"(?P<prefix>(?P<handler>_(?:hsColor|ctColor)CursorMoved)\(\w+\)\{[^{}]*?)"
    rb"(?P<throttled>this\._throttleUpdateColor(?P<temp>Temp)?\(\))"
)
ZIGBEE_LIGHT = (
    # HA 2026.11 moved these controls to context-based service calls. The
    # root app still holds the device and entity registries.
    rb"((hass)=>hass?.devices?.[hass.entities?.[this.stateObj?.entity_id]?.device_id]"
    rb'?.identifiers?.some(([domain,id])=>domain==="mqtt"&&/^zigbee2mqtt_0x[\da-f]{16}$/i.test(id)))'
    rb'(this.hass??this.ownerDocument?.querySelector("home-assistant")?.hass)'
)
BRIGHTNESS_TAG = b'"ha-state-control-light-brightness")'
BRIGHTNESS_RENDER_ARGS = re.compile(
    rb"(this\.value,\(0,\w+\.\w+\)\(this\.stateObj\),)this\._valueChanged,"
)


def write_asset(source: Path, contents: bytes, output: Path) -> None:
    output.write_bytes(contents)
    if source.with_suffix(source.suffix + ".gz").exists():
        output.with_suffix(output.suffix + ".gz").write_bytes(
            gzip.compress(contents, mtime=0)
        )
    if source.with_suffix(source.suffix + ".br").exists():
        subprocess.run(["brotli", "--force", str(output)], check=True)


def write_versioned_script(source: Path, contents: bytes) -> Path:
    # Home Assistant and its service workers cache these URLs by filename.
    stem, _ = source.stem.rsplit(".", 1)
    version = sha256(contents).hexdigest()[:16]
    output = source.with_name(f"{stem}.{version}.js")
    write_asset(source, contents, output)
    return output


def replace_drag_update(match: re.Match[bytes]) -> bytes:
    direct_update = b"this._updateColorTemp()" if match["temp"] else b"this._updateColor()"
    return match["prefix"] + b"(" + ZIGBEE_LIGHT + b"?" + direct_update + b":" + match["throttled"] + b")"


def replace_once(contents: bytes, old: bytes, new: bytes) -> bytes:
    if contents.count(old) != 1:
        raise SystemExit(f"Expected one occurrence of {old!r} in brightness control")
    return contents.replace(old, new)


def patch_brightness(contents: bytes) -> bytes:
    end = contents.index(BRIGHTNESS_TAG)
    start = contents.rindex(b"updated(", 0, end)
    control = contents[start:end]
    # The slider owns its value while pressed. Ignore older device reports until release.
    control = replace_once(
        control,
        b'has("stateObj")&&',
        b'has("stateObj")&&!(this.renderRoot.querySelector("ha-control-slider")?.pressed&&'
        + ZIGBEE_LIGHT
        + b")&&",
    )
    control = replace_once(
        control,
        b"}_valueChanged(",
        b"}_brightnessSliderMoved(event){if(event.currentTarget.pressed&&"
        + ZIGBEE_LIGHT
        + b")this._valueChanged(event)}_valueChanged(",
    )
    if b'@value-changed="${this._valueChanged}"' in control:
        control = replace_once(
            control,
            b'@value-changed="${this._valueChanged}"',
            b'@slider-moved="${this._brightnessSliderMoved}" @value-changed="${this._valueChanged}"',
        )
    elif b'@value-changed=${this._valueChanged}' in control:
        control = replace_once(
            control,
            b'@value-changed=${this._valueChanged}',
            b'@slider-moved=${this._brightnessSliderMoved} @value-changed=${this._valueChanged}',
        )
    else:
        # The legacy tagged template passes event handlers as separate arguments.
        control = replace_once(control, b'@value-changed="${0}"', b'@slider-moved="${0}" @value-changed="${0}"')
        control, count = BRIGHTNESS_RENDER_ARGS.subn(
            rb"\g<1>this._brightnessSliderMoved,this._valueChanged,", control
        )
        if count != 1:
            raise SystemExit("Expected one legacy brightness slider argument list")
    return contents[:start] + control + contents[end:]


frontend = Path(sys.argv[1])
filenames = {}
for bundle in ("frontend_latest", "frontend_es5"):
    directory = frontend / bundle
    chunk_versions = {}
    controls = set()
    for script in list(directory.glob("*.js")):
        original = script.read_bytes()
        controls.update(match["handler"] for match in DRAG_UPDATE.finditer(original))
        patched = DRAG_UPDATE.sub(replace_drag_update, original)
        if BRIGHTNESS_TAG in original:
            controls.add(BRIGHTNESS_TAG)
            patched = patch_brightness(patched)
        if patched == original:
            continue
        updated_script = write_versioned_script(script, patched)
        filenames[script.name.encode()] = updated_script.name.encode()
        chunk_versions[script.stem.rsplit(".", 1)[1].encode()] = updated_script.stem.rsplit(".", 1)[1].encode()

    expected_controls = {b"_hsColorCursorMoved", b"_ctColorCursorMoved", BRIGHTNESS_TAG}
    if controls != expected_controls:
        raise SystemExit(f"Missing light drag controls in {bundle}: {expected_controls - controls}")

    # The entry scripts construct lazy chunk URLs from a chunk ID and its hash.
    for entry_name in ("app", "authorize", "onboarding"):
        (entry,) = directory.glob(f"{entry_name}.*.js")
        contents = entry.read_bytes()
        for original_version, updated_version in chunk_versions.items():
            if original_version not in contents:
                raise SystemExit(f"Missing a light control chunk reference in {entry.name}")
            contents = contents.replace(original_version, updated_version)
        updated_entry = write_versioned_script(entry, contents)
        filenames[entry.name.encode()] = updated_entry.name.encode()

# Keep the old hashed files available to browser tabs opened before the rebuild.
# New page loads and service workers use the updated entry scripts and chunks.
for name in (
    "index.html",
    "authorize.html",
    "onboarding.html",
    "sw-modern.js",
    "sw-legacy.js",
    "service_worker.js",
):
    asset = frontend / name
    contents = asset.read_bytes()
    for original, updated in filenames.items():
        contents = contents.replace(original, updated)
    write_asset(asset, contents, asset)
