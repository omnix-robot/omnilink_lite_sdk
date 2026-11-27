# OMNILINK LITE USB serial protocol

**English** · [简体中文](protocol.zh-CN.md)

The SDK uses a USB serial port at 921600 baud, 8N1, no flow control. Each frame has a 64-byte payload, COBS-encoded and delimited by `00`. Multi-byte integers are little-endian. Offset 62 holds the CRC-16/CCITT-FALSE of the first 62 bytes, with initial value `0xFFFF`.

## Angle frame

| Offset | Length (bytes) | Field |
| --- | --- | --- |
| 0 | 2 | Header `5A A5` |
| 2 | 1 | Version: `03` right arm, `04` left arm |
| 3 | 1 | Payload length `40` |
| 4, 8, 12, 16, 20, 24 | 4 each | USB frame counter, send time, zero revision, sample counter, side (right 0, left 1), sample time |
| 28 | 14 | Raw values of the seven axes, `uint16` each |
| 42 | 14 | Zero-corrected angles of the seven axes, `int16` each, in 0.01°, range `[-18000, 18000)` |
| 56–61 | 1 each | Zero-applied mask, valid-axis mask, storage flags, no-acknowledge mask, reserved, bus-error mask |
| 62 | 2 | CRC |

Timestamps are the lower 32 bits of the device microsecond counter. Bits 0–6 of each axis mask correspond to J1–J7. In the storage flags, bit 0 means available, bit 1 means a saved zero exists, and bit 2 means a load error.

## Zero position and heartbeat

Zero commands and replies start with ASCII `ZC` and `ZS` respectively. Offset 2 is `01` for the right arm and `02` for the left arm. Offset 3 is the length `40`, and offset 4 is a four-byte request ID. Request ID 0 is used for status frames sent by the device on its own.

Command offset 8 is the operation (0 query, 1 set zero, 2 restore), and offset 9 is the axis mask. Queries use mask 0; other operations use `0x01` to `0x7F`. Offsets 10–61 are reserved and set to 0.

| Reply offset | Length (bytes) | Field |
| --- | --- | --- |
| 8–11 | 1 each | Operation, result, requested axis mask, current zero mask |
| 12, 16, 20, 24 | 4 each | Zero revision, USB frame counter at which the revision took effect, sample counter, sample time |
| 28 | 28 | Zero offset phase of the seven axes |
| 56, 57 | 1 each | Valid-axis mask, storage flags |
| 58 | 4 | Storage error code |
| 62 | 2 | CRC |

Zero result codes: 0 success, 1 invalid command, 2 invalid mask, 3 invalid or stale data, 4 storage failure, 5 request ID conflict.

While connected, the host sends a single `00` byte about every 500 ms as a heartbeat. If a zero command times out, query the device state before deciding whether to retry.
