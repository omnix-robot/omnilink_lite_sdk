#ifndef OMNILINK_LITE_SDK_H
#define OMNILINK_LITE_SDK_H

#include <stdint.h>

#if defined(_WIN32)
#  if defined(OMNILINK_BUILD)
#    define OMNILINK_API __declspec(dllexport)
#  else
#    define OMNILINK_API __declspec(dllimport)
#  endif
#  define OMNILINK_CALL __cdecl
#else
#  define OMNILINK_API __attribute__((visibility("default")))
#  define OMNILINK_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define OMNILINK_ABI_VERSION 1
#define OMNILINK_DEFAULT_PORT 8791
#define OMNILINK_AXES 7
#define OMNILINK_RIGHT 0
#define OMNILINK_LEFT 1
#define OMNILINK_OK 0
#define OMNILINK_TIMEOUT 1
#define OMNILINK_UNAVAILABLE (-1)
#define OMNILINK_PROTOCOL_ERROR (-2)
#define OMNILINK_INVALID_ARGUMENT (-3)
#define OMNILINK_NO_MEMORY (-4)
#define OMNILINK_DEVICE_REJECTED (-5)
#define OMNILINK_STALE_CURSOR (-6)
#define OMNILINK_UNSUPPORTED (-7)
#define OMNILINK_MAX_SAMPLES 128
#define OMNILINK_MAX_DEVICES 128
#define OMNILINK_AUTO 0
#define OMNILINK_USB 1
#define OMNILINK_WIFI 2
#define OMNILINK_SERIAL_NUMBER 3
#define OMNILINK_DEMO 4
#define OMNILINK_DISCONNECTED 0
#define OMNILINK_CONNECTED 1
#define OMNILINK_RECONNECTING 2

#define OMNILINK_WIFI_IDLE 0
#define OMNILINK_WIFI_CONNECTING 1
#define OMNILINK_WIFI_CONNECTED 2
#define OMNILINK_WIFI_FAILED 3
#define OMNILINK_WIFI_RADIO_ENABLED 0x01
#define OMNILINK_WIFI_RECOVERING 0x02
#define OMNILINK_WIFI_DHCP_FAILED 0x04
#define OMNILINK_WIFI_FAILED_DHCP 0x08
#define OMNILINK_WIFI_HAS_RSSI 0x10
#define OMNILINK_WIFI_SSID_MAX 32
#define OMNILINK_WIFI_PASSWORD_MAX 63
#define OMNILINK_SERIAL_NUMBER_CAPACITY 32
#define OMNILINK_ZERO_TOKEN_CAPACITY 33
#define OMNILINK_ZERO_QUERY 0
#define OMNILINK_ZERO_SET 1
#define OMNILINK_ZERO_RESTORE 2
#define OMNILINK_ZERO_UNDO 3

typedef struct omnilink_client omnilink_client;

typedef struct omnilink_arm {
    uint8_t present, valid_mask, zero_mask, storage_flags, nack_mask, bus_error_mask;
    uint8_t reserved0[2];
    uint32_t usb_sequence, snapshot_sequence, device_time_us, snapshot_time_us;
    uint64_t received_at_ns, reference_id;
    uint16_t raw16[OMNILINK_AXES];
    int16_t angle_cdeg[OMNILINK_AXES];
    uint8_t reserved1[4];
} omnilink_arm;

typedef struct omnilink_feedback {
    uint8_t state;
    uint8_t reserved[7];
    uint64_t session_id, generation, published_at_ns;
    omnilink_arm arms[2]; /* OMNILINK_RIGHT and OMNILINK_LEFT */
} omnilink_feedback;

typedef struct omnilink_device_info {
    uint8_t mode; /* OMNILINK_USB, OMNILINK_WIFI or OMNILINK_DEMO */
    char port[257], serial_number[65]; /* UTF-8, empty serial number if unknown */
} omnilink_device_info;

/* J1..J7 degrees. Invalid axes are NAN. Sample and send clocks wrap at 2^32 us.
 * As in Python JointState, device_time_us aliases the sample timestamp here.
 * In the older omnilink_arm and omnilink_sample it means the SEND timestamp. */
typedef struct omnilink_joint_state {
    double angles_deg[OMNILINK_AXES];
    uint64_t received_at_ns;
    uint32_t sequence, snapshot_sequence, snapshot_time_us, sent_at_us;
    uint32_t device_time_us;
    uint8_t valid_mask;
} omnilink_joint_state;

typedef struct omnilink_sample {
    uint32_t sequence, device_time_us, snapshot_sequence, snapshot_time_us;
    uint16_t raw16[OMNILINK_AXES];
    int16_t angle_cdeg[OMNILINK_AXES];
    uint8_t valid_mask, zero_mask, nack_mask, bus_error_mask, storage_flags;
} omnilink_sample;

