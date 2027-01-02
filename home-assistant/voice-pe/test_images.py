"""Check the OTA files selected by the flake apps without contacting a device."""

from io import BytesIO
from pathlib import Path
import sys

from esphome.ota_image import detect_platform, is_factory_image
from esptool.bin_image import ESP32S3FirmwareImage


def check(path, size):
    app = path.read_bytes()
    factory = path.with_name("firmware.factory.bin").read_bytes()
    assert path.name == "firmware.ota.bin"
    assert detect_platform(app) == "esp32" and not is_factory_image(app)
    assert is_factory_image(factory) and factory[0x10000:] == app
    assert b"voice-archive-v2" in app

    for data in (app, factory):
        image = ESP32S3FirmwareImage(BytesIO(data))
        assert image.chip_id == image.ROM_LOADER.IMAGE_CHIP_ID
        assert image.flash_size_freq & 0xF0 == image.ROM_LOADER.FLASH_SIZES[size]
        assert image.checksum == image.calculate_checksum()
        assert image.append_digest and image.stored_digest == image.calc_digest


if __name__ == "__main__":
    check(Path(sys.argv[1]), "8MB")
    check(Path(sys.argv[2]), "16MB")
