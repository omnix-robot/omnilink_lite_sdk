#include <omnilink/sdk.h>
#include <math.h>

typedef struct {
    double x, y, z, w;
} quaternion;

struct joint {
    double position[3];
    quaternion orientation;
    double axis[3];
};

#include "model.inc"

static quaternion multiply(quaternion q, quaternion p)
{
    quaternion result = {
        q.w*p.x + q.x*p.w + q.y*p.z - q.z*p.y,
        q.w*p.y - q.x*p.z + q.y*p.w + q.z*p.x,
        q.w*p.z + q.x*p.y - q.y*p.x + q.z*p.w,
        q.w*p.w - q.x*p.x - q.y*p.y - q.z*p.z
    };
    return result;
}

int32_t OMNILINK_CALL omnilink_forward_kinematics(uint32_t side, const double angles[OMNILINK_AXES],
                                                 omnilink_pose *pose)
{
    if (side > OMNILINK_LEFT || !angles || !pose)
        return OMNILINK_INVALID_ARGUMENT;
    for (unsigned i = 0; i < OMNILINK_AXES; ++i)
        if (!isfinite(angles[i]))
            return OMNILINK_INVALID_ARGUMENT;

    quaternion orientation = {0, 0, 0, 1};
    omnilink_pose result = {0};
    for (unsigned i = 0; i <= OMNILINK_AXES; ++i) {
        const struct joint *joint = &model[side][i];
        quaternion offset = {joint->position[0], joint->position[1], joint->position[2], 0};
        quaternion inverse = {-orientation.x, -orientation.y, -orientation.z, orientation.w};
        quaternion rotated = multiply(multiply(orientation, offset), inverse);
        result.position_m[0] += rotated.x;
        result.position_m[1] += rotated.y;
        result.position_m[2] += rotated.z;
        orientation = multiply(orientation, joint->orientation);
        if (i > 0) {
            double angle = fmod(angles[i - 1], 360);
            if (angle < 0)
                angle += 360;
            double half_angle = angle * 0.008726646259971648;
            double s = sin(half_angle);
            quaternion rotation = {joint->axis[0]*s, joint->axis[1]*s, joint->axis[2]*s, cos(half_angle)};
            orientation = multiply(orientation, rotation);
        }
    }
    double norm = sqrt(orientation.x*orientation.x + orientation.y*orientation.y
                       + orientation.z*orientation.z + orientation.w*orientation.w);
    result.orientation_xyzw[0] = orientation.x / norm;
    result.orientation_xyzw[1] = orientation.y / norm;
    result.orientation_xyzw[2] = orientation.z / norm;
    result.orientation_xyzw[3] = orientation.w / norm;
    *pose = result;
    return OMNILINK_OK;
}
