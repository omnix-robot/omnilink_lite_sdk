#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
typedef SOCKET socket_t;
#define BAD_SOCKET INVALID_SOCKET
#else
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
typedef int socket_t;
#define BAD_SOCKET (-1)
#endif

#include <omnilink/sdk.h>
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { HEADER_SIZE = 32, ARM_SIZE = 72, TRANSPORT_GRACE_MS = 500, MAX_WAIT_MS = 60000 };
enum { WIFI_QUERY = 2, WIFI_CONFIGURE = 3, WIFI_TIMEOUT_MS = 6000 };
enum { SERIAL_NUMBER_QUERY = 4, CONTROL_HEADER_SIZE = 8 };
enum { CONNECT_USB = 5, CONNECT_WIFI = 6, DISCONNECT_DEVICE = 7, ZERO_COMMAND = 8 };
enum { READ_SAMPLES = 9, SAMPLE_HEADER_SIZE = 40, SAMPLE_SIZE = 52, SAMPLE_TIMEOUT_MS = 10000 };
enum { MOTION_QUERY = 10, SET_FINE_RATE = 11, MOTION_TIMEOUT_MS = 200 };

enum { ATTACH = 12, DISCOVER = 13, READER = 14, SAVE_PROFILE = 15, DEVICE_SIZE = 321 };

struct omnilink_client {
    socket_t socket;
    uint16_t port;
    uint8_t engaged, attached, fine_mode, lost_reader;
    uint64_t session, generation;
};

uint64_t OMNILINK_CALL omnilink_monotonic_ns(void)
{
#ifdef _WIN32
    LARGE_INTEGER count, frequency;
    QueryPerformanceCounter(&count);
    QueryPerformanceFrequency(&frequency);
    return count.QuadPart / frequency.QuadPart * UINT64_C(1000000000)
        + count.QuadPart % frequency.QuadPart * UINT64_C(1000000000) / frequency.QuadPart;
#else
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * UINT64_C(1000000000) + now.tv_nsec;
#endif
}

static void drop_socket(omnilink_client *client)
{
    if (client->socket == BAD_SOCKET)
        return;
#ifdef _WIN32
    closesocket(client->socket);
#else
    close(client->socket);
#endif
    client->socket = BAD_SOCKET;
    /* A new socket has neither the attachment nor the per-reader keys. */
    if (client->attached || client->fine_mode)
        client->lost_reader = 1;
}

static int last_error(void)
{
#ifdef _WIN32
    return WSAGetLastError();
#else
    return errno;
#endif
}

static int interrupted(int error)
{
#ifdef _WIN32
    return error == WSAEINTR;
#else
    return error == EINTR;
#endif
}

static int would_block(int error)
{
#ifdef _WIN32
    return error == WSAEWOULDBLOCK;
#else
    return error == EAGAIN || error == EWOULDBLOCK;
#endif
}

static int wait_socket(socket_t fd, int writing, uint64_t deadline)
{
    for (;;) {
        uint64_t now = omnilink_monotonic_ns();
        if (now >= deadline)
            return 0;
        int ms = (int)((deadline - now + 999999) / 1000000);
#ifdef _WIN32
        fd_set ready, failed;
        FD_ZERO(&ready);
        FD_ZERO(&failed);
        FD_SET(fd, &ready);
        FD_SET(fd, &failed);
        struct timeval timeout = {ms / 1000, (ms % 1000) * 1000};
        int result = select(0, writing ? NULL : &ready, writing ? &ready : NULL, &failed, &timeout);
#else
        struct pollfd descriptor = {fd, writing ? POLLOUT : POLLIN, 0};
        int result = poll(&descriptor, 1, ms);
#endif
        if (result >= 0 || !interrupted(last_error()))
            return result > 0;
    }
}

static int connect_socket(omnilink_client *client, uint64_t deadline)
{
    client->socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    socket_t fd = client->socket;
    if (fd == BAD_SOCKET)
        return 0;
#ifdef _WIN32
    u_long nonblocking = 1;
    if (ioctlsocket(fd, FIONBIO, &nonblocking) != 0)
        return 0;
    int size = sizeof(int);
#else
    if (fcntl(fd, F_SETFL, O_NONBLOCK) == -1 || fcntl(fd, F_SETFD, FD_CLOEXEC) == -1)
        return 0;
    socklen_t size = sizeof(int);
#endif
    const int enabled = 1;
    if (setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, (const char *)&enabled, sizeof(enabled)) != 0)
        return 0;
    struct sockaddr_in address = {0};
    address.sin_family = AF_INET;
    address.sin_port = htons(client->port);
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(fd, (const struct sockaddr *)&address, sizeof(address)) == 0)
        return 1;
    int error = last_error();
#ifdef _WIN32
    if (error != WSAEWOULDBLOCK)
#else
    if (error != EINPROGRESS && error != EINTR)
#endif
        return 0;
    return wait_socket(fd, 1, deadline)
        && getsockopt(fd, SOL_SOCKET, SO_ERROR, (char *)&error, &size) == 0 && error == 0;
}

static int transfer(socket_t fd, uint8_t *data, int size, int writing, uint64_t deadline)
{
    while (size > 0) {
#ifdef _WIN32
        const int send_flags = 0;
#else
        const int send_flags = MSG_NOSIGNAL;
#endif
        int count = writing ? (int)send(fd, (const char *)data, size, send_flags)
                            : (int)recv(fd, (char *)data, size, 0);
        if (count > 0) {
            data += count;
            size -= count;
        } else if (count == 0) {
            return 0;
        } else {
            int error = last_error();
            if (interrupted(error))
                continue;
            if (!would_block(error) || !wait_socket(fd, writing, deadline))
                return 0;
        }
    }
    return 1;
}

