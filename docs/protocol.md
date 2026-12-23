# OMNILINK LITE USB serial protocol

**English** · [简体中文](protocol.zh-CN.md)

This public USB specification supports independent implementations in any language with serial I/O. The official SDK implements the protocol. [Reference implementation](../python/omnilink/protocol.py) · [Standalone USB reader](../examples/portable_usb/omnilink_usb.py)

1. Open the port at 921600 baud, 8N1, without flow control. Keep DTR and RTS low when opening it. Send a single `00` byte approximately every 500 ms as the host heartbeat.
2. Buffer incoming bytes across reads. At each `00` delimiter, COBS-decode the preceding nonempty packet. One read can contain part of a packet or several packets.
3. The angle, magnetic diagnostic and zero frames documented here decode to 64 bytes. Integers are little-endian. CRC-16/CCITT-FALSE covers bytes 0–61 with polynomial `0x1021`, initial value `0xFFFF`, no reflection, and final XOR zero. The CRC occupies bytes 62–63. Skip unknown, malformed or corrupt packets and resume at the next delimiter.
4. Check angle version and side, read seven signed values at offset 42, and apply the valid mask at offset 57. Reverse both values and validity into J1–J7 order. A direct reader owns the serial port. Applications sharing a device can use the SDK collector.

## Angle frame

| Offset | Length (bytes) | Field |
| --- | --- | --- |
| 0 | 2 | Header `5A A5` |
| 2 | 1 | Version: `03` right arm, `04` left arm |
| 3 | 1 | Payload length `40` |
| 4, 8, 12, 16, 20, 24 | 4 each | USB frame counter, send time, zero revision, sample counter, side (right 0, left 1), sample time |
| 28 | 14 | Raw values of the seven axes, `uint16` each |
| 42 | 14 | Zero-corrected angles of the seven axes, `int16` each, in 0.01°, range `[-18000, 18000)` |
| 56–61 | 1 each | Zero-applied mask, valid-axis mask, storage flags, no-acknowledge mask, continuous angle extension mask, bus-error mask |
| 62 | 2 | CRC |

Bits 0–6 at offset 60 correspond to J7–J1. For each set bit, add 36000 to a negative single-turn value or subtract 36000 from a nonnegative value. This restores continuity across ±180°. Read the single-turn value directly for clear bits. Continuous output saturates at −327.68° and +327.67°. Older firmware sends a zero extension mask.

Timestamps are the lower 32 bits of the device microsecond counter. On both arms, J1 (`0x21`) is nearest the controller and J7 (`0x27`) is at the handle. USB and the local service report slots in address order `0x27`–`0x21`, with bits 0–6 corresponding to J7–J1. The Python and C++ `Client` APIs expose J1–J7 order, with bit 0 representing J1. In the storage flags, bit 0 means available, bit 1 means a saved zero exists, and bit 2 means a load error.

### Mapping feedback to physical joints

![Left and right joint locations at the URDF zero configuration](joint-order.png)

J1 is closest to the base and J7 is at the handle. The illustration and table use the bundled URDF. Positive rotation follows the right-hand rule about the axis in **each joint's local frame**. The workbench converts degrees to radians and passes the angle to the named joint. For a custom URDF, use its joint axes and origins.

| Joint | USB slot / mask bit | Left URDF joint (positive axis) | Right URDF joint (positive axis) |
|---|---:|---|---|
| J1 | 6 | `left_joint_1` (+X) | `right_joint_1` (−X) |
| J2 | 5 | `left_joint_2` (+Y) | `right_joint_2` (+Y) |
| J3 | 4 | `left_joint_3` (+Z) | `right_joint_3` (+Z) |
| J4 | 3 | `left_joint_4` (−X) | `right_joint_4` (+X) |
| J5 | 2 | `left_joint_5` (+Z) | `right_joint_5` (+Z) |
| J6 | 1 | `left_joint_6` (+Y) | `right_joint_6` (+Y) |
| J7 | 0 | `left_joint_7` (+X) | `right_joint_7` (−X) |

**First connection check.** Hold the other joints still and move right J2 slightly. USB slot 5 should change, corresponding to the second value in J1–J7 order. Check that right J2 follows in the workbench. The figure shows the model at zero angles. Setting a device zero stores the current physical position of the selected joint. Align the physical calibration pose with the model reference when comparing the two.

### Timing for recording and display

