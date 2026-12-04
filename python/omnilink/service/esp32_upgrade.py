"""Validate ESP32-S3 application images and provide the optional ROM USB recovery path."""
import hashlib
import struct
import sys
import zlib
from pathlib import Path


IMAGE_MAX = 4 * 1024 * 1024
APP_MAGIC = 0xABCD5432
PARTITION_ADDRESS = 0x8000
OTA_DATA = 0xD000
APP_ADDRESS = 0x10000
REV1_PROJECT = b"omnilink-lite-rev1"


def image_info(image):
    if (not 288 <= len(image) <= IMAGE_MAX or image[0] != 0xE9 or not 1 <= image[1] <= 16
            or struct.unpack_from("<H", image, 12)[0] != 9 or image[23] != 1
            or struct.unpack_from("<I", image, 32)[0] != APP_MAGIC):
        raise ValueError("请选择 OmniLink Lite 的控制器固件 firmware.bin。")
    position = 24
    checksum = 0xEF
    for _ in range(image[1]):
        if position + 8 > len(image) - 32:
            raise ValueError("控制器固件段头不完整。")
        size = struct.unpack_from("<I", image, position + 4)[0]
        position += 8
        end = position + size
        if end > len(image) - 32:
            raise ValueError("控制器固件段不完整。")
        for byte in memoryview(image)[position:end]:
            checksum ^= byte
        position = end
    image_end = (position + 16) & ~15
    if (image_end + 32 != len(image) or image[image_end - 1] != checksum
            or hashlib.sha256(image[:image_end]).digest() != image[image_end:]):
        raise ValueError("控制器固件校验失败。")
    project = image[80:112].split(b"\0", 1)[0]
    if project != REV1_PROJECT or image[3] >> 4 != 4:
        raise ValueError("请选择与当前 OmniLink Lite 控制器匹配的固件。")
    if image[3] >> 4 != 4:
        raise ValueError("固件的存储配置与控制器不匹配。")
    return {"version": image[48:80].split(b"\0", 1)[0].decode("utf-8", "replace"),
            "target": "rev1",
            "sha256": hashlib.sha256(image).hexdigest(), "size": len(image), "elf_sha256": image[176:208]}


def app_slot(table, otadata):
    partitions = {}
    for position in range(0, len(table) - 31, 32):
        entry = table[position:position + 32]
        magic, kind, subtype, address, size = struct.unpack_from("<HBBII", entry)
        if magic == 0xEBEB:
            if entry[16:] != hashlib.md5(table[:position]).digest():
                raise ValueError("设备分区表校验失败。")
            break
        if magic == 0xFFFF:
            break
        if magic != 0x50AA or (kind, subtype) in partitions:
            raise ValueError("设备分区表无效。")
        partitions[kind, subtype] = (address, size)
    ota0 = partitions.get((0, 0x10))
    if ota0 != (APP_ADDRESS, 0x400000):
        raise ValueError("设备分区布局与 OmniLink Lite 不匹配。")
    size = ota0[1]
    if (partitions.get((0, 0x11)) != (APP_ADDRESS + size, size)
            or partitions.get((1, 0)) != (OTA_DATA, 0x2000)
            or partitions.get((1, 2)) != (0x9000, 0x4000)
            or sum(kind == 0 for kind, _ in partitions) != 2):
        raise ValueError("设备分区布局与 OmniLink Lite 不匹配。")

    sequences = []
    for offset in (0, 0x1000):
        entry = otadata[offset:offset + 32]
        seq, state, crc = struct.unpack("<I20xII", entry)
        if 0 < seq < 0xFFFFFFFF and state not in (3, 4) and crc == zlib.crc32(entry[:4], 0xFFFFFFFF):
            sequences.append(seq)
    slot = (max(sequences) - 1) % 2 if sequences else 0
    return APP_ADDRESS + slot * size, size


def flash(port, file):
    import esptool
    import serial

    image = file.read_bytes()
    image_info(image)
    with serial.Serial(port, 115200, exclusive=True) as transport:
        esp = esptool.detect_chip(transport)
        try:
            if (esp.CHIP_NAME != "ESP32-S3" or esp.secure_download_mode
                    or esp.get_secure_boot_enabled() or esp.get_flash_encryption_enabled()):
                raise ValueError("当前设备不支持此 USB 应用升级方式。")
            if not esp.IS_STUB:
                esp = esp.run_stub()
            address, capacity = app_slot(esp.read_flash(PARTITION_ADDRESS, 0xC00),
                                         esp.read_flash(OTA_DATA, 0x2000))
            if len(image) > capacity:
                raise ValueError("固件超过设备应用分区容量。")
            current = esp.read_flash(address, 112)
            if struct.unpack_from("<I", current, 32)[0] != APP_MAGIC or current[80:112].split(b"\0", 1)[0] != REV1_PROJECT:
                raise ValueError("当前启动分区不是受支持的 OmniLink Lite 应用。")
            expected_size = 4
            if image[3] >> 4 != expected_size:
                raise ValueError("固件的 Flash 容量配置与当前设备的分区布局不匹配。")
            esp.change_baud(460800)
            # Reuse the stub that read the partition table. esptool.main otherwise uploads another one.
            esptool.main(["--chip", "esp32s3", "--no-stub", "--after", "no_reset_stub",
                          "write_flash", "--compress", "--flash_size", "keep", hex(address), str(file)], esp=esp)
        finally:
            esp.hard_reset()


if __name__ == "__main__":
    try:
        flash(sys.argv[1], Path(sys.argv[2]))
    except Exception as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(1)