static uint16_t load16(const uint8_t *bytes)
{
    return (uint16_t)(bytes[0] | (uint16_t)bytes[1] << 8);
}

static int16_t load_signed16(const uint8_t *bytes)
{
    uint16_t value = load16(bytes);
    return (int16_t)(value > INT16_MAX ? (int32_t)value - 65536 : value);
}

static uint32_t load32(const uint8_t *bytes)
{
    return load16(bytes) | (uint32_t)load16(bytes + 2) << 16;
}

static uint64_t load64(const uint8_t *bytes)
{
    return load32(bytes) | (uint64_t)load32(bytes + 4) << 32;
}

static void store64(uint8_t *bytes, uint64_t value)
{
    for (unsigned i = 0; i < 8; ++i)
        bytes[i] = (uint8_t)(value >> (8 * i));
}

static void decode_arm(omnilink_arm *arm, const uint8_t *bytes)
{
    arm->present = bytes[0];
    arm->valid_mask = bytes[1];
    arm->zero_mask = bytes[2];
    arm->storage_flags = bytes[3];
    arm->nack_mask = bytes[4];
    arm->bus_error_mask = bytes[5];
    arm->usb_sequence = load32(bytes + 8);
    arm->snapshot_sequence = load32(bytes + 12);
    arm->device_time_us = load32(bytes + 16);
    arm->snapshot_time_us = load32(bytes + 20);
    arm->received_at_ns = load64(bytes + 24);
    arm->reference_id = load64(bytes + 32);
    for (unsigned axis = 0; axis < OMNILINK_AXES; ++axis) {
        arm->raw16[axis] = load16(bytes + 40 + 2 * axis);
        arm->angle_cdeg[axis] = load_signed16(bytes + 54 + 2 * axis);
    }
}

static int32_t exchange(omnilink_client *client, uint8_t operation, uint32_t timeout_ms, omnilink_feedback *out)
{
    if (!client || !out || timeout_ms > MAX_WAIT_MS)
        return OMNILINK_INVALID_ARGUMENT;
    uint64_t deadline = omnilink_monotonic_ns() + (timeout_ms + TRANSPORT_GRACE_MS) * UINT64_C(1000000);
    uint8_t request[9] = {'O', 'L', 'Q', '1', operation, (uint8_t)timeout_ms, (uint8_t)(timeout_ms >> 8), 0, 0};
    uint8_t header[HEADER_SIZE];
    uint8_t arms[2 * ARM_SIZE];
    if ((client->socket == BAD_SOCKET && !connect_socket(client, deadline))
        || !transfer(client->socket, request, sizeof(request), 1, deadline)
        || !transfer(client->socket, header, sizeof(header), 0, deadline)) {
        drop_socket(client);
        return OMNILINK_UNAVAILABLE;
    }
    uint16_t size = load16(header + 6);
    if (memcmp(header, "OLF1", 4) == 0) {
        if (header[4] == 1 && operation && size == HEADER_SIZE)
            return OMNILINK_TIMEOUT;
        if (header[4] == 0 && header[5] <= OMNILINK_RECONNECTING && size == HEADER_SIZE + sizeof(arms)) {
            if (!transfer(client->socket, arms, sizeof(arms), 0, deadline)) {
                drop_socket(client);
                return OMNILINK_UNAVAILABLE;
            }
            omnilink_feedback feedback = {0};
            feedback.state = header[5];
            feedback.session_id = load64(header + 8);
            feedback.generation = load64(header + 16);
            feedback.published_at_ns = load64(header + 24);
            decode_arm(&feedback.arms[OMNILINK_RIGHT], arms);
            decode_arm(&feedback.arms[OMNILINK_LEFT], arms + ARM_SIZE);
            *out = feedback;
            return OMNILINK_OK;
        }
    }
    drop_socket(client);
    return OMNILINK_PROTOCOL_ERROR;
}

uint32_t OMNILINK_CALL omnilink_abi_version(void)
{
    return OMNILINK_ABI_VERSION;
}

int32_t OMNILINK_CALL omnilink_open(uint16_t port, omnilink_client **out)
{
    if (!out || port == 0)
        return OMNILINK_INVALID_ARGUMENT;
    omnilink_client *client = calloc(1, sizeof(*client));
    if (!client)
        return OMNILINK_NO_MEMORY;
#ifdef _WIN32
    WSADATA info;
    if (WSAStartup(MAKEWORD(2, 2), &info) != 0) {
        free(client);
        return OMNILINK_UNAVAILABLE;
    }
#endif
    client->port = port;
    client->engaged = 0;
    client->socket = BAD_SOCKET;
    *out = client;
    return OMNILINK_OK;
}

void OMNILINK_CALL omnilink_close(omnilink_client *client)
{
    if (!client)
        return;
    drop_socket(client);
    free(client);
#ifdef _WIN32
    WSACleanup();
#endif
}

int32_t OMNILINK_CALL omnilink_read_latest(omnilink_client *client, omnilink_feedback *feedback)
{
    return exchange(client, 0, 0, feedback);
}

