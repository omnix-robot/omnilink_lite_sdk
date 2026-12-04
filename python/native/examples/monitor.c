#include <omnilink/sdk.h>
#include <stdio.h>
#include <stdlib.h>

int main(int argc, char **argv)
{
    long port = argc > 1 ? strtol(argv[1], NULL, 10) : OMNILINK_DEFAULT_PORT;
    if (port < 1 || port > 65535)
        return EXIT_FAILURE;
    omnilink_client *client = NULL;
    int32_t status = omnilink_open((uint16_t)port, &client);
    if (status != OMNILINK_OK)
        return EXIT_FAILURE;
    omnilink_feedback feedback;
    status = omnilink_wait_next(client, 3000, &feedback);
    if (status == OMNILINK_OK) {
        const char *names[] = {"right", "left"};
        for (unsigned side = 0; side < 2; ++side) {
            const omnilink_arm *arm = &feedback.arms[side];
            if (!arm->present)
                continue;
            printf("%s", names[side]);
            for (unsigned axis = 0; axis < OMNILINK_AXES; ++axis) {
                if (arm->valid_mask & (1u << axis))
                    printf(" %7.2f", arm->angle_cdeg[axis] / 100.0);
                else
                    printf("       -");
            }
            putchar('\n');
        }
    } else {
        fprintf(stderr, "Feedback status: %d\n", (int)status);
    }
    omnilink_close(client);
    return status == OMNILINK_OK ? EXIT_SUCCESS : EXIT_FAILURE;
}