- Plot trajectories against the **device sample time** at offset 24. The timestamp at offset 8 is taken on the device when preparing the transmit frame. Both use device microseconds.
- Within one boot, compute adjacent intervals as `(current_us - previous_us) & 0xffffffff`. For example, `0xfffffff0` to `0x00000020` is 48 µs. The counter wraps about every 71 minutes 35 seconds. Start a new segment after a device restart or connection generation change.
- To measure feedback age, subtract the host's latest reception timestamp from the current time on the same host monotonic clock. Measuring end-to-end motion-to-display latency requires additional timing information.

### Decoder test vector

This synthetic right-arm packet contains all 66 wire bytes, including the final `00` delimiter. Line breaks are for readability.

```text
06 5A A5 03 40 2A 01 01 04 70 8E 01 02 01 01 01
02 28 01 01 01 01 01 01 04 A0 86 01 01 01 01 01
01 01 01 01 01 01 01 01 01 01 0E BC 02 A8 FD F4
01 70 FE 2C 01 38 FF 64 01 03 6F 01 01 01 03 2D
69 00
```

After COBS decoding, expect header `5A A5 03 40` and CRC `0x692D` (least significant byte first). The USB sequence is 42 and the sample timestamp is 100000 µs. Bit 4 of the wire valid mask `0x6F` is clear, marking J3 invalid. In J1–J7 order the expected result is **[1.00°, −2.00°, invalid, −4.00°, 5.00°, −6.00°, 7.00°]**.

## Motion scaling

ID byte 42 advertises precision settings in bit 5 and clutch support in bit 6. The controller sends a 64-byte `MS 03 40` status frame on changes and about once a second. Byte 10 contains the shared precision rate as an integer from 10 to 100 percent. Bytes 11 and 12 are reserved. The nonzero uint32 revision starts at offset 16. The uint64 boot ID at offset 20 matches offset 44 of the ID frame. Commands use `MC 02 40`.

To save a precision rate, set MC byte 8 to 1, put the percentage in byte 10 and copy the original revision and boot ID to offsets 16 and 20. Use a nonzero uint32 request ID at offset 4. Send the sealed packet over USB with COBS framing or as one binary message on `/ws/workbench`. Confirm the matching MS request ID, boot ID, zero result in byte 9 and saved rate. On a conflict or timeout, read the current state before deciding whether to write again.

MS v3 byte 13 reports the chest display and web clutch in bits 0 and 1. Offset 28 holds the web clutch revision (uint32). ANGLE byte 58 retains storage flags in bits 0–2. Bit 7 marks a held sample. Bits 3–6 count releases of the last active clutch source modulo 16. Keep the scaled total and update the measurement baseline if either sample is held or the release count changed. This also handles skipped samples during a hold.

ANGLE frames retain measured values. The Python SDK weights subsequent joint increments for [scaled output](../README.md#scaled-output).

## Magnetic diagnostics

The `MG` v1 frame has the arm side at offset 4 (right 0, left 1), followed by the valid, magnetic field high (MGH), and magnetic field low (MGL) masks at offsets 5–7. Offsets 8 and 12 contain the four-byte sample counter and timestamp. The SDK reports alarms on valid axes.

## Zero position and heartbeat

Zero commands and replies start with ASCII `ZC` and `ZS` respectively. Offset 2 is `01` for the right arm and `02` for the left arm. Offset 3 is the length `40`, and offset 4 is a four-byte request ID. Request ID 0 is used for status frames sent by the device on its own.

Command offset 8 is the operation (0 query, 1 set zero, 2 clear offset, 3 undo), and offset 9 is the axis mask. Queries use mask 0. Other operations use `0x01` to `0x7F`. Offsets 10–61 are reserved and set to 0.

| Reply offset | Length (bytes) | Field |
| --- | --- | --- |
| 8–11 | 1 each | Operation, result, requested axis mask, current zero mask |
| 12, 16, 20, 24 | 4 each | Zero revision, USB frame counter at which the revision took effect, sample counter, sample time |
| 28 | 28 | Zero offset phase of the seven axes |
| 56, 57 | 1 each | Valid-axis mask, storage flags |
| 58 | 4 | Storage error code |
| 62 | 2 | CRC |

Result code 0 means success, 1 invalid command, 2 invalid mask, 3 invalid or stale data, 4 storage failure, 5 request ID conflict, and 6 no matching undo record.

Firmware supporting undo sets `0x08` in the `ZS` storage flags and sets `0x10` when an undo record is available. Operation 3 requires the mask of the latest calibration change for that arm. It writes the previous offsets to NVS. A device reboot clears the pending undo record.

While connected, the host sends a single `00` byte about every 500 ms as a heartbeat. If a zero command times out, query the device state before deciding whether to retry.