int32_t OMNILINK_CALL omnilink_wait_next(omnilink_client *client, uint32_t timeout_ms, omnilink_feedback *feedback)
{
    return exchange(client, 1, timeout_ms, feedback);
}

static void joint_state(const omnilink_arm *arm, omnilink_joint_state *out)
{
    omnilink_joint_state state = {0};
    state.valid_mask = arm->valid_mask;
    state.sequence = arm->usb_sequence;
    state.snapshot_sequence = arm->snapshot_sequence;
    state.device_time_us = state.snapshot_time_us = arm->snapshot_time_us;
    state.sent_at_us = arm->device_time_us;
    state.received_at_ns = arm->received_at_ns;
    for (unsigned i = 0; i < OMNILINK_AXES; ++i)
        state.angles_deg[i] = arm->valid_mask & (1u << i) ? arm->angle_cdeg[i] / 100.0 : NAN;
    *out = state;
}

static int32_t measured(omnilink_client *client, unsigned mask, uint32_t timeout_ms,
                        omnilink_joint_state states[2])
{
    if (!client || !states || timeout_ms > MAX_WAIT_MS)
        return OMNILINK_INVALID_ARGUMENT;
    uint64_t deadline = omnilink_monotonic_ns() + timeout_ms * UINT64_C(1000000);
    omnilink_feedback snapshot;
    int32_t status = omnilink_read_latest(client, &snapshot);
    if (status != OMNILINK_OK)
        return status;
    uint64_t session = client->attached ? client->session : snapshot.session_id;
    uint64_t generation = client->attached ? client->generation : snapshot.generation;
    for (;;) {
        if (snapshot.state != OMNILINK_CONNECTED || snapshot.session_id != session ||
            snapshot.generation != generation || (client->attached && client->lost_reader))
            return OMNILINK_UNAVAILABLE;
        uint64_t now = omnilink_monotonic_ns();
        unsigned fresh = 0;
        for (unsigned i = 0; i < 2; ++i) {
            const omnilink_arm *arm = &snapshot.arms[i];
            if (arm->present && arm->received_at_ns <= now && now - arm->received_at_ns <= UINT64_C(200000000))
                fresh |= 1u << i;
        }
        if ((fresh & mask) == mask) {
            for (unsigned i = 0; i < 2; ++i)
                if (mask & (1u << i))
                    joint_state(&snapshot.arms[i], &states[i]);
            return OMNILINK_OK;
        }
        if (now >= deadline)
            return OMNILINK_TIMEOUT;
        uint32_t remaining = (uint32_t)((deadline - now + 999999) / 1000000);
        status = omnilink_wait_next(client, remaining, &snapshot);
        if (status != OMNILINK_OK)
            return status;
    }
}

int32_t OMNILINK_CALL omnilink_read_state(omnilink_client *client, uint32_t side,
                                          uint32_t timeout_ms, omnilink_joint_state *state)
{
    if (side > OMNILINK_LEFT || !state)
        return OMNILINK_INVALID_ARGUMENT;
    omnilink_joint_state values[2];
    int32_t status = measured(client, 1u << side, timeout_ms, values);
    if (status == OMNILINK_OK)
        *state = values[side];
    return status;
}

int32_t OMNILINK_CALL omnilink_read_states(omnilink_client *client, uint32_t timeout_ms,
                                           omnilink_joint_state states[2])
{
    return measured(client, 3, timeout_ms, states);
}

int32_t OMNILINK_CALL omnilink_read_joints(omnilink_client *client, uint32_t side,
                                          uint32_t timeout_ms, double angles[OMNILINK_AXES])
{
    if (!angles)
        return OMNILINK_INVALID_ARGUMENT;
    omnilink_joint_state state;
    int32_t status = omnilink_read_state(client, side, timeout_ms, &state);
    if (status == OMNILINK_OK)
        memcpy(angles, state.angles_deg, sizeof(state.angles_deg));
    return status;
}

int32_t OMNILINK_CALL omnilink_read_arms(omnilink_client *client, uint32_t timeout_ms,
                                        double angles[2][OMNILINK_AXES])
{
    if (!angles)
        return OMNILINK_INVALID_ARGUMENT;
    omnilink_joint_state states[2];
    int32_t status = omnilink_read_states(client, timeout_ms, states);
    if (status == OMNILINK_OK)
        for (unsigned i = 0; i < 2; ++i)
            memcpy(angles[i], states[i].angles_deg, sizeof(states[i].angles_deg));
    return status;
}

