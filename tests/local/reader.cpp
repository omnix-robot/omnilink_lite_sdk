// Run by contract.py against its isolated loopback collector only.
#include <omnilink/device.hpp>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <utility>

using namespace omnilink;
#define CHECK(expr) do { if (!(expr)) { std::cerr << "C++ line " << __LINE__ << ": " #expr << std::endl; std::exit(1); } } while (0)

static void step(const char* name) {
    std::cout << name << std::endl;
    CHECK(std::cin.get() == '\n');
}

template<class Error, class F> void rejects(F f) {
    try { f(); }
    catch (const Error&) { return; }
    throw std::runtime_error("Missing expected exception");
}

int main(int argc, char** argv) {
    CHECK(argc == 2 || argc == 3);
    const auto port = static_cast<std::uint16_t>(std::atoi(argv[1]));
    if (argc == 3) {
        CHECK(std::string(argv[2]) == "--demo");
        auto reader = Device::open(port);
        CHECK(reader.status().at("mode") == "demo");
        CHECK(reader.ports().at(0) == "DEMO");
        CHECK(reader.connect_device("DEMO").at("state") == "connected");
        rejects<ConnectionError>([&]{ reader.status(); });
        reader = Device::open(port);
        CHECK(reader.device_info().at("serial_number").is_null());
        CHECK(reader.read_feedback().at("arms").at("left").at("angles").size() == 7);
        CHECK(reader.read_states().right.valid_mask == 127);
        CHECK(reader.wait_next(500).has_value());
        CHECK(reader.errors(1).is_array());
        CHECK(reader.query_zero(Side::right).contains("active_mask"));
        CHECK(reader.cartesian_pose(Side::right, JointAngles{}).at("position_m").size() == 3);
        CHECK(reader.cartesian_pose(Side::left).at("orientation_xyzw").size() == 4);
        rejects<std::invalid_argument>([&]{ reader.errors(0); });
        rejects<std::invalid_argument>([&]{ reader.query_zero(static_cast<Side>(42)); });
        auto moved = std::move(reader);
        rejects<ConnectionError>([&]{ reader.status(); });
        CHECK(moved.read_feedback().at("state") == "connected");
        CHECK(moved.disconnect_device().at("state") == "disconnected");
        rejects<ConnectionError>([&]{ moved.read_latest(); });
        rejects<ConnectionError>([&]{ moved.status(); });
        return 0;
    }
    auto devices = Device::discover(port);
    CHECK(devices.size() == 1 && std::string(devices[0].port) == "FAKE");
    rejects<ConnectionError>([&]{ Device::open_usb("OTHER", port); });
    rejects<std::invalid_argument>([&]{ Device::open_wifi("0.0.0.0", port); });
    auto reader = Device::open_serial("test", port);
    auto other = Device::open(port);
    CHECK(reader.serial_number() == "TEST");
    step("partial");
    auto states = reader.read_states(0);
    CHECK(states.right.sequence == 10 && states.left.sequence == 20 && states.right.snapshot_sequence == 50);
    CHECK(states.right.angles_deg[1] == -200 && states.left.angles_deg[1] == 200);
    CHECK(states.left.valid_mask == 123 && !states.left.angles_deg[2] && states.left.angles_deg[6] == -7);
    CHECK(states.right.snapshot_time_us == 0xffff0000 && states.right.sent_at_us == 123);
    CHECK(!reader.read_joints(Side::left)[2]);
    CHECK(reader.read_latest().arms[OMNILINK_RIGHT].device_time_us == 123);
    CHECK(!reader.wait_next(5));
    rejects<std::invalid_argument>([&]{ reader.read_state(static_cast<Side>(5)); });
    rejects<TimeoutError>([&]{ reader.read_scaled_arms(5); });
    step("missing");
    const auto update = reader.wait_next(0);
    CHECK(update && !update->arms[OMNILINK_LEFT].present);
    rejects<TimeoutError>([&]{ reader.read_arms(5); });
    rejects<std::invalid_argument>([&]{ reader.set_fine_pressed(true); });
    reader.enable_fine_mode();
    step("start");
    CHECK(reader.read_scaled_arms().right[0] == 0 && other.read_scaled_arms().left[0] == 0);
    reader.set_fine_pressed(true);
    step("pressed");
    auto q = reader.read_scaled_arms();
    CHECK(std::abs(q.right[0] - .9) < 1e-8 && std::abs(q.left[0] + .9) < 1e-8);
    rejects<std::invalid_argument>([&]{ reader.smooth_align_arms_to_real(); });
    reader.set_clutch_pressed(true);
    step("held");
    CHECK(reader.read_scaled_arms().right == q.right);
    rejects<ConnectionError>([&]{ reader.align_arms_to_real(); });
    CHECK(std::abs(other.read_scaled_arms().right[0] - 2.1) < 1e-8);
    reader.set_clutch_pressed(false);
    step("released");
    CHECK(reader.read_scaled_arms().left == q.left);
    step("moved");
    CHECK(std::abs(reader.read_scaled_joints()[0] - 1.2) < 1e-8);
    CHECK(reader.read_arms().left[0] == -10 && reader.read_arms().right[0] == 10);
    CHECK(std::abs(reader.align_arms_to_real().left[0] + 10) < 1e-8);
    reader.reset_scaled_joints();
    auto page = reader.read_samples(Side::left);
    CHECK(page.samples.size() == 1 && page.samples[0].angle_cdeg[1] == 20000);
    CHECK(reader.read_samples(Side::left, page.next).samples.empty());
    auto original = reader.motion_profile(20).value();
    auto saved = reader.set_fine_rate(40, &original);
    CHECK(saved.fine == 40 && saved.revision == 2 && saved.boot == original.boot);
    rejects<ConnectionError>([&]{ reader.set_fine_rate(80, &original); });
    step("restart");
    rejects<ConnectionError>([&]{ reader.read_samples(Side::left); });
    rejects<ConnectionError>([&]{ reader.read_joints(); });
    rejects<ConnectionError>([&]{ reader.align_arms_to_real(); });
    reader.close();
    rejects<ConnectionError>([&]{ reader.read_latest(); });
}