typedef struct omnilink_sample_cursor {
    uint64_t generation;
    int64_t after;
    uint32_t side;
} omnilink_sample_cursor;

typedef struct omnilink_sample_batch {
    uint64_t missing;
    uint32_t count;
} omnilink_sample_batch;

typedef struct omnilink_pose {
    double position_m[3];
    double orientation_xyzw[4];
} omnilink_pose;

typedef struct omnilink_motion_profile {
    uint64_t boot;
    uint32_t revision;
    uint8_t fine, clutch_mask; /* precision rate in integer percent, clutch sources */
    double scale;
    uint8_t clutch_held;
} omnilink_motion_profile;

typedef struct omnilink_wifi_info {
    uint8_t state, flags;
    int16_t rssi;
    uint16_t reason, failed_reason, retries;
    char ssid[OMNILINK_WIFI_SSID_MAX + 1];
    char address[16];
} omnilink_wifi_info;

typedef struct omnilink_zero_state {
    uint8_t active_mask, valid_mask, storage_flags, undo_mask;
    char undo_token[OMNILINK_ZERO_TOKEN_CAPACITY];
} omnilink_zero_state;

OMNILINK_API uint32_t OMNILINK_CALL omnilink_abi_version(void);
/* Allocate a client for 127.0.0.1. The first read opens the connection.
 * Serialize calls on each handle. Different handles may be used concurrently. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_open(uint16_t port, omnilink_client **client);
OMNILINK_API void OMNILINK_CALL omnilink_close(omnilink_client *client);
/* Discover USB candidates and the current device. Allocate OMNILINK_MAX_DEVICES
 * entries. Only the first *count are valid. Does not open a serial port. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_discover(omnilink_client *client,
    omnilink_device_info devices[OMNILINK_MAX_DEVICES], uint32_t *count);
/* On a fresh handle, attach without replacing an active device. Use OMNILINK_AUTO
 * with NULL, or USB/WIFI/SERIAL_NUMBER with an explicit UTF-8 selector.
 * Reopen after connection loss or a device generation change. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_attach(omnilink_client *client, uint32_t selector, const char *target);
/* Select or release the single device owned by the service. Affects other clients. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_connect_usb(omnilink_client *client, const char *port);
OMNILINK_API int32_t OMNILINK_CALL omnilink_connect_wifi(omnilink_client *client, const char *ipv4);
OMNILINK_API int32_t OMNILINK_CALL omnilink_disconnect_device(omnilink_client *client);
/* Masks use J1 at bit 0 through J7 at bit 6. Query uses mask 0.
 * Undo uses the undo_mask and token from a successful write or query.
 * After a timeout or transport failure, query before attempting another write.
 * Output is updated only on success. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_zero(omnilink_client *client, uint32_t side,
    uint32_t operation, uint8_t mask, const char *undo_token, omnilink_zero_state *state);
/* Read the device serial number as a NUL-terminated string.
 * On success, an empty string means the SDK service has no device identifier yet.
 * Output is updated only on success. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_serial_number(
    omnilink_client *client, char serial_number[OMNILINK_SERIAL_NUMBER_CAPACITY]);
/* Read the service's current snapshot in one round trip. Details are present only
 * for arms with recent feedback. Arrays and masks are ordered J1 through J7. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_latest(omnilink_client *client, omnilink_feedback *feedback);
/* Fresh measured angles. timeout_ms = 0..60000, 0 checks the current snapshot.
 * A dual read requires both arms in ONE snapshot, with independent clocks.
 * No partial writes. Missing data -> TIMEOUT, session change -> UNAVAILABLE. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_state(omnilink_client *client, uint32_t side,
    uint32_t timeout_ms, omnilink_joint_state *state);
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_states(omnilink_client *client,
    uint32_t timeout_ms, omnilink_joint_state states[2]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_joints(omnilink_client *client, uint32_t side,
    uint32_t timeout_ms, double angles_deg[OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_arms(omnilink_client *client,
    uint32_t timeout_ms, double angles_deg[2][OMNILINK_AXES]);
/* Latest controller settings and per-handle scaled J1-J7 in degrees. Dual
 * results use OMNILINK_RIGHT and OMNILINK_LEFT indices. Only updated on success.
 * Pause following before alignment. A successful alignment returns measured
 * angles and resets only the selected outputs, without changing device zero. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_get_motion_profile(omnilink_client *client,
    omnilink_motion_profile *profile);
/* Optional initial waits (0..60000 ms). Once engaged, stale output always
 * fails immediately. The existing get/read calls use a zero initial wait. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_wait_motion_profile(omnilink_client *client,
    uint32_t timeout_ms, omnilink_motion_profile *profile);
OMNILINK_API int32_t OMNILINK_CALL omnilink_wait_scaled_joints(omnilink_client *client, uint32_t side,
    uint32_t timeout_ms, double angles_deg[OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_wait_scaled_arms(omnilink_client *client,
    uint32_t timeout_ms, double angles_deg[2][OMNILINK_AXES]);
/* Persist a shared rate of 10..100 percent. Read back after an unconfirmed write. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_set_fine_rate(omnilink_client *client, uint32_t percent);
/* Return the matching write acknowledgement. Pass NULL for expected to
 * obtain a fresh profile, or a prior profile for conflict detection. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_save_fine_rate(omnilink_client *client,
    uint32_t percent, const omnilink_motion_profile *expected, omnilink_motion_profile *saved);
/* Per-reader keys. Enable before first scaled read. reach_ratio > 0,
 * target = 0 tracks the device, otherwise (0, 1]. Pass 0/1 for each key.
 * A lost connection requires reopening. Reset only while following is paused. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_enable_fine_mode(omnilink_client *client,
    double reach_ratio, double target);
OMNILINK_API int32_t OMNILINK_CALL omnilink_set_fine_pressed(omnilink_client *client, int32_t pressed);
OMNILINK_API int32_t OMNILINK_CALL omnilink_set_clutch_pressed(omnilink_client *client, int32_t pressed);
OMNILINK_API int32_t OMNILINK_CALL omnilink_reset_scaled_joints(omnilink_client *client, uint32_t side);
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_scaled_joints(omnilink_client *client, uint32_t side,
    double angles_deg[OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_scaled_arms(omnilink_client *client,
    double angles_deg[2][OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_align_to_real(omnilink_client *client, uint32_t side,
    double angles_deg[OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_align_arms_to_real(omnilink_client *client,
    double angles_deg[2][OMNILINK_AXES]);
/* Call each tick while held. Resume ordinary scaled reads on release to
 * stop correcting and retain the current offset. Enforce follower limits. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_smooth_align_to_real(omnilink_client *client, uint32_t side,
    double angles_deg[OMNILINK_AXES]);
OMNILINK_API int32_t OMNILINK_CALL omnilink_smooth_align_arms_to_real(omnilink_client *client,
    double angles_deg[2][OMNILINK_AXES]);
/* Wait for newer feedback or a state change since the last successful read.
 * timeout_ms is 0 through 60000, excluding transport overhead. Both read functions
 * leave the output untouched on error. A read after a transport failure reconnects. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_wait_next(omnilink_client *client, uint32_t timeout_ms,
                                                    omnilink_feedback *feedback);
/* Zero-initialize one cursor per arm to read from the oldest available sample.
 * capacity is 1..OMNILINK_MAX_SAMPLES. On success the cursor advances, count
 * is the number returned, and missing counts skipped sequence positions.
 * Count may be zero. A generation change returns OMNILINK_STALE_CURSOR.
 * Clear the cursor to start reading the new stream. Errors leave all outputs untouched.
 * An interrupted service connection returns OMNILINK_UNAVAILABLE or OMNILINK_TIMEOUT.
 * Retry with the same cursor after the connection recovers. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_read_samples(omnilink_client *client, uint32_t side,
    omnilink_sample_cursor *cursor, omnilink_sample *samples, uint32_t capacity, omnilink_sample_batch *batch);
/* Read the device Wi-Fi status over the SDK service's USB connection.
 * An empty address means there is no IPv4 address. RSSI in dBm is valid
 * when OMNILINK_WIFI_HAS_RSSI is set. Output is updated only on success. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_wifi_status(omnilink_client *client, omnilink_wifi_info *info);
/* Start connecting to Wi-Fi while retaining USB. SSID and password are UTF-8.
 * Pass an empty password for an open network. Poll omnilink_wifi_status()
 * for OMNILINK_WIFI_CONNECTED or OMNILINK_WIFI_FAILED after acceptance.
 * If configuration times out, query status before submitting it again. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_configure_wifi(omnilink_client *client, const char *ssid,
                                                         const char *password, omnilink_wifi_info *info);
OMNILINK_API uint64_t OMNILINK_CALL omnilink_monotonic_ns(void);
/* Pose relative to base_link, from the SDK's bundled model. */
OMNILINK_API int32_t OMNILINK_CALL omnilink_forward_kinematics(uint32_t side, const double angles_deg[OMNILINK_AXES],
                                                             omnilink_pose *pose);

#ifdef __cplusplus
}
#endif
#endif