int32_t OMNILINK_CALL omnilink_read_samples(omnilink_client *client, uint32_t side, omnilink_sample_cursor *cursor,
                                           omnilink_sample *samples, uint32_t capacity, omnilink_sample_batch *batch)
{
    if (!client || side > OMNILINK_LEFT || !cursor || !samples || !batch
        || !capacity || capacity > OMNILINK_MAX_SAMPLES
        || cursor->generation > INT64_MAX
        || (cursor->generation && (cursor->side != side || cursor->after < -1)))
        return OMNILINK_INVALID_ARGUMENT;

    uint8_t request[28] = {'O', 'L', 'Q', '1', READ_SAMPLES};
    request[9] = (uint8_t)side;
    request[10] = (uint8_t)capacity;
    store64(request + 12, cursor->generation);
    store64(request + 20, cursor->generation ? (uint64_t)cursor->after : UINT64_MAX);
    uint8_t header[SAMPLE_HEADER_SIZE];
    uint8_t wire[OMNILINK_MAX_SAMPLES * SAMPLE_SIZE];
    const uint64_t deadline = omnilink_monotonic_ns() + SAMPLE_TIMEOUT_MS * UINT64_C(1000000);
    if ((client->socket == BAD_SOCKET && !connect_socket(client, deadline))
        || !transfer(client->socket, request, sizeof(request), 1, deadline)
        || !transfer(client->socket, header, sizeof(header), 0, deadline))
        goto io_error;

    const uint16_t count = load16(header + 32);
    const uint8_t status = header[4];
    const int32_t errors[] = {OMNILINK_OK, OMNILINK_TIMEOUT, OMNILINK_INVALID_ARGUMENT, OMNILINK_UNAVAILABLE,
                              OMNILINK_DEVICE_REJECTED, OMNILINK_STALE_CURSOR, OMNILINK_UNSUPPORTED,
                              OMNILINK_PROTOCOL_ERROR};
    if (memcmp(header, "OLH1", 4) || header[5] != side || status >= sizeof(errors) / sizeof(errors[0])
        || count > capacity || (status && count) || load16(header + 6) != SAMPLE_HEADER_SIZE + count * SAMPLE_SIZE)
        goto protocol_error;
    if (status)
        return errors[status];

    const uint64_t generation = load64(header + 8);
    const uint64_t after_bits = load64(header + 16);
    if (!generation || generation > INT64_MAX || (cursor->generation && generation != cursor->generation)
        || (after_bits > INT64_MAX && after_bits != UINT64_MAX))
        goto protocol_error;
    const int64_t after = after_bits == UINT64_MAX ? -1 : (int64_t)after_bits;
    const uint64_t end = (uint64_t)after + 1;
    const uint64_t missing = load64(header + 24);
    if ((cursor->generation && after < cursor->after) || missing > end || count > end - missing)
        goto protocol_error;
    const uint64_t start = cursor->generation && cursor->after >= 0 ? (uint64_t)cursor->after + 1 : 0;
    if (start && end - start != missing + count)
        goto protocol_error;
    if (count && !transfer(client->socket, wire, count * SAMPLE_SIZE, 0, deadline))
        goto io_error;

    /* Walk backward from the cursor to unwrap the 32-bit row sequences. A page
     * can end with skipped positions if the producer overtook the reader. */
    uint64_t position = end;
    uint64_t remaining_missing = missing;
    for (unsigned i = count; i > 0; --i) {
        const uint32_t sequence = load32(wire + (i - 1) * SAMPLE_SIZE);
        const uint32_t skipped = (uint32_t)(position - 1) - sequence;
        if (skipped > remaining_missing || skipped >= position - start)
            goto protocol_error;
        position -= (uint64_t)skipped + 1;
        remaining_missing -= skipped;
    }

    if (client->attached && (client->lost_reader || generation != client->generation))
        return OMNILINK_UNAVAILABLE;
    for (unsigned i = 0; i < count; ++i) {
        const uint8_t *row = wire + i * SAMPLE_SIZE;
        omnilink_sample *sample = &samples[i];
        sample->sequence = load32(row);
        sample->device_time_us = load32(row + 4);
        sample->snapshot_sequence = load32(row + 8);
        sample->snapshot_time_us = load32(row + 12);
        for (unsigned axis = 0; axis < OMNILINK_AXES; ++axis) {
            sample->raw16[axis] = load16(row + 16 + 2 * axis);
            sample->angle_cdeg[axis] = load_signed16(row + 30 + 2 * axis);
        }
        sample->valid_mask = row[44];
        sample->zero_mask = row[45];
        sample->nack_mask = row[46];
        sample->bus_error_mask = row[47];
        sample->storage_flags = row[48];
    }
    cursor->generation = generation;
    cursor->after = after;
    cursor->side = side;
    batch->count = count;
    batch->missing = missing;
    return OMNILINK_OK;

protocol_error:
    drop_socket(client);
    return OMNILINK_PROTOCOL_ERROR;
io_error:
    drop_socket(client);
    return omnilink_monotonic_ns() >= deadline ? OMNILINK_TIMEOUT : OMNILINK_UNAVAILABLE;
}

