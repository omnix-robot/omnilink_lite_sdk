/* Run by contract.py against its isolated loopback collector only. */
#include <omnilink/sdk.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "C line %d: %s\n", __LINE__, #expr); exit(1); } } while (0)

static void step(const char *name)
{
    puts(name);
    fflush(stdout);
    CHECK(getchar() == '\n');
}

int main(int argc, char **argv)
{
    CHECK(argc == 2);
    uint16_t port = (uint16_t)atoi(argv[1]);
    omnilink_client *reader, *other;
    CHECK(omnilink_open(port, &reader) == 0);
    CHECK(omnilink_open(port, &other) == 0);
    omnilink_device_info devices[OMNILINK_MAX_DEVICES];
    uint32_t count;
    CHECK(omnilink_discover(reader, devices, &count) == 0);
    CHECK(count == 1 && devices[0].mode == OMNILINK_USB && !strcmp(devices[0].serial_number, "TEST"));
    CHECK(omnilink_attach(other, OMNILINK_USB, "OTHER") == OMNILINK_UNAVAILABLE);
    CHECK(omnilink_attach(other, OMNILINK_AUTO, NULL) == 0);
    CHECK(omnilink_attach(reader, OMNILINK_SERIAL_NUMBER, "test") == 0);
    omnilink_joint_state states[2];
    omnilink_feedback feedback;
    double angles[2][7];
    step("partial");
    CHECK(omnilink_read_states(reader, 0, states) == 0);
    CHECK(states[0].angles_deg[1] == -200 && states[1].angles_deg[1] == 200);
    CHECK(states[1].valid_mask == 123 && isnan(states[1].angles_deg[2]) && states[1].angles_deg[6] == -7);
    CHECK(states[0].sequence == 10 && states[1].sequence == 20 && states[0].snapshot_sequence == 50);
    CHECK(states[0].device_time_us == 0xffff0000 && states[0].snapshot_time_us == 0xffff0000);
    CHECK(states[0].sent_at_us == 123 && omnilink_monotonic_ns() - states[0].received_at_ns < 200000000);
    CHECK(omnilink_read_joints(reader, OMNILINK_LEFT, 0, angles[1]) == 0 && isnan(angles[1][2]));
    CHECK(omnilink_read_latest(reader, &feedback) == 0 && feedback.arms[0].device_time_us == 123);
    CHECK(omnilink_wait_next(reader, 5, &feedback) == OMNILINK_TIMEOUT && feedback.arms[1].present);
    CHECK(omnilink_read_state(reader, 2, 0, states) == OMNILINK_INVALID_ARGUMENT);
    CHECK(omnilink_read_states(reader, 60001, states) == OMNILINK_INVALID_ARGUMENT);
    CHECK(omnilink_wait_scaled_arms(reader, 5, angles) == OMNILINK_TIMEOUT);
    step("missing");
    CHECK(omnilink_wait_next(reader, 0, &feedback) == 0 && !feedback.arms[1].present);
    angles[0][0] = 999;
    CHECK(omnilink_read_arms(reader, 5, angles) == OMNILINK_TIMEOUT && angles[0][0] == 999);
    CHECK(omnilink_set_fine_pressed(reader, 1) == OMNILINK_INVALID_ARGUMENT);
    CHECK(omnilink_enable_fine_mode(reader, 1, 0) == 0);
    CHECK(omnilink_set_clutch_pressed(reader, 2) == OMNILINK_INVALID_ARGUMENT);

    step("start");
    CHECK(omnilink_wait_scaled_arms(reader, 100, angles) == 0 && angles[0][0] == 0);
    CHECK(omnilink_read_scaled_arms(other, angles) == 0);
    CHECK(omnilink_set_fine_pressed(reader, 1) == 0);
    step("pressed");
    CHECK(omnilink_read_scaled_arms(reader, angles) == 0);
    CHECK(fabs(angles[0][0] - .9) < 1e-8 && fabs(angles[1][0] + .9) < 1e-8);
    CHECK(omnilink_smooth_align_arms_to_real(reader, angles) == OMNILINK_INVALID_ARGUMENT);
    CHECK(omnilink_set_clutch_pressed(reader, 1) == 0);
    step("held");
    CHECK(omnilink_read_scaled_arms(reader, angles) == 0 && fabs(angles[0][0] - .9) < 1e-8);
    CHECK(omnilink_align_arms_to_real(reader, angles) == OMNILINK_UNAVAILABLE);
    CHECK(omnilink_read_scaled_arms(other, angles) == 0 && fabs(angles[0][0] - 2.1) < 1e-8);
    CHECK(omnilink_set_clutch_pressed(reader, 0) == 0);
    step("released");
    CHECK(omnilink_read_scaled_arms(reader, angles) == 0 && fabs(angles[0][0] - .9) < 1e-8);
    step("moved");
    CHECK(omnilink_read_scaled_arms(reader, angles) == 0 && fabs(angles[0][0] - 1.2) < 1e-8);
    CHECK(omnilink_read_arms(reader, 0, angles) == 0 && angles[0][0] == 10 && angles[1][0] == -10);
    CHECK(omnilink_align_arms_to_real(reader, angles) == 0 && fabs(angles[1][0] + 10) < 1e-8);
    CHECK(omnilink_reset_scaled_joints(reader, OMNILINK_RIGHT) == 0);
    omnilink_sample_cursor cursor = {0};
    omnilink_sample sample;
    omnilink_sample_batch batch;
    CHECK(omnilink_read_samples(reader, OMNILINK_LEFT, &cursor, &sample, 1, &batch) == 0);
    CHECK(batch.count == 1 && sample.angle_cdeg[1] == 20000 && cursor.after == 5);
    CHECK(omnilink_read_samples(reader, OMNILINK_LEFT, &cursor, &sample, 1, &batch) == 0 && !batch.count);
    omnilink_motion_profile profile, saved;
    CHECK(omnilink_wait_motion_profile(reader, 20, &profile) == 0 && profile.fine == 30);
    CHECK(omnilink_save_fine_rate(reader, 9, NULL, &saved) == OMNILINK_INVALID_ARGUMENT);
    CHECK(omnilink_save_fine_rate(reader, 40, &profile, &saved) == 0);
    CHECK(saved.fine == 40 && saved.boot == profile.boot && saved.revision == 2);
    CHECK(omnilink_save_fine_rate(reader, 80, &profile, &saved) == OMNILINK_DEVICE_REJECTED && saved.fine == 40);
    step("restart");
    CHECK(omnilink_read_samples(reader, OMNILINK_LEFT, &cursor, &sample, 1, &batch) == OMNILINK_STALE_CURSOR);
    CHECK(cursor.after == 5 && cursor.generation == 77 && !batch.count);
    CHECK(omnilink_read_state(reader, OMNILINK_RIGHT, 0, states) == OMNILINK_UNAVAILABLE);
    CHECK(omnilink_align_arms_to_real(reader, angles) == OMNILINK_UNAVAILABLE);
    omnilink_close(reader);
    omnilink_close(other);
    return 0;
}