static int32_t exchange_wifi(omnilink_client *client, uint8_t operation, const char *ssid,
                             const char *password, omnilink_wifi_info *out)
{
    if (!client || !out)
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[11 + OMNILINK_WIFI_SSID_MAX + OMNILINK_WIFI_PASSWORD_MAX] = {
        'O', 'L', 'Q', '1', operation, 0, 0, 0, 0
    };
    int request_size = 9;
    if (operation == WIFI_CONFIGURE) {
        if (!ssid || !password)
            return OMNILINK_INVALID_ARGUMENT;
        size_t ssid_size = strlen(ssid);
        size_t password_size = strlen(password);
        if (ssid_size == 0 || ssid_size > OMNILINK_WIFI_SSID_MAX
            || (password_size != 0 && (password_size < 8 || password_size > OMNILINK_WIFI_PASSWORD_MAX)))
            return OMNILINK_INVALID_ARGUMENT;
        request[9] = (uint8_t)ssid_size;
        request[10] = (uint8_t)password_size;
        memcpy(request + 11, ssid, ssid_size);
        memcpy(request + 11 + ssid_size, password, password_size);
        request_size = 11 + (int)(ssid_size + password_size);
    }

    uint64_t deadline = omnilink_monotonic_ns() + WIFI_TIMEOUT_MS * UINT64_C(1000000);
    int sent = (client->socket != BAD_SOCKET || connect_socket(client, deadline))
        && transfer(client->socket, request, request_size, 1, deadline);
    volatile uint8_t *buffer = request;
    for (int i = 11; i < request_size; ++i)
        buffer[i] = 0;
    uint8_t header[8];
    uint8_t payload[58];
    if (!sent || !transfer(client->socket, header, sizeof(header), 0, deadline)) {
        drop_socket(client);
        return omnilink_monotonic_ns() >= deadline ? OMNILINK_TIMEOUT : OMNILINK_UNAVAILABLE;
    }
    uint16_t size = load16(header + 6);
    if (memcmp(header, "OLW1", 4) == 0) {
        if (header[4] > 0 && header[4] <= 4 && size == sizeof(header)) {
            const int32_t statuses[] = {OMNILINK_OK, OMNILINK_TIMEOUT, OMNILINK_INVALID_ARGUMENT,
                                        OMNILINK_UNAVAILABLE, OMNILINK_DEVICE_REJECTED};
            return statuses[header[4]];
        }
        if (header[4] == 0 && size == sizeof(header) + sizeof(payload)) {
            if (!transfer(client->socket, payload, sizeof(payload), 0, deadline)) {
                drop_socket(client);
                return omnilink_monotonic_ns() >= deadline ? OMNILINK_TIMEOUT : OMNILINK_UNAVAILABLE;
            }
            if (payload[0] <= OMNILINK_WIFI_FAILED && payload[57] == 0) {
                omnilink_wifi_info info = {0};
                info.state = payload[0];
                info.flags = payload[1];
                info.rssi = load_signed16(payload + 2);
                info.reason = load16(payload + 4);
                info.failed_reason = load16(payload + 6);
                info.retries = load16(payload + 8);
                memcpy(info.ssid, payload + 10, OMNILINK_WIFI_SSID_MAX);
                memcpy(info.address, payload + 42, sizeof(info.address));
                *out = info;
                return OMNILINK_OK;
            }
        }
    }
    drop_socket(client);
    return OMNILINK_PROTOCOL_ERROR;
}

int32_t OMNILINK_CALL omnilink_wifi_status(omnilink_client *client, omnilink_wifi_info *info)
{
    return exchange_wifi(client, WIFI_QUERY, NULL, NULL, info);
}

int32_t OMNILINK_CALL omnilink_configure_wifi(omnilink_client *client, const char *ssid,
                                            const char *password, omnilink_wifi_info *info)
{
    return exchange_wifi(client, WIFI_CONFIGURE, ssid, password, info);
}

int32_t OMNILINK_CALL omnilink_serial_number(
    omnilink_client *client, char serial_number[OMNILINK_SERIAL_NUMBER_CAPACITY])
{
    if (!client || !serial_number)
        return OMNILINK_INVALID_ARGUMENT;
    uint64_t deadline = omnilink_monotonic_ns() + TRANSPORT_GRACE_MS * UINT64_C(1000000);
    uint8_t request[9] = {'O', 'L', 'Q', '1', SERIAL_NUMBER_QUERY, 0, 0, 0, 0};
    uint8_t response[CONTROL_HEADER_SIZE + OMNILINK_SERIAL_NUMBER_CAPACITY];
    if ((client->socket == BAD_SOCKET && !connect_socket(client, deadline))
        || !transfer(client->socket, request, sizeof(request), 1, deadline)
        || !transfer(client->socket, response, sizeof(response), 0, deadline)) {
        drop_socket(client);
        return OMNILINK_UNAVAILABLE;
    }
    if (memcmp(response, "OLS1", 4) != 0 || response[4] != 0 || response[5] != 0
        || load16(response + 6) != sizeof(response) || response[sizeof(response) - 1] != 0) {
        drop_socket(client);
        return OMNILINK_PROTOCOL_ERROR;
    }
    memcpy(serial_number, response + CONTROL_HEADER_SIZE, OMNILINK_SERIAL_NUMBER_CAPACITY);
    return OMNILINK_OK;
}

static int32_t control_reply(omnilink_client *client, uint8_t *request, int request_size,
                             uint8_t *payload, int payload_size, int *received)
{
    if (client->lost_reader && (request[4] == READER || request[4] == MOTION_QUERY ||
                               request[4] == SAVE_PROFILE || request[4] == SET_FINE_RATE))
        return OMNILINK_UNAVAILABLE;
    uint8_t header[CONTROL_HEADER_SIZE];
    const uint64_t timeout_ms = request[4] == MOTION_QUERY ? MOTION_TIMEOUT_MS + load32(request + 5)
        : request[4] == READER ? MOTION_TIMEOUT_MS : 11000;
    const uint64_t deadline = omnilink_monotonic_ns() + timeout_ms * UINT64_C(1000000);
    if ((client->socket == BAD_SOCKET && !connect_socket(client, deadline))
        || !transfer(client->socket, request, request_size, 1, deadline)
        || !transfer(client->socket, header, sizeof(header), 0, deadline)) {
        drop_socket(client);
        return omnilink_monotonic_ns() >= deadline ? OMNILINK_TIMEOUT : OMNILINK_UNAVAILABLE;
    }
    const uint16_t size = load16(header + 6);
    if (memcmp(header, "OLC1", 4) != 0 || header[5] != 0) {
        drop_socket(client);
        return OMNILINK_PROTOCOL_ERROR;
    }
    if (header[4] > 0 && header[4] <= 4 && size == sizeof(header)) {
        const int32_t errors[] = {OMNILINK_OK, OMNILINK_TIMEOUT, OMNILINK_INVALID_ARGUMENT,
                                  OMNILINK_UNAVAILABLE, OMNILINK_DEVICE_REJECTED};
        return errors[header[4]];
    }
    if (received && size >= sizeof(header) && size - sizeof(header) <= (size_t)payload_size)
        payload_size = *received = (int)(size - sizeof(header));
    if (header[4] != 0 || size != sizeof(header) + (size_t)payload_size) {
        drop_socket(client);
        return OMNILINK_PROTOCOL_ERROR;
    }
    if (payload_size && !transfer(client->socket, payload, payload_size, 0, deadline)) {
        drop_socket(client);
        return omnilink_monotonic_ns() >= deadline ? OMNILINK_TIMEOUT : OMNILINK_UNAVAILABLE;
    }
    return OMNILINK_OK;
}

static int32_t exchange_control(omnilink_client *client, uint8_t *request, int request_size,
                                uint8_t *payload, int payload_size)
{
    return control_reply(client, request, request_size, payload, payload_size, NULL);
}

int32_t OMNILINK_CALL omnilink_discover(omnilink_client *client,
    omnilink_device_info devices[OMNILINK_MAX_DEVICES], uint32_t *count)
{
    if (!client || !devices || !count)
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[9] = {'O', 'L', 'Q', '1', DISCOVER};
    uint8_t records[OMNILINK_MAX_DEVICES * DEVICE_SIZE];
    int size = 0;
    int32_t status = control_reply(client, request, sizeof(request), records, sizeof(records), &size);
    if (status != OMNILINK_OK)
        return status;
    if (size % DEVICE_SIZE)
        return OMNILINK_PROTOCOL_ERROR;
    for (int i = 0; i < size; i += DEVICE_SIZE) {
        if ((records[i] != OMNILINK_USB && records[i] != OMNILINK_WIFI && records[i] != OMNILINK_DEMO)
            || !records[i + 1])
            return OMNILINK_PROTOCOL_ERROR;
    }
    for (int i = 0; i < size; i += DEVICE_SIZE) {
        omnilink_device_info info = {0};
        info.mode = records[i];
        memcpy(info.port, records + i + 1, 256);
        memcpy(info.serial_number, records + i + 257, 64);
        devices[i / DEVICE_SIZE] = info;
    }
    *count = (uint32_t)(size / DEVICE_SIZE);
    return OMNILINK_OK;
}

int32_t OMNILINK_CALL omnilink_attach(omnilink_client *client, uint32_t selector, const char *target)
{
    if (!client || client->attached || client->engaged || client->fine_mode ||
        selector > OMNILINK_SERIAL_NUMBER || (selector == OMNILINK_AUTO) != (target == NULL))
        return OMNILINK_INVALID_ARGUMENT;
    size_t n = target ? strlen(target) : 0;
    if ((target && !n) || n > 256)
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[12 + 256] = {'O', 'L', 'Q', '1', ATTACH};
    request[9] = (uint8_t)selector;
    request[10] = (uint8_t)n;
    request[11] = (uint8_t)(n >> 8);
    if (n)
        memcpy(request + 12, target, n);
    uint8_t reply[16];
    int32_t status = exchange_control(client, request, 12 + (int)n, reply, sizeof(reply));
    if (status == OMNILINK_OK) {
        client->attached = 1;
        client->session = load64(reply);
        client->generation = load64(reply + 8);
    }
    return status;
}

static void store_double(uint8_t *bytes, double value)
{
    uint64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    store64(bytes, bits);
}

static int32_t reader_command(omnilink_client *client, uint8_t command, uint8_t value,
                              double reach_ratio, double target)
{
    uint8_t request[27] = {'O', 'L', 'Q', '1', READER};
    request[9] = command;
    request[10] = value;
    store_double(request + 11, reach_ratio);
    store_double(request + 19, target);
    return exchange_control(client, request, sizeof(request), NULL, 0);
}

int32_t OMNILINK_CALL omnilink_enable_fine_mode(omnilink_client *client, double reach_ratio, double target)
{
    if (!client || !isfinite(reach_ratio) || reach_ratio <= 0 || !isfinite(target) || target < 0 || target > 1)
        return OMNILINK_INVALID_ARGUMENT;
    if (client->lost_reader)
        return OMNILINK_UNAVAILABLE;
    if (client->engaged)
        return OMNILINK_DEVICE_REJECTED;
    int32_t status = reader_command(client, 0, 0, reach_ratio, target);
    if (status == OMNILINK_OK)
        client->fine_mode = 1;
    return status;
}

static int32_t set_key(omnilink_client *client, uint8_t command, int32_t pressed)
{
    if (!client || !client->fine_mode || (pressed != 0 && pressed != 1))
        return OMNILINK_INVALID_ARGUMENT;
    return reader_command(client, command, (uint8_t)pressed, 0, 0);
}

int32_t OMNILINK_CALL omnilink_set_fine_pressed(omnilink_client *client, int32_t pressed)
{
    return set_key(client, 1, pressed);
}

int32_t OMNILINK_CALL omnilink_set_clutch_pressed(omnilink_client *client, int32_t pressed)
{
    return set_key(client, 2, pressed);
}

int32_t OMNILINK_CALL omnilink_reset_scaled_joints(omnilink_client *client, uint32_t side)
{
    if (!client || side > OMNILINK_LEFT)
        return OMNILINK_INVALID_ARGUMENT;
    int32_t status = reader_command(client, 3, (uint8_t)side, 0, 0);
    if (status == OMNILINK_OK)
        client->engaged &= (uint8_t)~(1u << side);
    return status;
}

/* Keep the engaged mask across transport loss. A fresh server connection
 * cannot replace an existing output with measured angles without alignment. */
static int32_t motion(omnilink_client *client, uint8_t mask, uint8_t align, uint32_t timeout_ms,
                      omnilink_motion_profile *profile, double angles[][OMNILINK_AXES])
{
    if (!client || timeout_ms > MAX_WAIT_MS || (mask ? !angles : !profile))
        return OMNILINK_INVALID_ARGUMENT;
    if (mask & client->engaged)
        timeout_ms = 0; /* Never extend the transport deadline for active output. */
    uint8_t request[] = {'O', 'L', 'Q', '1', MOTION_QUERY,
                         (uint8_t)timeout_ms, (uint8_t)(timeout_ms >> 8), 0, 0, mask, align, client->engaged};
    uint8_t reply[16 + 2 * OMNILINK_AXES * 8];
    int32_t status = exchange_control(client, request, sizeof(request), reply, sizeof(reply));
    if (status != OMNILINK_OK)
        return status;
    omnilink_motion_profile result = {0};
    result.boot = load64(reply);
    result.revision = load32(reply + 8);
    result.fine = reply[12];
    result.clutch_mask = reply[13];
    if (!result.boot || !result.revision || result.clutch_mask > 3 ||
        result.fine < 10 || result.fine > 100)
        goto invalid;
    result.clutch_held = result.clutch_mask != 0;
    result.scale = result.fine / 100.0;
    if (!mask) {
        *profile = result;
        return OMNILINK_OK;
    }
    double values[2][OMNILINK_AXES];
    for (unsigned arm = 0; arm < 2; ++arm) {
        for (unsigned i = 0; i < OMNILINK_AXES; ++i) {
            uint64_t bits = load64(reply + 16 + 8 * (arm * OMNILINK_AXES + i));
            memcpy(&values[arm][i], &bits, sizeof(bits));
            if (!isfinite(values[arm][i]))
                goto invalid;
        }
    }
    memcpy(angles, values, sizeof(values));
    client->engaged |= mask;
    return OMNILINK_OK;
invalid:
    drop_socket(client);
    return OMNILINK_PROTOCOL_ERROR;
}

static int32_t single_motion(omnilink_client *client, uint32_t side, uint8_t align, uint32_t timeout_ms, double *angles)
{
    if (side > OMNILINK_LEFT || !angles)
        return OMNILINK_INVALID_ARGUMENT;
    double values[2][OMNILINK_AXES];
    int32_t status = motion(client, (uint8_t)(1u << side), align, timeout_ms, NULL, values);
    if (status == OMNILINK_OK)
        memcpy(angles, values[side], sizeof(values[side]));
    return status;
}

int32_t OMNILINK_CALL omnilink_get_motion_profile(omnilink_client *client, omnilink_motion_profile *profile)
{
    return motion(client, 0, 0, 0, profile, NULL);
}

int32_t OMNILINK_CALL omnilink_wait_motion_profile(omnilink_client *client, uint32_t timeout_ms,
                                                    omnilink_motion_profile *profile)
{
    return motion(client, 0, 0, timeout_ms, profile, NULL);
}

int32_t OMNILINK_CALL omnilink_wait_scaled_joints(omnilink_client *client, uint32_t side,
                                                   uint32_t timeout_ms, double angles[OMNILINK_AXES])
{
    return single_motion(client, side, 0, timeout_ms, angles);
}

int32_t OMNILINK_CALL omnilink_wait_scaled_arms(omnilink_client *client, uint32_t timeout_ms,
                                                 double angles[2][OMNILINK_AXES])
{
    return motion(client, 3, 0, timeout_ms, NULL, angles);
}

static int32_t write_rate(omnilink_client *client, uint32_t percent,
                          const omnilink_motion_profile *expected, omnilink_motion_profile *saved)
{
    if (!client || percent < 10 || percent > 100)
        return OMNILINK_INVALID_ARGUMENT;
    omnilink_motion_profile current;
    if (expected && (!expected->boot || !expected->revision))
        return OMNILINK_INVALID_ARGUMENT;
    int32_t status = saved ? omnilink_wait_motion_profile(client, 2500, &current)
                           : omnilink_get_motion_profile(client, &current);
    if (status != OMNILINK_OK)
        return status;
    if (expected && (expected->boot != current.boot || expected->revision != current.revision ||
                     expected->fine != current.fine || expected->clutch_mask != current.clutch_mask))
        return OMNILINK_DEVICE_REJECTED;
    expected = &current;
    uint8_t request[22] = {'O', 'L', 'Q', '1', saved ? SAVE_PROFILE : SET_FINE_RATE};
    store64(request + 9, expected->boot);
    for (unsigned i = 0; i < 4; i++)
        request[17 + i] = (uint8_t)(expected->revision >> (8 * i));
    request[21] = (uint8_t)percent;
    if (!saved)
        return exchange_control(client, request, sizeof(request), NULL, 0);
    uint8_t reply[14];
    status = exchange_control(client, request, sizeof(request), reply, sizeof(reply));
    if (status != OMNILINK_OK)
        return status;
    omnilink_motion_profile result = {0};
    result.boot = load64(reply);
    result.revision = load32(reply + 8);
    result.fine = reply[12];
    result.clutch_mask = reply[13];
    if (result.boot != expected->boot || !result.revision || result.fine != percent || result.clutch_mask > 3)
        return OMNILINK_PROTOCOL_ERROR;
    result.scale = result.fine / 100.0;
    result.clutch_held = result.clutch_mask != 0;
    *saved = result;
    return OMNILINK_OK;
}

int32_t OMNILINK_CALL omnilink_set_fine_rate(omnilink_client *client, uint32_t percent)
{
    return write_rate(client, percent, NULL, NULL);
}

int32_t OMNILINK_CALL omnilink_save_fine_rate(omnilink_client *client, uint32_t percent,
    const omnilink_motion_profile *expected, omnilink_motion_profile *saved)
{
    if (!saved)
        return OMNILINK_INVALID_ARGUMENT;
    return write_rate(client, percent, expected, saved);
}

int32_t OMNILINK_CALL omnilink_read_scaled_joints(omnilink_client *client, uint32_t side, double angles[OMNILINK_AXES])
{
    return single_motion(client, side, 0, 0, angles);
}

int32_t OMNILINK_CALL omnilink_read_scaled_arms(omnilink_client *client, double angles[2][OMNILINK_AXES])
{
    return motion(client, 3, 0, 0, NULL, angles);
}

int32_t OMNILINK_CALL omnilink_align_to_real(omnilink_client *client, uint32_t side, double angles[OMNILINK_AXES])
{
    return single_motion(client, side, 1, 0, angles);
}

int32_t OMNILINK_CALL omnilink_align_arms_to_real(omnilink_client *client, double angles[2][OMNILINK_AXES])
{
    return motion(client, 3, 1, 0, NULL, angles);
}

int32_t OMNILINK_CALL omnilink_smooth_align_to_real(omnilink_client *client, uint32_t side, double angles[OMNILINK_AXES])
{
    return single_motion(client, side, 2, 0, angles);
}

int32_t OMNILINK_CALL omnilink_smooth_align_arms_to_real(omnilink_client *client, double angles[2][OMNILINK_AXES])
{
    return motion(client, 3, 2, 0, NULL, angles);
}

static int32_t connect_device(omnilink_client *client, uint8_t operation, const char *target)
{
    if (!client || !target)
        return OMNILINK_INVALID_ARGUMENT;
    const size_t size = strlen(target);
    if (size == 0 || size > 256 || (operation == CONNECT_WIFI && size > 15))
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[11 + 256] = {'O', 'L', 'Q', '1', operation};
    request[9] = (uint8_t)size;
    request[10] = (uint8_t)(size >> 8);
    memcpy(request + 11, target, size);
    return exchange_control(client, request, 11 + (int)size, NULL, 0);
}

int32_t OMNILINK_CALL omnilink_connect_usb(omnilink_client *client, const char *port)
{
    return connect_device(client, CONNECT_USB, port);
}

int32_t OMNILINK_CALL omnilink_connect_wifi(omnilink_client *client, const char *ipv4)
{
    return connect_device(client, CONNECT_WIFI, ipv4);
}

int32_t OMNILINK_CALL omnilink_disconnect_device(omnilink_client *client)
{
    if (!client)
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[9] = {'O', 'L', 'Q', '1', DISCONNECT_DEVICE};
    return exchange_control(client, request, sizeof(request), NULL, 0);
}

int32_t OMNILINK_CALL omnilink_zero(omnilink_client *client, uint32_t side, uint32_t operation,
                                   uint8_t mask, const char *undo_token, omnilink_zero_state *out)
{
    if (!client || !out || side > OMNILINK_LEFT || operation > OMNILINK_ZERO_UNDO
        || mask > 127 || (operation == OMNILINK_ZERO_QUERY) != (mask == 0))
        return OMNILINK_INVALID_ARGUMENT;
    uint8_t request[12 + OMNILINK_ZERO_TOKEN_CAPACITY - 1] = {'O', 'L', 'Q', '1', ZERO_COMMAND};
    request[9] = (uint8_t)side;
    request[10] = (uint8_t)operation;
    request[11] = mask;
    if (operation == OMNILINK_ZERO_UNDO) {
        if (!undo_token || strlen(undo_token) != OMNILINK_ZERO_TOKEN_CAPACITY - 1)
            return OMNILINK_INVALID_ARGUMENT;
        memcpy(request + 12, undo_token, OMNILINK_ZERO_TOKEN_CAPACITY - 1);
    }
    uint8_t reply[4 + OMNILINK_ZERO_TOKEN_CAPACITY - 1];
    const int32_t status = exchange_control(client, request, sizeof(request), reply, sizeof(reply));
    if (status != OMNILINK_OK)
        return status;
    if ((reply[0] | reply[1] | reply[3]) & 0x80)
        return OMNILINK_PROTOCOL_ERROR;
    omnilink_zero_state result = {0};
    result.active_mask = reply[0];
    result.valid_mask = reply[1];
    result.storage_flags = reply[2];
    result.undo_mask = reply[3];
    memcpy(result.undo_token, reply + 4, OMNILINK_ZERO_TOKEN_CAPACITY - 1);
    *out = result;
    return OMNILINK_OK;
}
